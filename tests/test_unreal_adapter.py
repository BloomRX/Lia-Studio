"""Adapter Unreal com supervisor falso; nenhuma engine é iniciada."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import engine_process, planning, unreal_adapter as ua
from app.lia.storage import Storage, StorageError


class FakeProcess:
    def __init__(self, code=0):
        self.done, self.code = threading.Event(), code

    def snapshot(self):
        return {"stdout": "Build ok\n", "stderr": "", "truncated": False}

    def wait(self):
        if not self.done.wait(5):
            raise TimeoutError()
        return {"exit_code": self.code, **self.snapshot()}

    def cancel(self):
        self.code = engine_process.CANCEL_EXIT_CODE
        self.done.set()


class UnrealAdapterTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = root
        engine = root / "UE_5.9"
        (engine / "Engine/Build").mkdir(parents=True)
        (engine / "Engine/Build/Build.version").write_text(json.dumps(
            {"MajorVersion": 5, "MinorVersion": 9, "PatchVersion": 0, "Changelist": 1}))
        for rel in (ua.UBT_REL, ua.CMD_REL, ua.EDITOR_REL):
            (engine / rel).parent.mkdir(parents=True, exist_ok=True)
            (engine / rel).write_text("fake")
        self.installs = ua.discover_installs([str(engine)])
        self.store = Storage(root / "studio")
        self.pid = self.store.create_project("Jogo")["id"]
        self.mid = planning.create_module(self.store, self.pid, {"name": "M"})["id"]
        self.tid = planning.create_task(self.store, self.pid, self.mid, {"name": "T"})["id"]
        self.game = root / "game"
        (self.game / "Source").mkdir(parents=True)
        (self.game / "Source/GameEditor.Target.cs").write_text("//")
        self.uproject = self.game / "Game.uproject"
        self.uproject.write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.9",
                                             "Modules": [{"Name": "Game"}],
                                             "Plugins": [{"Name": "X", "Enabled": True}]}))

    def payload(self, **extra):
        return {"action": "build", "uproject": str(self.uproject), "module_id": self.mid,
                "task_id": self.tid, "target": "GameEditor", "confirm": True, **extra}

    def test_discovery_reads_real_version_file_and_rejects_incomplete(self):
        self.assertTrue(self.installs[0]["verified"])
        self.assertEqual(self.installs[0]["version"], "5.9.0")
        self.assertFalse(ua.read_install(self.root / "nada")["verified"])

    def test_inspect_is_read_only_and_links_engine(self):
        info = ua.inspect_project(str(self.uproject), self.installs)
        self.assertTrue(info["engine_found"] and info["has_cpp"])
        self.assertEqual(info["targets"], ["GameEditor"])
        self.assertEqual(info["plugins_enabled"], ["X"])
        self.assertFalse(info["disposable"] or info["engine_verified"] or info["gameplay_verified"])

    def test_real_project_without_marker_is_refused_before_any_process(self):
        with patch.object(engine_process, "start") as start, self.assertRaises(StorageError):
            ua.run(self.store, self.pid, self.payload(), installs=self.installs)
        start.assert_not_called()

    def test_build_flow_completes_and_survives_restart(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        proc = FakeProcess()
        with patch.object(engine_process, "start", return_value=proc) as start:
            started = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            argv = start.call_args.args[0]
            self.assertTrue(argv[0].endswith("UnrealBuildTool.exe"))
            self.assertIn("GameEditor", argv)
            self.assertTrue(ua.has_active(self.store, self.pid))
            with self.assertRaises(StorageError):
                ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            proc.done.set()
            done = ua.wait_for(self.store, self.pid, started["id"], 10)
        self.assertEqual(done["state"], "completed")
        again = Storage(self.root / "studio")  # novo objeto = reinício
        self.assertEqual(ua.list_runs(again, self.pid)[0]["status"], "completed")

    def test_cancel_and_interrupted_after_restart(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        with patch.object(engine_process, "start", return_value=FakeProcess()):
            started = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            ua.cancel(self.store, self.pid, started["id"], {"confirm": True})
            self.assertEqual(ua.wait_for(self.store, self.pid, started["id"], 10)["state"], "cancelled")

    def test_test_run_needs_a_real_report_to_count_as_passed(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        for report, expected in ((None, "failed"),
                                 ({"succeeded": 1, "failed": 0, "notRun": 0, "tests": [{"state": "Success"}]}, "completed"),
                                 ({"succeeded": 0, "failed": 1, "tests": [{"state": "Fail", "fullTestPath": "A.B"}]}, "failed"),
                                 ({"succeeded": 0, "failed": 0, "tests": []}, "failed")):
            with self.subTest(expected=expected, report=report):
                proc = FakeProcess()
                proc.done.set()
                with patch.object(engine_process, "start", return_value=proc) as start:
                    payload = self.payload(action="test", test_filter="Project")
                    payload.pop("target")
                    started = ua.run(self.store, self.pid, payload, installs=self.installs)
                    folder = ua.report_dir(self.uproject, started["id"])
                    if report:
                        folder.mkdir(parents=True)
                        (folder / "index.json").write_text(json.dumps(report), encoding="utf-8")
                    done = ua.wait_for(self.store, self.pid, started["id"], 10)
                self.assertEqual(done["state"], expected)
                self.assertIn(f"-ReportExportPath={folder}", start.call_args.args[0])

    def test_argument_injection_is_rejected(self):
        engine = self.installs[0]
        with self.assertRaises(StorageError):
            ua.build_argv(engine, self.uproject, "build", target="X -Foo")
        with self.assertRaises(StorageError):
            ua.build_argv(engine, self.uproject, "test", test_filter="A; Quit")
        self.assertIn("-nullrhi", ua.build_argv(engine, self.uproject, "test", test_filter="Project"))


if __name__ == "__main__":
    unittest.main()
