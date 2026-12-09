"""A controlled provider turn compiles, reads a diagnostic, fixes it and runs Automation."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import (agent_accounts, agent_runtime, codex_transport, engine_process, headless, local_server,
                     project_source, resource_admission, unreal_adapter, worker_engine)
from app.lia.storage import Storage, StorageError
from test_agent_runtime import FakeProcess
from test_unreal_adapter import editor_dll_bytes, write_editor_artifacts, write_engine_editor_map


PROVIDER = r'''
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
thread, turn = 'fixture-thread', 'fixture-turn'
def send(message):
    print(json.dumps(message), flush=True)
def call(index, tool, arguments):
    send({'id': index, 'method': 'item/tool/call', 'params': {'threadId': thread, 'turnId': turn,
          'callId': 'call-' + str(index), 'tool': tool, 'arguments': arguments}})
for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get('method'), message.get('id')
    if method is None:
        reply = json.loads(message['result']['contentItems'][0]['text'])
        if ident == 101:
            assert reply['ok'] is False and 'C4458' in ' '.join(reply['diagnostics']), reply
            (root / 'Source/Combat.cpp').write_text('const int LocalController = 0;\n')
            call(102, 'lia_unreal_build', {'target': 'FixtureEditor'})
        elif ident == 102:
            assert reply['ok'] is True and reply['action'] == 'build' and reply['reused'] is False, reply
            build_run = reply['run_id']
            call(105, 'lia_unreal_build', {'target': 'FixtureEditor'})
        elif ident == 105:
            assert reply['ok'] is True and reply['reused'] is True and reply['run_id'] == build_run, reply
            call(103, 'lia_unreal_test', {'test_filter': 'Fixture.Traversal'})
        elif ident == 103 and sys.argv[2] == 'damaged-report':
            assert reply['ok'] is True and reply['validation'] == 'passed', reply
            call(104, 'lia_unreal_test', {'test_filter': 'Fixture.Traversal'})
        else:
            assert reply['ok'] is True and reply['validation'] == 'passed', reply
            if ident == 104:
                assert reply['reused'] is False, reply
            if sys.argv[2] == 'changed':
                (root / 'Source/Combat.cpp').write_text('const int LocalController = 1;\n')
            send({'method': 'turn/completed', 'params': {'threadId': thread, 'turn': {'id': turn, 'status': 'completed', 'durationMs': 50}}})
        continue
    if ident is None:
        continue
    args = message['params']
    if method == 'initialize':
        assert args['capabilities'] == {'experimentalApi': True}
        result = {}
    elif method == 'config/read':
        result = {'config': {'features': {'hooks': False, 'plugins': False, 'apps': False}, 'approval_policy': 'never',
                  'model_provider': 'openai', 'forced_login_method': 'chatgpt', 'service_tier': 'default',
                  'web_search': 'disabled', 'mcp_servers': {}}}
    elif method == 'thread/start':
        assert {item['name'] for item in args['dynamicTools']} == {'lia_unreal_status', 'lia_unreal_build', 'lia_unreal_test'}
        result = {'thread': {'id': thread}, 'modelProvider': 'openai', 'approvalPolicy': 'never',
                  'sandbox': {'type': 'workspaceWrite', 'networkAccess': False}, 'cwd': str(root), 'serviceTier': 'default'}
    elif method == 'turn/start':
        assert args['sandboxPolicy']['networkAccess'] is False
        (root / 'Source/Combat.cpp').write_text('const int Controller = 0;\n')
        send({'id': ident, 'result': {'turn': {'id': turn}}})
        send({'method': 'turn/started', 'params': {'threadId': thread, 'turn': {'id': turn}}})
        call(101, 'lia_unreal_build', {'target': 'FixtureEditor'})
        continue
    else:
        raise AssertionError(method)
    send({'id': ident, 'result': result})
'''


@unittest.skipUnless(os.name == "nt", "A fixture usa o supervisor Job Object")
class WorkerEngineTest(unittest.TestCase):
    def test_engine_round_trip_finishes_in_one_provider_turn(self):
        self.exercise_worker(changed=False)

    def test_validation_of_previous_tree_does_not_accept_changed_delivery(self):
        self.exercise_worker(changed=True)

    def test_changed_report_is_reverified_by_new_automation(self):
        self.exercise_worker(changed=False, damage_report=True)

    def test_a_later_automation_failure_invalidates_acceptance_but_preserves_the_pass(self):
        self.exercise_worker(changed=False, later_failure=True)

    def test_current_supervisor_leaves_read_only_status_and_refuses_direct_execution(self):
        worker = self.fixture_worker()
        self.assertFalse(worker_engine.supervisor_supports_worker_code())
        self.assertEqual([tool["name"] for tool in worker_engine.definitions(["build", "test"])], ["lia_unreal_status"])
        install = {"label": "5.9", "root": "fixture", "verified": True, "version": "5.9.0"}
        with (patch.object(agent_runtime, "_process_for", return_value=object()),
              patch.object(agent_runtime, "_load_config", return_value={}),
              patch.object(unreal_adapter, "discover_installs", return_value=[install]),
              patch.object(unreal_adapter, "inspect_project", side_effect=AssertionError("static status only")),
              patch.object(unreal_adapter, "run") as engine):
            status = worker("lia_unreal_status", {}, lambda: False)
            self.assertEqual(status, {"ok": True, "engine_version": "5.9.0", "targets": ["FixtureEditor"],
                                      "actions": [], "worker_code_supported": False})
            for action, args in (("build", {"target": "FixtureEditor"}), ("test", {"test_filter": "Fixture.Traversal"})):
                denied = worker("lia_unreal_" + action, args, lambda: False)
                self.assertEqual(denied["code"], "engine_operation_blocked")
                self.assertIn("isolamento verificado", denied["message"])
            engine.assert_not_called()
        self.assertFalse(worker.snapshot_root.exists())

    def test_worker_checks_cancellation_again_after_snapshot_preparation(self):
        worker = self.fixture_worker()
        stop = False

        def inspect(_):
            nonlocal stop
            stop = True
            return {"engine": {"version": "5.9.0"}}

        with (patch.object(worker_engine, "supervisor_supports_worker_code", return_value=True),
              patch.object(agent_runtime, "_process_for", return_value=object()),
              patch.object(agent_runtime, "_load_config", return_value={}),
              patch.object(worker_engine, "_clean_snapshot"), patch.object(resource_admission, "check"),
              patch("app.lia.unreal_preflight.check"),
              patch.object(worker, "_snapshot_commit", return_value=(worker.cwd, "a" * 40)),
              patch.object(unreal_adapter, "inspect_project", side_effect=inspect),
              patch.object(unreal_adapter, "run") as engine):
            denied = worker("lia_unreal_build", {"target": "FixtureEditor"}, lambda: stop)
        self.assertEqual(denied["code"], "engine_operation_blocked")
        self.assertIn("turno do worker encerrou", denied["message"])
        engine.assert_not_called()

    def test_snapshot_preparation_leaves_storage_available_and_rechecks_authority(self):
        worker = self.fixture_worker()
        preparing, release, revoked = Event(), Event(), Event()

        def snapshot():
            preparing.set()
            if not release.wait(5):
                raise TimeoutError("fixture de snapshot")
            return worker.cwd, "a" * 40

        def authorize(_):
            if revoked.is_set():
                raise StorageError("autoridade revogada")

        worker.authorize = authorize
        with (patch.object(worker_engine, "supervisor_supports_worker_code", return_value=True),
              patch.object(agent_runtime, "_process_for", return_value=object()),
              patch.object(agent_runtime, "_load_config", return_value={}),
              patch.object(resource_admission, "check"), patch("app.lia.unreal_preflight.check"),
              patch.object(worker, "_snapshot_commit", side_effect=snapshot),
              patch.object(unreal_adapter, "inspect_project", return_value={"engine": {"version": "5.9.0"}}),
              patch.object(unreal_adapter, "run") as engine, ThreadPoolExecutor(max_workers=1) as executor):
            result = executor.submit(worker, "lia_unreal_build", {"target": "FixtureEditor"}, lambda: False)
            try:
                self.assertTrue(preparing.wait(3))
                self.assertTrue(worker.storage.stage_lock.acquire(timeout=1))
                try:
                    self.assertEqual(worker.storage.get_entry(worker.pid)["id"], worker.pid)
                    revoked.set()
                finally:
                    worker.storage.stage_lock.release()
            finally:
                release.set()
            self.assertIn("autoridade revogada", result.result(timeout=3)["message"])
            engine.assert_not_called()

    def test_snapshot_root_refuses_a_windows_junction(self):
        worker = self.fixture_worker()
        outside = worker.cwd.parent / "outside"
        outside.mkdir()
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                        "New-Item -ItemType Junction -Path $env:LIA_FIXTURE_LINK "
                        "-Target $env:LIA_FIXTURE_TARGET -ErrorAction Stop | Out-Null"],
                       env={**os.environ, "LIA_FIXTURE_LINK": str(worker.snapshot_root.parent), "LIA_FIXTURE_TARGET": str(outside)},
                       timeout=10, check=True, capture_output=True)
        with (patch.object(agent_runtime, "_matching_worktree", return_value=True),
              patch.object(worker_engine, "_tree", return_value="a" * 40),
              patch.object(agent_runtime, "_git_out") as git):
            with self.assertRaisesRegex(StorageError, "junctions"):
                worker._snapshot_commit()
        self.assertEqual(list(outside.iterdir()), [])
        git.assert_not_called()

    def fixture_worker(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = Storage(root / "store")
        pid = store.create_project("worker fixture")["id"]
        cwd = root / "game"
        (cwd / "Source").mkdir(parents=True)
        (cwd / "Source/FixtureEditor.Target.cs").write_text("// fixture", encoding="utf-8")
        (cwd / "Fixture.uproject").write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        record = {"id": "run-fixture", "cwd": str(cwd), "branch": "worker", "finished_at": None,
                  "execution_policy": {"base_commit": "b" * 40, "write_paths": ["Source/Combat.cpp"]}}
        grant = {"id": "fixture-grant", "scope": {"engine_actions": ["build", "test"]}}
        return worker_engine.WorkerEngine(store, pid, record, grant, lambda _: None)

    def exercise_worker(self, *, changed, damage_report=False, later_failure=False):
        self.enterContext(patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(
            16 * 1024**3, 8 * 1024**3, 5,
        )))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        game = root / "game"
        (game / "Source").mkdir(parents=True)
        (game / "Source" / "FixtureEditor.Target.cs").write_text("// Editor fixture\n", encoding="utf-8")
        (game / "Fixture.uproject").write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        (game / ".gitignore").write_text("/Saved/\n/Binaries/\n", encoding="utf-8")
        git = ["git", "-C", str(game)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "--all"], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "base"], check=True)
        original_head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        store = Storage(root / "store")
        local_server.enroll_owner(store.projects_dir)
        pid = project_source.link(store, {"path": str(game)})["project_id"]
        exe = root / "codex.exe"
        exe.touch()
        config = agent_runtime.save_config(store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(exe), "max_budget_usd": .05, "timeout_s": 55, "billing": "subscription", "model": ""}},
            "edit_roots": [str(game)], "read_roots": [], "confirm": True})
        aid = agent_accounts.create(store, {"agent": "codex", "name": "Fixture"})["id"]
        status = {"state": "connected", "_identity": "a" * 64, "limits": [{"used_percent": 2}]}
        agent_accounts._remember_identity(store, aid, dict(status))
        agent_accounts.update(store, aid, {"name": "Fixture", "enabled": True, "default": False, "subscription_only": True})
        authority, _ = headless.grant_development(store, pid, {"action": "development_scope", "revision": config["revision"],
            "scope": {"agents": ["codex"], "account_ids": [aid], "write_roots": ["Source"], "engine_actions": ["build", "test"]}})
        engine_root = root / "UE"
        build_version = engine_root / unreal_adapter.VERSION_REL
        build_version.parent.mkdir(parents=True)
        build_version.write_text(json.dumps({"MajorVersion": 5, "MinorVersion": 9, "PatchVersion": 0, "Changelist": 1}),
                                 encoding="utf-8")
        write_engine_editor_map(engine_root)
        engine = {"root": str(engine_root), "label": "5.9", "version": "5.9.0", "verified": True, "changelist": 1}
        launched, provider_processes = [], []
        system_start = engine_process.start
        verify_evidence = unreal_adapter.run_evidence
        initial_report = []

        def provider(executable, workspace, cwd, env, mode, prompt, **options):
            flags = "damaged-report" if damage_report else "changed" if changed else "unchanged"
            process = system_start([sys.executable, "-I", "-S", "-B", "-c", PROVIDER, str(cwd), flags], cwd, stdin_pipe=True)
            provider_processes.append(process)
            return codex_transport.Session(process, cwd, mode, prompt, **options)

        def engine_start(argv, cwd, env=None):
            launched.append(cwd)
            source = (cwd / "Source" / "Combat.cpp").read_text(encoding="utf-8")
            ignored = cwd / "Saved/fixture-state.txt"
            if "const int Controller" in source:
                ignored.parent.mkdir(exist_ok=True)
                ignored.write_text("compilação anterior", encoding="utf-8")
                return FakeProcess(stdout="error C4458: declaration of Controller hides class member", code=6)
            self.assertFalse(ignored.exists())
            report = next((value.split("=", 1)[1] for value in argv if value.startswith("-ReportExportPath=")), None)
            if report:
                path = Path(report)
                path.mkdir(parents=True)
                (path / "index.json").write_text(json.dumps({"succeeded": 1, "tests": [{"state": "Success"}]}), encoding="utf-8")
            else:
                write_editor_artifacts(cwd / "Fixture.uproject", target="FixtureEditor")
            return FakeProcess(stdout="fixture engine complete")

        def evidence_check(run, project_path):
            if damage_report and run["action"] == "test":
                if not initial_report:
                    initial_report.append(run["id"])
                elif initial_report == [run["id"]]:
                    report = unreal_adapter.report_dir(Path(run["uproject"]), run["id"]) / "index.json"
                    report.write_bytes(b"changed after the first verification")
                    initial_report.append(None)
            return verify_evidence(run, project_path)

        with (patch.object(worker_engine, "supervisor_supports_worker_code", return_value=True),
              patch.object(agent_accounts, "probe", return_value=status),
              patch.object(codex_transport, "start", side_effect=provider),
              patch.object(unreal_adapter, "run_evidence", side_effect=evidence_check),
              patch.object(unreal_adapter, "discover_installs", return_value=[engine]),
              patch("app.lia.unreal_preflight.check"), patch.object(engine_process, "start", side_effect=engine_start)):
            started = headless.delegate(store, pid, {"request_id": "live-engine-fixture", "title": "Corrigir C4458",
                "instruction": "Implemente e valide", "agent": "codex", "mode": "edit", "transport": "app_server",
                "authority_id": authority["id"], "account_id": aid, "write_paths": ["Source/Combat.cpp"]})
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    run = agent_runtime.get_run(store, pid, started["run_id"])
                    if run["finished_at"]:
                        break
                    time.sleep(.1)
            finally:
                for proc in provider_processes:
                    if proc.is_running():
                        proc.cancel()
        engine_runs = unreal_adapter.list_runs(store, pid)
        self.assertEqual(run["status"], "completed", [run.get("result"), engine_runs])
        self.assertEqual([item["status"] for item in engine_runs], ["failed"] + ["completed"] * (3 if damage_report else 2))
        self.assertEqual(engine_runs[-1]["result"]["validation_status"], "passed")
        validation = run["result"]["worker_engine_validation"]
        if changed:
            self.assertEqual(validation["status"], "pending")
            self.assertEqual(validation["missing"], ["build", "test"])
            with self.assertRaisesRegex(headless.Blocked, "diff final"):
                headless.review_edit(store, pid, run["id"], {"decision": "accept", "confirm": True})
        else:
            self.assertEqual(validation["status"], "verified")
            self.assertEqual(validation["evidence"], {"build": engine_runs[1]["id"], "test": engine_runs[-1]["id"]})
            if later_failure:
                descriptor = Path(engine_runs[-1]["uproject"])
                with patch.object(engine_process, "start", return_value=FakeProcess(code=6)):
                    retry = unreal_adapter.run(store, pid, {"action": "test", "test_filter": "Fixture.Traversal",
                        "confirm": True, "uproject": str(descriptor), "module_id": run["module_id"],
                        "task_id": run["task_id"], "build_run_id": engine_runs[1]["id"]}, installs=[engine],
                        agent_run_id=run["id"], approved_worktree=descriptor.parent, technical_approval=authority["id"],
                        worker_editor_evidence=True)
                    self.assertEqual(unreal_adapter.wait_for(store, pid, retry["id"], 10)["status"], "failed")
                self.assertEqual(unreal_adapter.run_evidence(engine_runs[-1], store.project_path(pid))["integrity"], "intact")
                with self.assertRaisesRegex(headless.Blocked, "diff final"):
                    headless.review_edit(store, pid, run["id"], {"decision": "accept", "confirm": True})
            report_file = unreal_adapter.report_dir(Path(engine_runs[-1]["uproject"]), engine_runs[-1]["id"]) / "index.json"
            report_file.write_bytes(b"changed after the test completed")
            after = worker_engine.final_evidence(store, pid, run, Path(run["cwd"]))
            self.assertEqual((after["status"], after["missing"]), ("pending", ["test"]))
            self.assertEqual(after["evidence"], {"build": engine_runs[1]["id"]})
            binary = Path(engine_runs[1]["uproject"]).parent / "Binaries/Win64/UnrealEditor-Fixture.dll"
            binary.write_bytes(editor_dll_bytes(b"changed Editor"))
            after = worker_engine.final_evidence(store, pid, run, Path(run["cwd"]))
            self.assertEqual((after["status"], after["missing"], after["evidence"]), ("pending", ["build", "test"], {}))
        self.assertEqual(len(launched), 4 if damage_report else 3)
        self.assertEqual(len(set(launched)), 2)
        self.assertEqual(launched[1], launched[2])
        self.assertTrue((launched[0] / "Saved/fixture-state.txt").is_file())
        self.assertNotEqual(launched[0], Path(run["cwd"]))
        self.assertIn("+const int LocalController", agent_runtime.read_diff(store, pid, run["id"])["diff"])
        self.assertEqual(subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(), original_head)
        self.assertFalse((game / "Source" / "Combat.cpp").exists())


if __name__ == "__main__":
    unittest.main()
