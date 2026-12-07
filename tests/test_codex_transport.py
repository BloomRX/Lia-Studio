"""Exercise App Server JSONL through the Windows supervisor without inference."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import codex_transport, engine_process
from app.lia.storage import StorageError

SERVER = """
import json, sys, time
from pathlib import Path

root, mode = sys.argv[1:]
thread_id, turn_id = "thread-fixture", "turn-fixture"
def emit(obj):
    print(json.dumps(obj), flush=True)
def notify(method, params):
    emit({"method":method, "params":{"threadId":thread_id, **params}})
def usage():
    parts={"inputTokens":40,"cachedInputTokens":10,"outputTokens":5,"reasoningOutputTokens":2,"totalTokens":45}
    notify("thread/tokenUsage/updated", {"turnId":turn_id,"tokenUsage":{"last":parts,"total":parts,"modelContextWindow":128}})
for line in sys.stdin:
    request = json.loads(line)
    method, ident = request["method"], request.get("id")
    if ident is None:
        continue
    if method == "initialize":
        data = {}
    elif method == "config/read":
        data = {"config":{"features":{"hooks":False,"plugins":False,"apps":False},
                          "approval_policy":"never","model_provider":"openai","forced_login_method":"chatgpt",
                          "service_tier":"default","web_search":"disabled","mcp_servers":{}}}
        if mode == "unsafe":
            data["config"]["mcp_servers"] = {"unapproved":{"enabled":True}}
    elif method in ("thread/start", "thread/resume"):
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
        Path(root, "turn-started.txt").touch()
        emit({"id":ident,"result":{"turn":{"id":turn_id}}})
        notify("turn/started", {"turn":{"id":turn_id}})
        if mode in ("complete", "resume-baseline"):
            usage()
            notify("item/completed", {"turnId":turn_id,"item":{"type":"contextCompaction","id":"compaction"}})
            notify("item/completed", {"turnId":turn_id,"item":{"type":"agentMessage","text":"fixture answer"}})
            notify("turn/completed", {"turn":{"id":turn_id,"status":"completed","durationMs":50}})
        elif mode == "approval":
            emit({"id":"approval","method":"item/commandExecution/requestApproval","params":{}})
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


@unittest.skipUnless(os.name == "nt", "Windows Job Object")
class CodexTransportTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()

    def session(self, mode, **options):
        proc = engine_process.start([sys.executable, "-I", "-S", "-B", "-c", SERVER, str(self.cwd), mode],
                                    self.cwd, stdin_pipe=True)
        return codex_transport.Session(proc, self.cwd, "edit", "fixture prompt", **options)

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

    @unittest.skipUnless(os.environ.get("LIA_TEST_CODEX_APP_SERVER") == "1",
                         "CLI oficial sem inferência opt-in via LIA_TEST_CODEX_APP_SERVER")
    def test_official_app_server_initializes_with_empty_profile_and_never_sends_a_turn(self):
        from app.lia import agent_runtime

        exe = agent_runtime.discover_clis()["codex"]
        profile = self.cwd / "profile"
        profile.mkdir()
        for mode in ("read_only", "edit"):
            with self.subTest(mode=mode):
                env = {**engine_process.build_env(), "CODEX_HOME": str(profile)}
                session = codex_transport.start(exe, self.cwd, self.cwd, env, mode, "never sent")
                opened = session._opened

                def stop_before_turn(reply):
                    session._cancelled.set()
                    opened(reply)

                with patch.object(session, "_opened", side_effect=stop_before_turn):
                    output = session.wait(18)
                self.assertIn("thread.started", output["stdout"])
                self.assertIsNone(session.observation()["protocol_problem"])
                self.assertFalse(session._started_turn)

    def test_local_config_is_detected_before_launch(self):
        workspace, profile = self.cwd / "workspace", self.cwd / "profile"
        workspace.mkdir()
        profile.mkdir()
        codex_transport.check_local_config(workspace, workspace, profile)
        (profile / "config.toml").touch()
        with self.assertRaisesRegex(StorageError, "camadas Codex"):
            codex_transport.check_local_config(workspace, workspace, profile)


if __name__ == "__main__":
    unittest.main()
