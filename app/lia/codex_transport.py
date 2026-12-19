"""Private stdio transport for one supervised Codex App Server turn."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import stat
import threading
import time
try:
    import tomllib
except ImportError:  # Other Studio workflows also support Python 3.9/3.10.
    tomllib = None

from .env_contract import Profile, require_child_env
from . import agent_accounts, agent_observation, engine_process, godot
from .storage import StorageError

MAX_FRAME = 2 * 1024 * 1024
GRACE_SECONDS = 7
MAX_DYNAMIC_CALLS = 64
MAX_DYNAMIC_PAYLOAD = 12 * 1024
MAX_PROFILE_CONFIG_BYTES = 4 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_TOOL_KINDS = {"commandExecution": "command_execution", "mcpToolCall": "mcp_tool_call",
               "webSearch": "web_search", "dynamicToolCall": "dynamic_tool_call"}
_INPUT_REQUESTS = {"item/tool/requestUserInput", "mcpServer/elicitation/request"}
TOOL_INTERVENTIONS = frozenset({"windows_dialog_required", "windows_elevation_required",
                                "windows_firewall_preparation_required", "unreal_live_coding_active",
                                "unreal_editor_dialog_required"})
HUMAN_INTERVENTIONS = TOOL_INTERVENTIONS | {"app_server_human_input_required"}
_USAGE = {"input_tokens": "inputTokens", "cached_input_tokens": "cachedInputTokens",
          "output_tokens": "outputTokens", "reasoning_output_tokens": "reasoningOutputTokens",
          "cache_creation_input_tokens": "cacheWriteInputTokens"}


def _identifier(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _number(value):
    return value if type(value) is int and value >= 0 else None


class LocalConfigBlocked(StorageError):
    pass


def _dynamic_configuration(specs, handler, resume, prior):
    def normalize(value):
        if value is None:
            return []
        if not isinstance(value, (list, tuple)) or len(value) > 16:
            raise StorageError("Registro de ferramentas Codex inválido.")
        names = set()
        for spec in value:
            if (not isinstance(spec, dict)
                    or set(spec) - {"type", "name", "description", "inputSchema", "deferLoading"}
                    or spec.get("type") != "function"
                    or not isinstance(spec.get("name"), str) or not _TOOL_NAME.fullmatch(spec["name"])
                    or not isinstance(spec.get("description"), str) or not spec["description"].strip()
                    or not isinstance(spec.get("inputSchema"), dict)
                    or type(spec.get("deferLoading", False)) is not bool
                    or spec["name"] in names):
                raise StorageError("Descritor de ferramenta Codex inválido.")
            names.add(spec["name"])
        try:
            payload = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError) as exc:
            raise StorageError("Descritor de ferramenta Codex deve usar JSON válido.") from exc
        if len(payload) > MAX_DYNAMIC_PAYLOAD:
            raise StorageError("Registro de ferramentas Codex excede o tamanho suportado.")
        return json.loads(payload)

    current = normalize(specs)
    previous = normalize(prior)
    if (current and not callable(handler)) or (not current and handler is not None):
        raise StorageError("Ferramentas Codex exigem um handler local com escopo autorizado.")
    if (resume and json.dumps(current) != json.dumps(previous)) or (not resume and previous):
        raise StorageError("A retomada requer o mesmo registro autorizado de ferramentas da sessão original.")
    return current


def _lstat_if_present(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _check_profile_config(profile: Path):
    try:
        profile = godot._local_path(profile)
    except StorageError as exc:
        # The path validator checks existing ancestors before reporting a missing component.
        if isinstance(exc.__cause__, FileNotFoundError) and _lstat_if_present(profile) is None:
            return
        raise
    if not profile.is_dir() or any(_lstat_if_present(profile / name) for name in ("hooks.json", "rules")):
        raise ValueError
    config = profile / "config.toml"
    if _lstat_if_present(config) is None:
        return
    before = godot._local_path(config).lstat()
    if (tomllib is None or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_size > MAX_PROFILE_CONFIG_BYTES):
        raise ValueError
    signature = godot._signature(before)
    with config.open("rb") as stream:
        if godot._signature(os.fstat(stream.fileno())) != signature:
            raise ValueError
        raw = stream.read(MAX_PROFILE_CONFIG_BYTES + 1)
    if len(raw) != before.st_size or godot._signature(godot._local_path(config).lstat()) != signature:
        raise ValueError

    document = tomllib.loads(raw.decode("utf-8"))
    projects = document.get("projects")
    if set(document) != {"projects"} or not isinstance(projects, dict) or not projects:
        raise ValueError
    for path, entry in projects.items():
        if ("\0" in path or not Path(path).is_absolute() or not isinstance(entry, dict)
                or set(entry) != {"trust_level"} or entry["trust_level"] not in ("trusted", "untrusted")):
            raise ValueError


def _project_config_roots(target: Path):
    if _lstat_if_present(target) is None:
        # Admission can precede creation of the edit worktree. Launch checks it again.
        return ()
    if not godot._local_path(target).is_dir():
        raise ValueError
    folders = []
    for folder in (target, *target.parents):
        folders.append(folder)
        marker = folder / ".git"
        if _lstat_if_present(marker) is not None:
            mode = godot._local_path(marker).lstat().st_mode
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise ValueError
            return folders
    return (target,)


def check_local_config(workspace: Path, cwd: Path, profile: Path):
    """Permit persisted trust and static Unreal config under the App Server policy."""
    from . import unreal_mcp
    try:
        _check_profile_config(profile)
    except (OSError, ValueError, RecursionError, StorageError):
        raise LocalConfigBlocked("O perfil contém camadas Codex locais ou configuração de confiança inválida. "
                                 "Use a execução CLI existente neste projeto.") from None
    ports = set()
    try:
        # The first turn can persist trust, and Codex can match alternate spellings of a path.
        for target in set(_project_config_roots(workspace)) | set(_project_config_roots(cwd)):
            layer = target / ".codex"
            if _lstat_if_present(layer) is None:
                continue
            if not godot._local_path(layer).is_dir():
                raise ValueError
            config = unreal_mcp._project_client(target, "codex", standalone=True)
            if config["state"] not in ("configured", "disabled"):
                raise ValueError
            ports.add(config["port"])
    except (OSError, ValueError, StorageError):
        raise LocalConfigBlocked("O App Server encontrou camadas Codex locais que exigem revisão do proprietário.") from None
    if len(ports) > 1:
        raise LocalConfigBlocked("O endpoint Codex do projeto diverge do worktree.")
    return next(iter(ports), None)


def start(executable, workspace, cwd, env, mode, prompt, *, model="", effort="", resume=None, remaining=None,
          reserve_tokens=0, dynamic_tools=None, tool_handler=None, resume_dynamic_tools=None):
    env = require_child_env(env)
    if env.profile is not Profile.AGENT:
        raise TypeError("o transporte exige ambiente de agente")
    profile = Path(env["CODEX_HOME"])
    port = check_local_config(workspace, cwd, profile)
    specs = _dynamic_configuration(dynamic_tools, tool_handler, resume, resume_dynamic_tools)
    sandbox = "workspace-write" if mode == "edit" else "read-only"
    argv = [executable, *agent_accounts.codex_config(), "app-server", "--listen", "stdio://",
            "-c", 'approval_policy="never"', "-c", f'sandbox_mode="{sandbox}"',
            "-c", 'windows.sandbox="unelevated"', "-c", 'service_tier="default"',
            "-c", 'web_search="disabled"', "-c", "features.hooks=false",
            "-c", "features.plugins=false", "-c", "features.apps=false",
            "-c", "sandbox_workspace_write.network_access=false"]
    if port:
        argv.extend(["-c", f'mcp_servers.unreal-mcp={{url="http://127.0.0.1:{port}/mcp",enabled=false}}'])
    process = engine_process.start(argv, profile, env, stdin_pipe=True)
    try:
        session = Session(process, cwd, mode, prompt, model=model, effort=effort, resume=resume, remaining=remaining,
                       reserve_tokens=reserve_tokens, dynamic_tools=specs, tool_handler=tool_handler,
                       resume_dynamic_tools=specs if resume else None)
        session.disabled_editor_port = port
        return session
    except BaseException:
        process.close()
        raise


class Session:
    def __init__(self, process, cwd, mode, prompt, *, model="", effort="", resume=None, remaining=None,
                 reserve_tokens=0, dynamic_tools=None, tool_handler=None, resume_dynamic_tools=None):
        self.process, self.cwd, self.mode = process, str(cwd), mode
        self.prompt, self.model, self.effort = prompt, model, effort
        self.resume, self.remaining = resume, remaining
        self._pause_at = None if remaining is None else max(1, remaining - reserve_tokens)
        self._queue = queue.Queue(maxsize=16)
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._tool_stop = threading.Event()
        self._dynamic_tools = _dynamic_configuration(dynamic_tools, tool_handler, resume, resume_dynamic_tools)
        self._dynamic_names = {spec["name"] for spec in self._dynamic_tools}
        self._tool_handler = tool_handler
        self._tool_thread = None
        self._cleaning_tool = False
        self._active_call = None
        self._tool_started = None
        self._studio_tool_duration_ms = None
        self._served_calls = set()
        self._write_failed = threading.Event()
        self._input = bytearray()
        self._events = []
        self._event_bytes = 0
        self._truncated = False
        self._replies = {}
        self._sequence = 0
        self._cancel_at = None
        self._operational_deadline = None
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
        try:
            self._queue.put_nowait(json.dumps(message).encode("ascii") + b"\n")
        except queue.Full:
            self._fail("app_server_write_failed")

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
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                self._write_failed.set()
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                self._queue.put_nowait(None)

    def _initialize(self, _):
        self._send({"method": "initialized", "params": {}})
        if not self._cancelled.is_set():
            self._request("config/read", {"cwd": self.cwd, "includeLayers": False}, self._configured)

    def _configured(self, result):
        config = result.get("config")
        features = config.get("features") if isinstance(config, dict) else None
        servers = config.get("mcp_servers") if isinstance(config, dict) else None
        port = getattr(self, "disabled_editor_port", None)
        native_disabled = servers == {}
        if port and isinstance(servers, dict) and set(servers) == {"unreal-mcp"}:
            entry = servers["unreal-mcp"]
            native_disabled = (isinstance(entry, dict) and entry.get("enabled") is False
                               and entry.get("url") == f"http://127.0.0.1:{port}/mcp")
        if (not isinstance(features, dict) or any(features.get(key) is not False for key in ("hooks", "plugins", "apps"))
                or config.get("approval_policy") != "never" or config.get("model_provider") != "openai"
                or config.get("forced_login_method") != "chatgpt" or config.get("service_tier") != "default"
                or config.get("web_search") != "disabled" or not native_disabled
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
        elif self._dynamic_tools:
            params["dynamicTools"] = self._dynamic_tools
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
        self._problem = self._problem or code
        self._tool_stop.set()
        self._close()

    def _tool_cancelled(self):
        return self._cancelled.is_set() or self._tool_stop.is_set()

    def _tool_result(self, ident, result, *, success):
        return {"id": ident, "result": {"success": success, "contentItems": [
            {"type": "inputText", "text": result}]}}

    def _call_tool(self, ident, params):
        if not isinstance(params, dict) or not self._thread or not self._turn or not self._started_turn:
            self._fail("app_server_tool_scope_unconfirmed")
            return
        name, call, args = params.get("tool"), _identifier(params.get("callId")), params.get("arguments")
        valid_id = (type(ident) is int and -(2**63) <= ident < 2**63) or _identifier(ident) is not None
        if (not valid_id or params.get("threadId") != self._thread or params.get("turnId") != self._turn
                or params.get("namespace") is not None or not isinstance(name, str) or name not in self._dynamic_names
                or call is None or not isinstance(args, dict) or call in self._served_calls):
            self._fail("app_server_tool_scope_unconfirmed")
            return
        try:
            payload_size = len(json.dumps(args, allow_nan=False))
        except (TypeError, ValueError, RecursionError):
            self._fail("app_server_tool_scope_unconfirmed")
            return
        if payload_size > MAX_DYNAMIC_PAYLOAD or len(self._served_calls) >= MAX_DYNAMIC_CALLS:
            self._fail("app_server_tool_limit")
            return
        self._served_calls.add(call)
        self._known_tools.add(call)
        if self._active_call or self._tool_cancelled():
            reason = "tool_cancelled" if self._tool_cancelled() else "tool_busy"
            self._send(self._tool_result(ident, json.dumps({"ok": False, "error": reason}), success=False))
            return
        self._active_call = call
        self._tool_started = time.monotonic()
        # A trusted Studio callback can own an engine Job, ACLs and a private
        # profile. Its cleanup must survive the end of the provider process.
        self._tool_thread = threading.Thread(target=self._execute_tool, args=(ident, name, args), daemon=False)
        self._tool_thread.start()

    def _execute_tool(self, ident, name, args):
        blocker = None
        try:
            result = self._tool_handler(name, args, self._tool_cancelled) if not self._tool_cancelled() else None
            if not isinstance(result, dict):
                raise ValueError("invalid tool result")
            text = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            if len(text.encode("utf-8")) > MAX_DYNAMIC_PAYLOAD:
                raise ValueError("oversized tool result")
            success = result.get("ok") is not False
            if not success and result.get("code") in TOOL_INTERVENTIONS:
                blocker = result["code"]
        except Exception:
            text, success = '{"ok":false,"error":"tool_result_unavailable"}', False
        with self._lock:
            elapsed = round((time.monotonic() - self._tool_started) * 1000)
            self._studio_tool_duration_ms = (self._studio_tool_duration_ms or 0) + elapsed
            self._tool_started = None
            self._active_call = None
            if not self._tool_cancelled() and not self._closed_input:
                self._send(self._tool_result(ident, text, success=success))
                if blocker:
                    self._pause_reason = blocker
                    self._cancelled.set()

    def _handle(self, message):
        if not isinstance(message, dict) or self._problem:
            return
        method = message.get("method")
        if self._terminal and method != "thread/tokenUsage/updated":
            return
        if "id" in message:
            if method is not None:
                if method == "item/tool/call":
                    self._call_tool(message["id"], message.get("params"))
                elif isinstance(method, str) and method in _INPUT_REQUESTS and self._is_current_input(message):
                    # Interrupt the turn without answering the request or retaining its payload.
                    self._pause_reason = self._pause_reason or "app_server_human_input_required"
                    self._cancelled.set()
                else:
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

    def _is_current_input(self, message):
        params = message.get("params")
        if not self._turn or not isinstance(params, dict) or params.get("threadId") != self._thread:
            return False
        ident = params.get("turnId")
        return ident == self._turn or (ident is None and message["method"] == "mcpServer/elicitation/request")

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
        if self._active_call and state == "completed":
            self._fail("app_server_tool_result_unconfirmed")
            return
        self._terminal = state
        self._tool_stop.set()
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
                except (ValueError, RecursionError):
                    self._fail("app_server_invalid_frame")
                    return
                self._handle(message)
            if len(self._input) > MAX_FRAME:
                self._fail("app_server_frame_too_large")
                self._input.clear()

    def _tick(self):
        with self._lock:
            if self._write_failed.is_set() and not self._terminal:
                if not self._cancelled.is_set():
                    self._fail("app_server_write_failed")
                self.process.cancel()
                return
            if self._problem:
                self.process.cancel()
                return
            usage, _ = self._usage()
            spent = (usage["input_tokens"] - usage["cached_input_tokens"] + usage["output_tokens"]
                     + usage.get("cache_creation_input_tokens", 0)) if usage else None
            if not self._terminal and not self._cancelled.is_set() and not self._active_items and not self._active_call:
                if self._quota_pause:
                    self._pause_reason = self._quota_pause
                elif self._pause_at is not None and spent is not None and spent >= self._pause_at:
                    self._pause_reason = "reported_budget_reached" if spent >= self.remaining else "reported_budget_reserve"
                if self._pause_reason:
                    self._cancelled.set()
            if (not self._terminal and not self._cancelled.is_set() and self._operational_deadline is not None
                    and time.monotonic() >= self._operational_deadline):
                self._pause_reason = "operational_timeout"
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

    def close(self):
        try:
            with self._lock:
                self._tool_stop.set()
                self._close()
        finally:
            self.process.close()

    def wait(self, timeout=None):
        with self._lock:
            if self._waited:
                raise RuntimeError("a execução App Server já foi supervisionada")
            self._waited = True
            self._operational_deadline = None if timeout is None else time.monotonic() + timeout
        writer = None
        try:
            with self._lock:
                params = {"clientInfo": {"name": "lia_studio", "version": "1"}}
                if self._dynamic_tools:
                    params["capabilities"] = {"experimentalApi": True}
                self._request("initialize", params, self._initialize)
            writer = threading.Thread(target=self._writer, daemon=True)
            writer.start()
            # The operational deadline stops the turn. Keep the existing interrupt grace
            # for acknowledgement and reaping, with a final independent process guard.
            reap_deadline = None if timeout is None else timeout + GRACE_SECONDS + 1
            output = self.process.wait(reap_deadline, on_stdout=self._feed, on_tick=self._tick)
        finally:
            try:
                self.close()
            finally:
                if writer is not None and writer.ident is not None:
                    writer.join(1)
                if self._tool_thread is not None and self._tool_thread.ident is not None:
                    with self._lock:
                        self._cleaning_tool = self._tool_thread.is_alive()
                    try:
                        self._tool_thread.join()
                    finally:
                        with self._lock:
                            self._cleaning_tool = False
        code = output["exit_code"]
        if self._problem:
            code = code if code not in (0, engine_process.CANCEL_EXIT_CODE) else 1
        elif self._terminal == "interrupted" or self._pause_reason in HUMAN_INTERVENTIONS:
            code = engine_process.CANCEL_EXIT_CODE
        elif self._terminal != "completed":
            code = code or 1
        return {"exit_code": code, **self.snapshot()}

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
            measure_inputs = getattr(self._tool_handler, "input_observation", None)
            input_sample = measure_inputs() if callable(measure_inputs) else None
            measure_wait = getattr(self._tool_handler, "admission_observation", None)
            admission = measure_wait() if callable(measure_wait) else None
            raw, complete = self._usage()
            usage = agent_observation.normalize_usage(raw, "codex")
            counted = None if usage is None else usage["fresh_input_tokens"] + (usage["cache_write_tokens"] or 0) + usage["output_tokens"]
            phase = self._terminal or ("tool_active" if self._active_tools or self._active_call
                                       else "turn_active" if self._turn else "starting")
            if self._cleaning_tool:
                phase = "tool_cleanup"
            return {"elapsed_ms": elapsed_ms, "source": "codex_app_server", "phase": phase,
                    "turns_started": int(self._turn is not None), "turns_completed": int(self._terminal == "completed"),
                    "tool_calls_observed": len(self._known_tools), "usage": usage, "counted_tokens": counted,
                    "tokens_complete": bool(usage is not None and complete and self._terminal == "completed"),
                    "context_window_used_tokens": self._context_used, "context_window_limit_tokens": self._context_limit,
                    "context_sample_precedes_compaction": self._context_sample_precedes_compaction,
                    "provider_turn_duration_ms": self._turn_duration, "provider_api_duration_ms": None,
                    "reported_command_duration_ms": sum(self._command_durations.values()) if self._command_durations else None,
                    "studio_tool_duration_ms": self._studio_tool_duration_ms,
                    "studio_engine_inputs": input_sample if isinstance(input_sample, dict) else None,
                    "studio_engine_admission": admission if isinstance(admission, dict) else None,
                    "studio_tool_active_ms": (round((time.monotonic() - self._tool_started) * 1000)
                                              if self._tool_started is not None else None),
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
