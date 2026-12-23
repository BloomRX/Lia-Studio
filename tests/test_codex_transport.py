"""Exercise App Server JSONL through the Windows supervisor without inference."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import codex_transport, engine_process
from app.lia.storage import StorageError

TOOLS = [{"type": "function", "name": "lia_engine_check", "description": "Run a scoped engine check",
          "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}},
                          "additionalProperties": False}}]

SERVER = """
import json, sys, time
from pathlib import Path

root, mode = sys.argv[1:]
dialog_code = {"dynamic-dialog":"windows_dialog_required", "dynamic-editor-modal":"unreal_editor_dialog_required",
               "dynamic-dialog-completed":"windows_dialog_required"}.get(mode)
thread_id, turn_id = "thread-fixture", "turn-fixture"
dynamic = mode.startswith("dynamic") and mode != "dynamic-unscoped"
tool_item = {"type":"dynamicToolCall", "id":"call-fixture"}
def emit(obj):
    print(json.dumps(obj), flush=True)
def notify(method, params):
    emit({"method":method, "params":{"threadId":thread_id, **params}})
def usage():
    parts={"inputTokens":40,"cachedInputTokens":10,"outputTokens":5,"reasoningOutputTokens":2,"totalTokens":45}
    notify("thread/tokenUsage/updated", {"turnId":turn_id,"tokenUsage":{"last":parts,"total":parts,"modelContextWindow":128}})
def tool_call():
    emit({"id":400,"method":"item/tool/call","params":{
        "threadId":"wrong" if mode == "dynamic-wrong-thread" else thread_id,
        "turnId":"wrong" if mode == "dynamic-wrong-turn" else turn_id,
        "callId":"call-fixture","tool":"arbitrary_command" if mode == "dynamic-other-tool" else "lia_engine_check",
        "namespace":"unrelated" if mode == "dynamic-namespace" else None,
        "arguments":{"target":"private-fixture-target"}}})
for line in sys.stdin:
    request = json.loads(line)
    method, ident = request.get("method"), request.get("id")
    if method is None:
        assert dialog_code or mode in ("dynamic", "dynamic-resume", "dynamic-failure", "dynamic-replayed", "dynamic-budget"), mode
        assert ident == 400
        reply = request["result"]
        assert reply["success"] == (mode != "dynamic-failure" and dialog_code is None)
        assert reply["contentItems"][0]["type"] == "inputText"
        assert json.loads(reply["contentItems"][0]["text"]) == (
            {"ok":False,"error":"tool_result_unavailable"} if mode == "dynamic-failure"
            else {"ok":False,"code":dialog_code} if dialog_code
            else {"ok":True,"evidence":"private-fixture-evidence"})
        notify("item/completed", {"turnId":turn_id,"item":tool_item})
        if mode == "dynamic-replayed":
            tool_call()
        elif mode == "dynamic-dialog-completed" or (mode != "dynamic-budget" and not dialog_code):
            notify("turn/completed", {"turn":{"id":turn_id,"status":"completed","durationMs":50}})
            if mode == "dynamic-dialog-completed":
                break
        continue
    if ident is None:
        continue
    if method == "initialize":
        assert request["params"].get("capabilities") == ({"experimentalApi":True} if dynamic else None)
        data = {}
    elif method == "config/read":
        data = {"config":{"features":{"hooks":False,"plugins":False,"apps":False},
                          "approval_policy":"never","model_provider":"openai","forced_login_method":"chatgpt",
                          "service_tier":"default","web_search":"disabled","mcp_servers":{}}}
        if mode == "unsafe":
            data["config"]["mcp_servers"] = {"unapproved":{"enabled":True}}
    elif method in ("thread/start", "thread/resume"):
        if dynamic and mode != "dynamic-resume":
            assert method == "thread/start"
            spec, = request["params"]["dynamicTools"]
            assert spec["type"] == "function" and spec["name"] == "lia_engine_check"
            assert spec["inputSchema"]["additionalProperties"] is False
        else:
            assert "dynamicTools" not in request["params"]
        if mode in ("dynamic-resume", "resume-after-input"):
            assert method == "thread/resume" and request["params"]["threadId"] == thread_id
        if method == "thread/resume" and mode == "resume-baseline":
            previous={"inputTokens":30,"cachedInputTokens":10,"outputTokens":3,"reasoningOutputTokens":0}
            notify("thread/tokenUsage/updated", {"turnId":"previous-turn",
                                                  "tokenUsage":{"total":previous,"modelContextWindow":128}})
        data = {"thread":{"id":thread_id},"modelProvider":"openai","approvalPolicy":"never",
                "sandbox":{"type":"workspaceWrite","networkAccess":False},"cwd":root,"serviceTier":"default"}
        if mode == "scope_changed":
            data["sandbox"]["networkAccess"] = True
    elif method == "turn/start":
        policy = request["params"]["sandboxPolicy"]
        assert policy["type"] == "workspaceWrite" and policy["networkAccess"] is False
        assert policy["writableRoots"] == [root] and request["params"]["approvalPolicy"] == "never"
        if mode == "persist-trust":
            config = Path("config.toml")
            if not config.exists():
                config.write_text(f"[projects.'{root}']\\n" 'trust_level = "trusted"\\n', encoding="utf-8")
        Path(root, "turn-started.txt").touch()
        emit({"id":ident,"result":{"turn":{"id":turn_id}}})
        notify("turn/started", {"turn":{"id":turn_id}})
        if mode in ("complete", "resume-baseline", "resume-after-input", "persist-trust"):
            if mode == "resume-after-input":
                assert Path(root, "before-input.txt").read_text() == "checkpoint fixture"
            usage()
            notify("item/completed", {"turnId":turn_id,"item":{"type":"contextCompaction","id":"compaction"}})
            notify("item/completed", {"turnId":turn_id,"item":{"type":"agentMessage","text":"fixture answer"}})
            notify("turn/completed", {"turn":{"id":turn_id,"status":"completed","durationMs":50}})
        elif mode == "approval":
            emit({"id":"approval","method":"item/commandExecution/requestApproval","params":{}})
        elif mode in ("user-input", "mcp-input", "foreign-input"):
            Path(root, "before-input.txt").write_text("checkpoint fixture")
            method = "mcpServer/elicitation/request" if mode == "mcp-input" else "item/tool/requestUserInput"
            params = {"threadId":"foreign" if mode == "foreign-input" else thread_id,
                      "message":"fixture payload that must not be retained"}
            if mode != "mcp-input":
                params["turnId"] = turn_id
            emit({"id":"input", "method":method, "params":params})
        elif mode.startswith("dynamic"):
            if mode not in ("dynamic-cancel", "dynamic-budget"):
                notify("item/started", {"turnId":turn_id,"item":tool_item})
            tool_call()
            if mode == "dynamic-budget":
                usage()
            if mode == "dynamic-crash":
                time.sleep(.2)
                sys.exit(19)
        else:
            item={"type":"commandExecution","id":"command-fixture"}
            notify("item/started", {"turnId":turn_id,"item":item})
            usage()
            if mode == "quota":
                emit({"method":"account/rateLimits/updated","params":{
                    "rateLimits":{"limitId":"codex","primary":{"usedPercent":100,"resetsAt":1700000000}}}})
            time.sleep(.25)
            notify("item/completed", {"turnId":turn_id,"item":{**item,"durationMs":250}})
        continue
    elif method == "turn/interrupt":
        assert request["params"] == {"threadId":thread_id,"turnId":turn_id}
        emit({"id":ident,"result":{}})
        if mode != "unresponsive":
            notify("turn/completed", {"turn":{"id":turn_id,"status":"interrupted","durationMs":360}})
        continue
    else:
        raise AssertionError(method)
    emit({"id":ident,"result":data})
"""

SUPERVISED_TREE = """
from pathlib import Path
import subprocess, sys, time

child = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"],
                         creationflags=subprocess.CREATE_NO_WINDOW)
Path("child-pid.txt").write_text(str(child.pid), encoding="ascii")
time.sleep(60)
"""


def trust_record(path, level="trusted"):
    return f"[projects.'{path}']\n" f'trust_level = "{level}"\n'


class CodexLocalConfigTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.root / "workspace"
        self.cwd = self.workspace / "Game" / "Source"
        self.cwd.mkdir(parents=True)
        (self.workspace / ".git").mkdir()
        self.profile = self.root / "perfil-privado-fixture"
        self.profile.mkdir()
        self.config = self.profile / "config.toml"

    def check(self):
        return codex_transport.check_local_config(self.workspace, self.cwd, self.profile)

    def assert_profile_blocked(self):
        with self.assertRaisesRegex(codex_transport.LocalConfigBlocked, "O perfil contém camadas Codex") as error:
            self.check()
        self.assertNotIn(self.profile.name, str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_accepts_missing_profile_without_creating_it(self):
        self.profile.rmdir()
        self.assertIsNone(self.check())
        self.assertFalse(self.profile.exists())

    def test_accepts_only_trust_records_without_rewriting_them(self):
        records = trust_record(self.workspace) + trust_record(self.root / "old.workspace", "untrusted")
        raw = records.encode("utf-8")
        raw += b"#" * (4096 - len(raw))
        self.config.write_bytes(raw)
        self.assertIsNone(self.check())
        self.assertEqual(self.config.read_bytes(), raw)

    def test_rejects_empty_malformed_or_non_trust_settings(self):
        trust = trust_record(self.workspace)
        for content in ("", "[projects]", "[projects\n", trust + trust, 'projects = "trusted"',
                        trust_record(self.workspace, "unknown"), trust.replace('"trusted"', "true"),
                        trust_record("relative/path"), trust + 'extra = "local"\n',
                        trust + '\n[projects]\nextra = true\n',
                        'approval_policy = "never"\n' + trust, trust + "\n[mcp_servers.native]\n"):
            with self.subTest(content=content):
                self.config.write_text(content, encoding="utf-8")
                self.assert_profile_blocked()

    def test_rejects_oversized_profile_config(self):
        trust = trust_record(self.workspace).encode("utf-8")
        self.config.write_bytes(trust + b"#" * (4097 - len(trust)))
        self.assert_profile_blocked()

    def test_rejects_profile_config_without_tomllib(self):
        self.config.write_text(trust_record(self.workspace), encoding="utf-8")
        with patch.object(codex_transport, "tomllib", None):
            self.assert_profile_blocked()

    def test_profile_hooks_and_rules_block_even_with_valid_trust(self):
        self.config.write_text(trust_record(self.workspace), encoding="utf-8")
        hooks, rules = self.profile / "hooks.json", self.profile / "rules"
        hooks.touch()
        self.assert_profile_blocked()
        hooks.unlink()
        rules.mkdir()
        self.assert_profile_blocked()

    def test_profile_config_rejects_symlink(self):
        target = self.root / "target.toml"
        target.write_text(trust_record(self.workspace), encoding="utf-8")
        try:
            self.config.symlink_to(target)
        except OSError as exc:
            if os.environ.get("LIA_EXIGE_LINKS") == "1":
                self.fail("Não foi possível criar o link simbólico exigido.")
            if getattr(exc, "winerror", None) != 1314:
                raise
            self.skipTest("Windows exige privilégio para criar symlink de arquivo")
        self.assert_profile_blocked()

    def test_profile_config_rejects_symlink_metadata_without_opening_file(self):
        lstat = Path.lstat

        def link_metadata(path):
            return SimpleNamespace(st_mode=stat.S_IFLNK) if path == self.config else lstat(path)

        with patch.object(Path, "lstat", link_metadata), patch.object(Path, "open") as open_file:
            self.assert_profile_blocked()
            open_file.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "junction do Windows")
    def test_rejects_reparse_points_for_profile_and_project_layer(self):
        import _winapi

        real_profile = self.profile
        (real_profile / "config.toml").write_text(trust_record(self.workspace), encoding="utf-8")
        self.profile = self.root / "profile-junction"
        _winapi.CreateJunction(str(real_profile), str(self.profile))
        self.assert_profile_blocked()
        self.profile /= "missing"
        self.assert_profile_blocked()
        self.profile = real_profile

        static_layer = self.root / "static"
        static_layer.mkdir()
        (static_layer / "config.toml").write_text(
            '[mcp_servers.unreal-mcp]\nurl="http://127.0.0.1:7322/mcp"\n', encoding="utf-8")
        _winapi.CreateJunction(str(static_layer), str(self.cwd.parent / ".codex"))
        with self.assertRaisesRegex(codex_transport.LocalConfigBlocked, "revisão do proprietário"):
            self.check()

    def test_rejects_non_static_layers_between_cwd_and_git_root(self):
        layer = self.cwd.parent / ".codex"
        layer.mkdir()
        for path in (layer / "config.toml", layer / "hooks.json", layer / "rules"):
            path.write_text('model = "fixture"\n' if path.name == "config.toml" else "", encoding="utf-8")
            for trust_path in (None, self.workspace, self.cwd, self.cwd.parent, self.root / "other"):
                with self.subTest(layer=path.name, trust=trust_path):
                    if trust_path is None:
                        self.config.unlink(missing_ok=True)
                    else:
                        self.config.write_text(trust_record(trust_path), encoding="utf-8")
                    with self.assertRaisesRegex(codex_transport.LocalConfigBlocked, "revisão do proprietário"):
                        self.check()
            path.unlink()

    def test_profile_trust_preserves_static_unreal_exception_at_git_ancestor(self):
        self.config.write_text(trust_record(self.workspace), encoding="utf-8")
        layer = self.cwd.parent / ".codex"
        layer.mkdir()
        endpoint = '[mcp_servers.unreal-mcp]\nurl="http://127.0.0.1:7322/mcp"\n'
        (layer / "config.toml").write_text(endpoint, encoding="utf-8")
        self.assertEqual(self.check(), 7322)
        (self.cwd / ".codex").mkdir()
        (self.cwd / ".codex/config.toml").write_text(endpoint.replace("7322", "7323"), encoding="utf-8")
        with self.assertRaisesRegex(codex_transport.LocalConfigBlocked, "diverge"):
            self.check()

    def test_stops_at_worktree_git_file_and_allows_pending_worktree(self):
        outer = self.root / "worktrees"
        pending = outer / "pending"
        (outer / ".codex").mkdir(parents=True)
        (outer / ".git").mkdir()
        self.assertIsNone(codex_transport.check_local_config(self.workspace, pending, self.profile))
        pending.mkdir()
        (pending / ".git").write_text("gitdir: ../metadata\n", encoding="utf-8")
        self.config.write_text(trust_record(pending), encoding="utf-8")
        self.assertIsNone(codex_transport.check_local_config(self.workspace, pending, self.profile))


@unittest.skipUnless(os.name == "nt", "Windows Job Object")
class CodexTransportTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()

    def session(self, mode, **options):
        proc = engine_process.start([sys.executable, "-I", "-S", "-B", "-c", SERVER, str(self.cwd), mode],
                                    self.cwd, engine_process.minimal_env(), stdin_pipe=True)
        return codex_transport.Session(proc, self.cwd, "edit", "fixture prompt", **options)

    def supervised_tree(self):
        import _winapi

        process = engine_process.start([sys.executable, "-I", "-S", "-B", "-c", SUPERVISED_TREE],
                                       self.cwd, engine_process.minimal_env(), stdin_pipe=True)
        self.addCleanup(process.close)
        marker = self.cwd / "child-pid.txt"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and (child_pid := marker.read_text(encoding="ascii")).isdecimal():
                break
            time.sleep(.02)
        else:
            self.fail("o descendente da fixture não informou seu PID")

        handles = []
        for pid in (process.pid, int(child_pid)):
            handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            self.addCleanup(_winapi.CloseHandle, handle)
            self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_TIMEOUT)
            handles.append(handle)
        return process, handles

    def assert_tree_stopped(self, process, handles):
        import _winapi

        for handle in handles:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), _winapi.WAIT_OBJECT_0)
        self.assertFalse(process.is_running())
        self.assertIsNone(process._process)
        self.assertIsNone(process._job)
        self.assertIsNone(process._stdin)
        self.assertIsNone(process._stdout.pipe)
        self.assertIsNone(process._stderr.pipe)

    def test_session_construction_failure_closes_running_job(self):
        process, handles = self.supervised_tree()
        with (patch.object(engine_process, "start", return_value=process),
              patch.object(codex_transport, "Session", side_effect=RuntimeError("fixture post-launch failure"))):
            with self.assertRaisesRegex(RuntimeError, "fixture post-launch failure"):
                codex_transport.start("fixture", self.cwd, self.cwd, env_for(EnvProfile.AGENT, os.environ, {"CODEX_HOME": str(self.cwd)}),
                                      "edit", "fixture prompt")
        self.assert_tree_stopped(process, handles)

    def test_writer_start_failure_closes_running_job(self):
        process, handles = self.supervised_tree()
        run = codex_transport.Session(process, self.cwd, "edit", "fixture prompt")
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("fixture writer start failure")):
            with self.assertRaisesRegex(RuntimeError, "fixture writer start failure"):
                run.wait(10)
        self.assert_tree_stopped(process, handles)

    def test_cancel_with_closed_input_stops_job_without_protocol_error(self):
        process, handles = self.supervised_tree()
        run = codex_transport.Session(process, self.cwd, "edit", "fixture prompt")
        process.close_stdin()
        self.assertTrue(run.cancel())
        tick = run._tick

        def tick_after_writer_observes_pipe():
            self.assertTrue(run._write_failed.wait(5))
            tick()

        with patch.object(run, "_tick", side_effect=tick_after_writer_observes_pipe):
            result = run.wait(10)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertIsNone(run.observation()["protocol_problem"])
        self.assertFalse(run.observation()["interrupt_confirmed"])
        self.assert_tree_stopped(process, handles)

    def test_completed_turn_reports_window_and_usage_without_counting_cache_twice(self):
        run = self.session("complete")
        result = run.wait(10)
        seen = run.observation()
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual((seen["context_window_used_tokens"], seen["context_window_limit_tokens"]), (45, 128))
        self.assertEqual((seen["counted_tokens"], seen["tokens_complete"]), (35, True))
        self.assertEqual(seen["usage"]["cache_read_tokens"], 10)
        self.assertEqual((seen["compactions_observed"], seen["provider_turn_duration_ms"]), (1, 50))
        self.assertTrue(seen["context_sample_precedes_compaction"])
        self.assertIn("fixture answer", result["stdout"])
        self.assertNotIn("fixture prompt", result["stdout"])

    def test_unattended_input_interrupts_only_its_turn_and_resumes_its_checkpoint(self):
        for mode in ("user-input", "mcp-input"):
            with self.subTest(mode=mode):
                run = self.session(mode)
                independent = self.session("complete")
                with ThreadPoolExecutor(2) as executor:
                    waiting = executor.submit(run.wait, 10)
                    self.assertEqual(executor.submit(independent.wait, 10).result(12)["exit_code"], 0)
                    result = waiting.result(12)
                seen = run.observation()
                self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
                self.assertTrue(seen["interrupt_confirmed"])
                self.assertEqual(seen["pause_reason"], "app_server_human_input_required")
                self.assertNotIn("fixture payload", result["stdout"])
                self.assertFalse(run.process.is_running())
                resumed = self.session("resume-after-input", resume=run._thread)
                self.assertEqual(resumed.wait(10)["exit_code"], 0)
        foreign = self.session("foreign-input")
        self.assertNotEqual(foreign.wait(10)["exit_code"], 0)
        self.assertEqual(foreign.observation()["protocol_problem"], "app_server_approval_required")

    def test_manual_interrupt_waits_for_acknowledged_turn_and_retains_session(self):
        run = self.session("manual")
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(run.wait, 10)
            for _ in range(100):
                if run.observation()["phase"] == "tool_active":
                    break
                time.sleep(.02)
            self.assertTrue(run.cancel())
            result = future.result(12)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertTrue(run.observation()["interrupt_confirmed"])
        self.assertIn("thread-fixture", result["stdout"])

    def test_operational_deadline_interrupts_the_turn_and_preserves_session_with_or_without_ack(self):
        for mode, acknowledged in (("manual", True), ("unresponsive", False)):
            with self.subTest(mode=mode), patch.object(codex_transport, "GRACE_SECONDS", .6):
                run = self.session(mode)
                result = run.wait(1.5)
                observation = run.observation()
                self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
                self.assertEqual(observation["pause_reason"], "operational_timeout")
                self.assertEqual(observation["interrupt_confirmed"], acknowledged)
                self.assertIn("thread-fixture", result["stdout"])
                self.assertIsNone(observation["protocol_problem"])

    def test_reported_budget_waits_for_active_tool_then_requests_interrupt(self):
        run = self.session("budget", remaining=30)
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(run.wait, 10)
            for _ in range(100):
                obs = run.observation()
                if obs["phase"] == "tool_active" and obs["counted_tokens"] == 35:
                    break
                time.sleep(.01)
            self.assertEqual(obs["phase"], "tool_active", obs)
            self.assertIsNone(obs["pause_reason"])
            result = future.result(12)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertEqual(run.observation()["pause_reason"], "reported_budget_reached")
        self.assertTrue(run.observation()["interrupt_confirmed"])
        self.assertEqual(run.observation()["reported_command_duration_ms"], 250)

    def test_official_limit_update_pauses_without_spawning_another_account(self):
        run = self.session("quota")
        result = run.wait(10)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        observed = run.observation()
        self.assertEqual(observed["pause_reason"], "provider_quota_reached")
        self.assertEqual(observed["quota_windows"][0]["used_percent"], 100)
        self.assertTrue(observed["interrupt_confirmed"])

    def test_budget_margin_requests_pause_before_observed_limit(self):
        run = self.session("budget", remaining=40, reserve_tokens=6)
        result = run.wait(10)
        observed = run.observation()
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertEqual((observed["reported_token_pause_at"], observed["counted_tokens"]), (34, 35))
        self.assertEqual(observed["pause_reason"], "reported_budget_reserve")
        self.assertTrue(observed["interrupt_confirmed"])

    def test_missing_interrupt_confirmation_falls_back_to_supervised_cancellation(self):
        run = self.session("unresponsive", remaining=30)
        with patch.object(codex_transport, "GRACE_SECONDS", .1):
            result = run.wait(10)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertFalse(run.observation()["interrupt_confirmed"])
        self.assertIn("thread-fixture", result["stdout"])

    def test_rejected_configuration_readiness_and_approval_do_not_advance(self):
        for mode, reason in (("unsafe", "app_server_config_unconfirmed"),
                             ("scope_changed", "app_server_scope_unconfirmed"),
                             ("approval", "app_server_approval_required")):
            with self.subTest(mode=mode):
                run = self.session(mode)
                self.assertNotEqual(run.wait(10)["exit_code"], 0)
                self.assertEqual(run.observation()["protocol_problem"], reason)
                self.assertEqual((self.cwd / "turn-started.txt").exists(), mode == "approval")

    def test_resume_without_usage_baseline_is_partial(self):
        run = self.session("complete", resume="thread-fixture")
        self.assertEqual(run.wait(10)["exit_code"], 0)
        self.assertEqual(run.observation()["counted_tokens"], 35)
        self.assertFalse(run.observation()["tokens_complete"])

    def test_resume_with_reported_baseline_counts_only_the_new_turn(self):
        run = self.session("resume-baseline", resume="thread-fixture")
        self.assertEqual(run.wait(10)["exit_code"], 0)
        self.assertEqual(run.observation()["counted_tokens"], 12)
        self.assertTrue(run.observation()["tokens_complete"])

    def test_dynamic_call_works_for_new_thread_and_authorized_resume(self):
        for mode in ("dynamic", "dynamic-resume"):
            with self.subTest(mode=mode):
                calls = []

                def call(name, arguments, is_cancelled):
                    calls.append((name, arguments, is_cancelled()))
                    return {"ok": True, "evidence": "private-fixture-evidence"}

                resume = {"resume": "thread-fixture", "resume_dynamic_tools": TOOLS} if mode == "dynamic-resume" else {}
                run = self.session(mode, dynamic_tools=TOOLS, tool_handler=call, **resume)
                result = run.wait(10)
                self.assertEqual(result["exit_code"], 0, run.observation())
                self.assertEqual(calls, [("lia_engine_check", {"target": "private-fixture-target"}, False)])
                self.assertIn("dynamic_tool_call", result["stdout"])
                self.assertNotIn("private-fixture", result["stdout"])
                self.assertEqual(run.observation()["tool_calls_observed"], 1)
                self.assertGreaterEqual(run.observation()["studio_tool_duration_ms"], 0)
                self.assertIsNone(run.observation()["studio_tool_active_ms"])

    def test_unscoped_registered_lookalike_and_mismatched_calls_stop(self):
        for mode in ("dynamic-unscoped", "dynamic-wrong-thread", "dynamic-wrong-turn", "dynamic-other-tool",
                     "dynamic-namespace", "dynamic-replayed"):
            with self.subTest(mode=mode):
                calls = []

                def call(name, _arguments, _is_cancelled):
                    calls.append(name)
                    return {"ok": True, "evidence": "private-fixture-evidence"}

                options = {} if mode == "dynamic-unscoped" else {"dynamic_tools": TOOLS, "tool_handler": call}
                run = self.session(mode, **options)
                self.assertNotEqual(run.wait(10)["exit_code"], 0)
                self.assertEqual(run.observation()["protocol_problem"], "app_server_tool_scope_unconfirmed")
                self.assertEqual(calls, ["lia_engine_check"] if mode == "dynamic-replayed" else [])

    def test_dynamic_cancellation_reaches_callback_and_live_turn(self):
        started, stopped = threading.Event(), threading.Event()

        def call(_name, _arguments, is_cancelled):
            started.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if is_cancelled():
                    stopped.set()
                    break
                time.sleep(.01)
            return {"ok": False}

        run = self.session("dynamic-cancel", dynamic_tools=TOOLS, tool_handler=call)
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(run.wait, 10)
            self.assertTrue(started.wait(5))
            self.assertEqual(run.observation()["phase"], "tool_active")
            self.assertGreaterEqual(run.observation()["studio_tool_active_ms"], 0)
            self.assertIsNone(run.observation()["studio_tool_duration_ms"])
            self.assertTrue(run.cancel())
            result = future.result(6)
        self.assertTrue(stopped.is_set())
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertTrue(run.observation()["interrupt_confirmed"])

    def test_provider_can_exit_while_owned_tool_finishes_cleanup(self):
        started, cleaning, release = threading.Event(), threading.Event(), threading.Event()

        def call(_name, _arguments, is_cancelled):
            started.set()
            while not is_cancelled():
                if release.wait(.02):
                    return {"ok": False}
            cleaning.set()
            release.wait(5)
            return {"ok": False}

        with patch.object(codex_transport, "GRACE_SECONDS", .2), ThreadPoolExecutor(1) as executor:
            run = self.session("dynamic-cancel", dynamic_tools=TOOLS, tool_handler=call)
            future = executor.submit(run.wait, 10)
            try:
                self.assertTrue(started.wait(4))
                self.assertTrue(run.cancel())
                self.assertTrue(cleaning.wait(3))
                end = time.monotonic() + 3
                while run.observation()["phase"] != "tool_cleanup" and time.monotonic() < end:
                    time.sleep(.02)
                self.assertEqual(run.observation()["phase"], "tool_cleanup")
                self.assertFalse(run.process.is_running())
                self.assertFalse(future.done())
            finally:
                release.set()
            self.assertEqual(future.result(4)["exit_code"], engine_process.CANCEL_EXIT_CODE)
            self.assertIsNone(run.observation()["protocol_problem"])

    def test_reported_budget_waits_while_callback_is_running(self):
        release = threading.Event()

        def call(_name, _arguments, is_cancelled):
            release.wait(3)
            return {"ok": not is_cancelled(), "evidence": "private-fixture-evidence"}

        run = self.session("dynamic-budget", remaining=30, dynamic_tools=TOOLS, tool_handler=call)
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(run.wait, 10)
            try:
                for _ in range(100):
                    observed = run.observation()
                    if observed["phase"] == "tool_active" and observed["counted_tokens"] == 35:
                        break
                    time.sleep(.01)
                self.assertEqual((observed["phase"], observed["counted_tokens"]), ("tool_active", 35))
                self.assertIsNone(observed["pause_reason"])
            finally:
                release.set()
            result = future.result(6)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertEqual(run.observation()["pause_reason"], "reported_budget_reached")
        self.assertTrue(run.observation()["interrupt_confirmed"])

    def test_app_server_exit_propagates_cancellation_to_active_callback(self):
        stopped = threading.Event()

        def call(_name, _arguments, is_cancelled):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if is_cancelled():
                    stopped.set()
                    break
                time.sleep(.01)
            return {"ok": False}

        run = self.session("dynamic-crash", dynamic_tools=TOOLS, tool_handler=call)
        self.assertEqual(run.wait(10)["exit_code"], 19)
        self.assertTrue(stopped.is_set())
        self.assertFalse(run.observation()["interrupt_confirmed"])

    def test_callback_error_is_reduced_to_a_generic_tool_failure(self):
        def call(_name, _arguments, _is_cancelled):
            raise RuntimeError("private-fixture-exception")

        run = self.session("dynamic-failure", dynamic_tools=TOOLS, tool_handler=call)
        result = run.wait(10)
        self.assertEqual(result["exit_code"], 0, run.observation())
        self.assertNotIn("private-fixture-exception", result["stdout"])

    def test_tool_dialog_interrupts_only_this_turn_without_repeating_tool(self):
        for mode, code in (("dynamic-dialog", "windows_dialog_required"),
                           ("dynamic-dialog-completed", "windows_dialog_required"),
                           ("dynamic-editor-modal", "unreal_editor_dialog_required")):
            with self.subTest(code=code):
                calls = []
                def blocked(name, _args, _cancelled):
                    calls.append(name)
                    return {"ok": False, "code": code}

                run = self.session(mode, dynamic_tools=TOOLS, tool_handler=blocked)
                self.assertEqual(run.wait(10)["exit_code"], engine_process.CANCEL_EXIT_CODE)
                observation = run.observation()
                self.assertEqual(observation["pause_reason"], code)
                self.assertEqual(observation["interrupt_confirmed"], mode != "dynamic-dialog-completed")
                self.assertEqual(calls, ["lia_engine_check"])

    def test_resume_cannot_change_tools_or_inherit_them_without_a_handler(self):
        profile = self.cwd / "profile"
        profile.mkdir()
        changed = [{**TOOLS[0], "description": "Different scope"}]
        for options in ({"resume_dynamic_tools": TOOLS},
                        {"dynamic_tools": TOOLS, "resume_dynamic_tools": TOOLS},
                        {"dynamic_tools": TOOLS, "tool_handler": lambda *_: {}},
                        {"dynamic_tools": changed, "resume_dynamic_tools": TOOLS, "tool_handler": lambda *_: {}}):
            with self.subTest(options=options), patch.object(engine_process, "start") as spawn:
                with self.assertRaises(StorageError):
                    codex_transport.start("codex", self.cwd, self.cwd, env_for(EnvProfile.AGENT, os.environ, {"CODEX_HOME": str(profile)}), "edit",
                                          "fixture", resume="thread-fixture", **options)
                spawn.assert_not_called()

    @unittest.skipUnless(os.environ.get("LIA_TEST_CODEX_APP_SERVER") == "1",
                         "CLI oficial sem inferência opt-in via LIA_TEST_CODEX_APP_SERVER")
    def test_official_app_server_initializes_with_empty_profile_and_never_sends_a_turn(self):
        from app.lia import agent_runtime

        exe = agent_runtime.discover_clis()["codex"]
        profile = self.cwd / "profile"
        profile.mkdir()
        project_config = self.cwd / ".codex/config.toml"
        project_config.parent.mkdir()
        project_config.write_text('[mcp_servers.unreal-mcp]\nurl="http://127.0.0.1:18413/mcp"\n', encoding="utf-8")
        for mode in ("read_only", "edit"):
            with self.subTest(mode=mode):
                env = env_for(EnvProfile.AGENT, os.environ, {"CODEX_HOME": str(profile)})
                session = codex_transport.start(exe, self.cwd, self.cwd, env, mode, "never sent",
                                                dynamic_tools=TOOLS, tool_handler=lambda *_: self.fail("no turn"))
                opened = session._opened

                def stop_before_turn(reply):
                    session._cancelled.set()
                    opened(reply)

                with patch.object(session, "_opened", side_effect=stop_before_turn):
                    output = session.wait(18)
                self.assertIn("thread.started", output["stdout"])
                self.assertIsNone(session.observation()["protocol_problem"])
                self.assertFalse(session._started_turn)

    def test_second_launch_accepts_trust_written_by_stub(self):
        (self.cwd / ".git").mkdir()
        profile = self.cwd / "profile"
        profile.mkdir()
        config = profile / "config.toml"
        launch = engine_process.start

        def launch_stub(_argv, workdir, env, *, stdin_pipe):
            return launch([sys.executable, "-I", "-S", "-B", "-c", SERVER, str(self.cwd), "persist-trust"],
                          workdir, env, stdin_pipe=stdin_pipe)

        env = env_for(EnvProfile.AGENT, os.environ, {"CODEX_HOME": str(profile)})
        self.assertFalse(config.exists())
        with patch.object(engine_process, "start", side_effect=launch_stub) as spawn:
            for _ in range(2):
                session = codex_transport.start("codex-fixture", self.cwd, self.cwd, env, "edit", "fixture")
                self.assertEqual(session.wait(10)["exit_code"], 0, session.observation())
                self.assertEqual(config.read_text(encoding="utf-8"), trust_record(self.cwd))
            (profile / "hooks.json").touch()
            with self.assertRaises(codex_transport.LocalConfigBlocked):
                codex_transport.start("codex-fixture", self.cwd, self.cwd, env, "edit", "fixture")
            self.assertEqual(spawn.call_count, 2)


if __name__ == "__main__":
    unittest.main()
