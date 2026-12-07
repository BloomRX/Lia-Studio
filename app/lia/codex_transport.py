"""Private stdio transport for one supervised Codex App Server turn."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import threading
import time

from . import agent_accounts, agent_observation, engine_process
from .storage import StorageError

MAX_FRAME = 2 * 1024 * 1024
GRACE_SECONDS = 7
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_TOOL_KINDS = {"commandExecution": "command_execution", "mcpToolCall": "mcp_tool_call",
               "webSearch": "web_search"}
_USAGE = {"input_tokens": "inputTokens", "cached_input_tokens": "cachedInputTokens",
          "output_tokens": "outputTokens", "reasoning_output_tokens": "reasoningOutputTokens",
          "cache_creation_input_tokens": "cacheWriteInputTokens"}


def _identifier(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _number(value):
    return value if type(value) is int and value >= 0 else None


class LocalConfigBlocked(StorageError):
    pass


def check_local_config(workspace: Path, cwd: Path, profile: Path):
    """The app-server command cannot ignore unmanaged local settings like exec."""
    paths = {profile / name for name in ("config.toml", "hooks.json", "rules")}
    paths.update(target / ".codex" for target in (workspace, cwd))
    if any(os.path.lexists(path) for path in paths):
        raise LocalConfigBlocked("App Server exige um workspace e perfil sem camadas Codex locais. Use a execução CLI existente neste projeto.")


def start(executable, workspace, cwd, env, mode, prompt, *, model="", effort="", resume=None, remaining=None,
          reserve_tokens=0):
    profile = Path(env["CODEX_HOME"])
    check_local_config(workspace, cwd, profile)
    sandbox = "workspace-write" if mode == "edit" else "read-only"
    argv = [executable, *agent_accounts.codex_config(), "app-server", "--listen", "stdio://",
            "-c", 'approval_policy="never"', "-c", f'sandbox_mode="{sandbox}"',
            "-c", 'windows.sandbox="unelevated"', "-c", 'service_tier="default"',
            "-c", 'web_search="disabled"', "-c", "features.hooks=false",
            "-c", "features.plugins=false", "-c", "features.apps=false",
            "-c", "sandbox_workspace_write.network_access=false"]
    process = engine_process.start(argv, profile, env, stdin_pipe=True)
    return Session(process, cwd, mode, prompt, model=model, effort=effort, resume=resume, remaining=remaining,
                   reserve_tokens=reserve_tokens)


class Session:
    def __init__(self, process, cwd, mode, prompt, *, model="", effort="", resume=None, remaining=None,
                 reserve_tokens=0):
        self.process, self.cwd, self.mode = process, str(cwd), mode
        self.prompt, self.model, self.effort = prompt, model, effort
        self.resume, self.remaining = resume, remaining
        self._pause_at = None if remaining is None else max(1, remaining - reserve_tokens)
        self._queue = queue.Queue(maxsize=16)
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._write_failed = threading.Event()
        self._input = bytearray()
        self._events = []
        self._event_bytes = 0
        self._truncated = False
        self._replies = {}
        self._sequence = 0
        self._cancel_at = None
        self._interrupt_sent = False
        self._closed_input = False
        self._thread = None
        self._turn = None
        self._started_turn = False
        self._terminal = None
        self._problem = None
        self._known_tools = set()
        self._active_tools = set()
        self._active_items = set()
        self._context_limit = self._context_used = self._turn_duration = None
        self._context_sample_precedes_compaction = False
        self._last_usage = self._total_usage = None
        self._baseline = None if resume else dict.fromkeys(_USAGE, 0)
        self._compactions = 0
        self._command_durations = {}
        self._usage_regressed = False
        self._pause_reason = None
        self._quota_windows = None
        self._quota_pause = None
        self._waited = False

    def _emit(self, event):
        text = json.dumps(event, ensure_ascii=False) + "\n"
        while self._event_bytes + len(text) > 48 * 1024 and len(self._events) > 1:
            self._event_bytes -= len(self._events.pop(1))
            self._truncated = True
        self._events.append(text)
        self._event_bytes += len(text)

    def _send(self, message):
        self._queue.put_nowait(json.dumps(message).encode("ascii") + b"\n")

    def _request(self, method, params, callback):
        self._sequence += 1
        self._replies[self._sequence] = callback
        self._send({"id": self._sequence, "method": method, "params": params})

    def _writer(self):
        try:
            while (frame := self._queue.get()) is not None:
                self.process.write_stdin(frame)
            self.process.close_stdin()
        except OSError:
            self._write_failed.set()

    def _close(self):
        if not self._closed_input:
            self._closed_input = True
            self._queue.put_nowait(None)

    def _initialize(self, _):
        self._send({"method": "initialized", "params": {}})
        if not self._cancelled.is_set():
            self._request("config/read", {"cwd": self.cwd, "includeLayers": False}, self._configured)

    def _configured(self, result):
        config = result.get("config")
        features = config.get("features") if isinstance(config, dict) else None
        if (not isinstance(features, dict) or any(features.get(key) is not False for key in ("hooks", "plugins", "apps"))
                or config.get("approval_policy") != "never" or config.get("model_provider") != "openai"
                or config.get("forced_login_method") != "chatgpt" or config.get("service_tier") != "default"
                or config.get("web_search") != "disabled" or config.get("mcp_servers") != {}
                or config.get("chatgpt_base_url") not in (None, "https://chatgpt.com/backend-api/")
                or any(config.get(key) for key in ("hooks", "plugins", "notify", "model_providers", "openai_base_url"))):
            self._fail("app_server_config_unconfirmed")
            return
        if self._cancelled.is_set():
            return
        params = {"cwd": self.cwd, "approvalPolicy": "never",
                  "sandbox": "workspace-write" if self.mode == "edit" else "read-only",
                  "modelProvider": "openai", "serviceTier": "default"}
        if self.model:
            params["model"] = self.model
        if self.resume:
            params.update(threadId=self.resume, excludeTurns=True)
        self._request("thread/resume" if self.resume else "thread/start", params, self._opened)

    def _opened(self, result):
        thread = result.get("thread")
        ident = _identifier(thread.get("id")) if isinstance(thread, dict) else None
        sandbox = "workspaceWrite" if self.mode == "edit" else "readOnly"
        applied = result.get("sandbox")
        if (not ident or (self.resume and ident != self.resume)
                or result.get("modelProvider") != "openai"
                or result.get("approvalPolicy") != "never" or not isinstance(applied, dict)
                or applied.get("type") != sandbox or applied.get("networkAccess") is not False
                or result.get("serviceTier") != "default"
                or Path(result.get("cwd") or ".") != Path(self.cwd)):
            self._fail("app_server_scope_unconfirmed")
            return
        self._thread = ident
        self._emit({"type": "thread.started", "thread_id": ident})
        if self._cancelled.is_set():
            return
        policy = {"type": sandbox}
        if self.mode == "edit":
            policy.update(writableRoots=[self.cwd], networkAccess=False,
                          excludeTmpdirEnvVar=True, excludeSlashTmp=True)
        params = {"threadId": ident, "cwd": self.cwd, "approvalPolicy": "never",
                  "sandboxPolicy": policy, "serviceTierForTurn": "default",
                  "input": [{"type": "text", "text": self.prompt}]}
        if self.model:
            params["model"] = self.model
        if self.effort:
            params["effort"] = self.effort
        self._started_turn = True
        self._request("turn/start", params, self._turn_response)

    def _turn_response(self, result):
        turn = result.get("turn")
        ident = _identifier(turn.get("id")) if isinstance(turn, dict) else None
        if ident is None or (self._turn is not None and self._turn != ident):
            self._fail("app_server_turn_unconfirmed")
            return
        self._turn = ident

    def _fail(self, code):
        self._problem = code
        self._close()

    def _handle(self, message):
        if not isinstance(message, dict) or self._problem:
            return
        method = message.get("method")
        if self._terminal and method != "thread/tokenUsage/updated":
            return
        if "id" in message:
            if method is not None:
                # This transport cannot grant approvals or service arbitrary tool requests.
                self._fail("app_server_approval_required")
                return
            ident = message["id"]
            callback = self._replies.pop(ident, None) if type(ident) is int else None
            if callback is not None:
                result = message.get("result")
                if isinstance(result, dict):
                    callback(result)
                else:
                    self._fail("app_server_request_rejected")
            return
        params = message.get("params")
        if not isinstance(params, dict):
            return
        if method == "account/rateLimits/updated":
            windows, reached, extra = agent_accounts.parse_codex_limits(params)
            if windows is not None:
                self._quota_windows = windows
            if reached or extra:
                self._quota_pause = "additional_credits_reported" if extra else "provider_quota_reached"
                if not self._started_turn:
                    self._fail(self._quota_pause)
            return
        if method == "thread/tokenUsage/updated":
            expected = self._thread or self.resume
            if expected and params.get("threadId") == expected:
                self._update_usage(params)
            return
        if not self._thread or params.get("threadId") != self._thread:
            return
        if method in ("turn/started", "turn/completed"):
            turn = params.get("turn")
            ident = _identifier(turn.get("id")) if isinstance(turn, dict) else None
            if not ident or not self._started_turn or (self._turn and ident != self._turn):
                return
            self._turn = ident
            if method == "turn/started":
                self._emit({"type": "turn.started"})
            else:
                self._finish_turn(turn)
            return
        if not self._turn or params.get("turnId") != self._turn:
            return
        if method in ("item/started", "item/completed"):
            self._observe_item(method, params.get("item"))

    def _update_usage(self, params):
        obj = params.get("tokenUsage")
        if not isinstance(obj, dict):
            return
        total = _token_usage(obj.get("total"))
        if not self._started_turn:
            self._baseline = total
            return
        if not self._turn or params.get("turnId") != self._turn:
            return
        if total is not None:
            if self._total_usage and any(value < self._total_usage.get(key, 0) for key, value in total.items()):
                self._usage_regressed = True
            self._total_usage = total
        raw = obj.get("last")
        self._last_usage = _token_usage(raw)
        self._context_used = _number(raw.get("totalTokens")) if isinstance(raw, dict) else None
        self._context_limit = _number(obj.get("modelContextWindow"))
        self._context_sample_precedes_compaction = False

    def _observe_item(self, method, item):
        if not isinstance(item, dict):
            return
        kind, ident = item.get("type"), _identifier(item.get("id"))
        if ident is not None:
            if method == "item/started":
                self._active_items.add(ident)
            else:
                self._active_items.discard(ident)
        if kind in _TOOL_KINDS and ident is not None:
            self._known_tools.add(ident)
            if method == "item/started":
                self._active_tools.add(ident)
            else:
                self._active_tools.discard(ident)
                if kind == "commandExecution":
                    duration = _number(item.get("durationMs"))
                    if duration is not None:
                        self._command_durations[ident] = duration
            self._emit({"type": method.replace("/", "."), "item": {"type": _TOOL_KINDS[kind], "id": ident}})
        elif kind == "contextCompaction" and method == "item/completed":
            self._compactions += 1
            self._context_sample_precedes_compaction = self._context_used is not None
        elif kind == "agentMessage" and method == "item/completed" and isinstance(item.get("text"), str):
            self._emit({"type": "item.completed", "item": {"type": "agent_message", "text": item["text"][:8000]}})

    def _finish_turn(self, turn):
        state = turn.get("status")
        if state not in ("completed", "interrupted", "failed"):
            self._fail("app_server_turn_unconfirmed")
            return
        self._terminal = state
        self._turn_duration = _number(turn.get("durationMs"))
        if state == "completed":
            self._emit({"type": "turn.completed"})
        elif state == "failed":
            error = turn.get("error")
            kind = error.get("codexErrorInfo") if isinstance(error, dict) else None
            if kind == "usageLimitExceeded":
                self._emit({"type": "turn.failed", "error": {"message": "usage limit"}})
            else:
                self._emit({"type": "turn.failed"})
        self._close()

    def _feed(self, chunk):
        with self._lock:
            self._input.extend(chunk)
            while (end := self._input.find(b"\n")) >= 0:
                if end > MAX_FRAME:
                    self._fail("app_server_frame_too_large")
                    self._input.clear()
                    return
                frame = bytes(self._input[:end])
                del self._input[:end + 1]
                try:
                    message = json.loads(frame)
                except (ValueError, UnicodeError):
                    self._fail("app_server_invalid_frame")
                    return
                self._handle(message)
            if len(self._input) > MAX_FRAME:
                self._fail("app_server_frame_too_large")
                self._input.clear()

    def _tick(self):
        with self._lock:
            if self._write_failed.is_set() and not self._terminal:
                self._problem = self._problem or "app_server_write_failed"
                self.process.cancel()
                return
            if self._problem:
                self.process.cancel()
                return
            usage, _ = self._usage()
            spent = (usage["input_tokens"] - usage["cached_input_tokens"] + usage["output_tokens"]
                     + usage.get("cache_creation_input_tokens", 0)) if usage else None
            if not self._terminal and not self._active_items:
                if self._quota_pause:
                    self._pause_reason = self._quota_pause
                elif self._pause_at is not None and spent is not None and spent >= self._pause_at:
                    self._pause_reason = "reported_budget_reached" if spent >= self.remaining else "reported_budget_reserve"
                if self._pause_reason:
                    self._cancelled.set()
            if self._terminal or not self._cancelled.is_set():
                return
            if self._cancel_at is None:
                self._cancel_at = time.monotonic()
            if self._turn and not self._interrupt_sent:
                self._request("turn/interrupt", {"threadId": self._thread, "turnId": self._turn}, lambda _: None)
                self._interrupt_sent = True
            if not self._started_turn or time.monotonic() - self._cancel_at >= GRACE_SECONDS:
                self.process.cancel()

    def cancel(self):
        with self._lock:
            if self._terminal or not self.process.is_running():
                return False
            self._cancelled.set()
            return True

    def wait(self, timeout=None):
        with self._lock:
            if self._waited:
                raise RuntimeError("a execução App Server já foi supervisionada")
            self._waited = True
            self._request("initialize", {"clientInfo": {"name": "lia_studio", "version": "1"}}, self._initialize)
        writer = threading.Thread(target=self._writer, daemon=True)
        writer.start()
        try:
            output = self.process.wait(timeout, on_stdout=self._feed, on_tick=self._tick)
            code = output["exit_code"]
            if self._terminal == "interrupted":
                code = engine_process.CANCEL_EXIT_CODE
            elif self._terminal != "completed" or self._problem:
                code = code or 1
            return {"exit_code": code, **self.snapshot()}
        finally:
            self._close()
            writer.join(1)

    def snapshot(self):
        with self._lock:
            return {"stdout": "".join(self._events), "stderr": "", "truncated": self._truncated}

    def tail_text(self):
        return ""

    def output_silence_ms(self):
        return self.process.output_silence_ms()

    def _usage(self):
        if self._total_usage is not None and self._baseline is not None and not self._usage_regressed:
            delta = {key: value - self._baseline.get(key, 0) for key, value in self._total_usage.items()}
            if all(value >= 0 for value in delta.values()) and delta["cached_input_tokens"] <= delta["input_tokens"]:
                return delta, True
        return self._last_usage, False

    def observation(self, elapsed_ms=None):
        with self._lock:
            raw, complete = self._usage()
            usage = agent_observation.normalize_usage(raw, "codex")
            counted = None if usage is None else usage["fresh_input_tokens"] + (usage["cache_write_tokens"] or 0) + usage["output_tokens"]
            phase = self._terminal or ("tool_active" if self._active_tools else "turn_active" if self._turn else "starting")
            return {"elapsed_ms": elapsed_ms, "source": "codex_app_server", "phase": phase,
                    "turns_started": int(self._turn is not None), "turns_completed": int(self._terminal == "completed"),
                    "tool_calls_observed": len(self._known_tools), "usage": usage, "counted_tokens": counted,
                    "tokens_complete": bool(usage is not None and complete and self._terminal == "completed"),
                    "context_window_used_tokens": self._context_used, "context_window_limit_tokens": self._context_limit,
                    "context_sample_precedes_compaction": self._context_sample_precedes_compaction,
                    "provider_turn_duration_ms": self._turn_duration, "provider_api_duration_ms": None,
                    "reported_command_duration_ms": sum(self._command_durations.values()) if self._command_durations else None,
                    "idle_duration_ms": None, "compactions_observed": self._compactions,
                    "quota_windows": self._quota_windows, "pause_reason": self._pause_reason,
                    "reported_token_pause_at": self._pause_at,
                    "interrupt_confirmed": self._terminal == "interrupted",
                    "protocol_problem": self._problem}


def _token_usage(raw):
    if not isinstance(raw, dict):
        return None
    tokens = {target: _number(raw.get(source)) for target, source in _USAGE.items()}
    if any(tokens[name] is None for name in ("input_tokens", "cached_input_tokens", "output_tokens")):
        return None
    if tokens["cached_input_tokens"] > tokens["input_tokens"]:
        return None
    return {key: value for key, value in tokens.items() if value is not None}
