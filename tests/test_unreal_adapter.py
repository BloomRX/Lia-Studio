"""Adapter Unreal com supervisor falso; nenhuma engine é iniciada."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import editor_runs, engine_process, planning, resource_admission, run_history, unreal_adapter as ua
from app.lia.storage import Storage, StorageError


def editor_dll_bytes(payload=b"fixture Editor", *, machine=0x8664, characteristics=0x2002):
    dos = bytearray(64)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 60, len(dos))
    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, 240, characteristics)
    optional = struct.pack("<H", 0x020B) + bytes(238)
    return bytes(dos) + b"PE\0\0" + coff + optional + bytes(40) + payload


def write_engine_editor_map(engine_root, *, build_id="fixture-build"):
    path = Path(engine_root) / ua.EDITOR_MODULES_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "BuildId": build_id, "Modules": {"Core": "UnrealEditor-Core.dll"}}), encoding="utf-8")
    return path


def write_editor_artifacts(uproject, target="GameEditor", module=None, *, extra_products=()):
    module = module or uproject.stem
    folder = uproject.parent / "Binaries/Win64"
    folder.mkdir(parents=True, exist_ok=True)
    dll = folder / f"UnrealEditor-{module}.dll"
    dll.write_bytes(editor_dll_bytes())
    (folder / "UnrealEditor.modules").write_text(json.dumps({
        "BuildId": "fixture-build", "Modules": {module: dll.name}}), encoding="utf-8")
    receipt = folder / f"{target}.target"
    receipt.write_text(json.dumps({
        "TargetName": target, "Platform": "Win64", "Configuration": "Development", "TargetType": "Editor",
        "Project": Path(os.path.relpath(uproject, folder)).as_posix(), "Version": {"BuildId": "fixture-build"},
        "BuildProducts": [
            {"Path": value, "Type": "DynamicLibrary"} for value in (
                "$(EngineDir)/Binaries/Win64/UnrealEditor-Engine.dll",
                f"$(ProjectDir)/Binaries/Win64/{dll.name}", *extra_products)
        ],
    }), encoding="utf-8")
    return receipt, dll


class FakeProcess:
    def __init__(self, code=0):
        self.done, self.code = threading.Event(), code

    def snapshot(self):
        return {"stdout": "Build ok\n", "stderr": "", "truncated": False}

    def wait(self, timeout=None):
        if not self.done.wait(5):
            raise TimeoutError()
        return {"exit_code": self.code, **self.snapshot()}

    def cancel(self):
        self.code = engine_process.CANCEL_EXIT_CODE
        self.done.set()


class UnrealAdapterTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 8 * 1024**3, 8)))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = root
        engine = root / "UE_5.9"
        (engine / "Engine/Build").mkdir(parents=True)
        (engine / "Engine/Build/Build.version").write_text(json.dumps(
            {"MajorVersion": 5, "MinorVersion": 9, "PatchVersion": 0, "Changelist": 1}))
        for rel in (ua.UBT_REL, ua.CMD_REL, ua.EDITOR_REL, ua.UAT_REL):
            (engine / rel).parent.mkdir(parents=True, exist_ok=True)
            (engine / rel).write_text("fake")
        self.engine_map = write_engine_editor_map(engine)
        with patch.object(ua, "_registry_roots", return_value=[]):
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

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.game), *args], text=True).strip()

    def commit_fixture(self, message):
        self.git("add", ".")
        self.git("-c", "user.name=Lia Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def git_fixture(self):
        (self.game / ".lia-disposable").touch()
        (self.game / ".gitignore").write_text("/Saved/\n/Intermediate/\n/Binaries/\n")
        self.git("init", "-q", "-b", "fixture")
        return self.commit_fixture("Fixture inicial")

    def write_package(self, run_id):
        archive = ua.package_dir(self.uproject, run_id) / "Windows/Game"
        executable = archive / "Binaries/Win64/Game.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"MZfixture")
        paks = archive / "Content/Paks"
        paks.mkdir(parents=True)
        (paks / "Game-Windows.pak").write_bytes(b"cooked fixture")
        return executable, paks

    def write_editor_artifacts(self, *extra_products):
        return write_editor_artifacts(self.uproject, extra_products=extra_products)

    def editor_artifacts(self):
        engine = ua._editor_engine_evidence(self.installs[0]["root"])
        self.assertIsNotNone(engine)
        return ua._editor_artifacts(self.uproject, "GameEditor", "Development", engine)

    def editor_worker(self):
        return {"agent_run_id": "aa0000000000", "technical_approval": "bb0000000000",
                "approved_worktree": self.game, "worker_editor_evidence": True}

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
            self.assertEqual(ua.get_run(self.store, self.pid, started["id"])["live"]["stdout"], "Build ok\n")
            self.assertNotIn("live", ua.list_runs(self.store, self.pid)[0])
            with self.assertRaises(StorageError):
                ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            proc.done.set()
            done = ua.wait_for(self.store, self.pid, started["id"], 10)
        self.assertEqual(done["state"], "completed")
        again = Storage(self.root / "studio")  # novo objeto = reinício
        summary = ua.list_runs(again, self.pid)[0]
        self.assertEqual(summary["status"], "completed")
        self.assertNotIn("stdout", summary["result"])
        self.assertNotIn("resource_usage", summary["result"])
        self.assertEqual(ua.get_run(again, self.pid, started["id"])["result"]["stdout"], "Build ok\n")
        evidence = run_history.run_detail(again, self.pid, started["id"])["evidence"][0]
        self.assertEqual((evidence["origin"], evidence["integrity"]), ("unreal-build-project-reference", "intact"))
        with self.assertRaises(StorageError):
            ua.get_run(again, self.pid, "000000000000")

    @unittest.skipUnless(os.name == "nt", "contabilização do Job é específica do Windows")
    def test_build_preserves_job_usage_after_failure_or_cancellation(self):
        (self.game / ua.DISPOSABLE_MARKER).touch()
        cases = (("failed", "raise SystemExit(7)", 7),
                 ("cancelled", "import time; time.sleep(60)", engine_process.CANCEL_EXIT_CODE))
        for state, code, exit_code in cases:
            with self.subTest(state=state):
                proc = engine_process.start([sys.executable, "-I", "-S", "-B", "-c", code], self.game)
                self.addCleanup(proc.close)
                with patch.object(engine_process, "start", return_value=proc):
                    started = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
                    if state == "cancelled":
                        ua.cancel(self.store, self.pid, started["id"], {"confirm": True})
                    done = ua.wait_for(self.store, self.pid, started["id"], 10)
                self.assertEqual(done["state"], state)
                restarted = Storage(self.store.projects_dir)
                result = ua.get_run(restarted, self.pid, started["id"])["result"]
                self.assertEqual(result["exit_code"], exit_code)
                self.assertEqual(result["resource_usage"], proc.resource_usage())
                self.assertGreaterEqual(result["resource_usage"]["job_process_count"], 1)

    def test_linked_workspace_survives_restart_and_rejects_stale_revision(self):
        self.assertEqual(ua.workspace(self.store, self.pid), {"binding": None, "project": None})
        binding = editor_runs.save_config(self.store, self.pid, "unreal", {
            "executable": str(Path(self.installs[0]["root"]) / ua.EDITOR_REL),
            "project_path": str(self.uproject), "confirm": True})
        restarted = Storage(self.store.projects_dir)
        state = ua.workspace(restarted, self.pid, installs=self.installs)
        self.assertEqual(state["binding"]["revision"], binding["revision"])
        self.assertEqual(state["project"]["uproject"], str(self.uproject))
        payload = self.payload(revision=binding["revision"])
        payload.pop("uproject")
        with patch.object(engine_process, "start") as start:
            with self.assertRaisesRegex(StorageError, "R0"):
                ua.run(restarted, self.pid, payload, installs=self.installs)
            with self.assertRaisesRegex(StorageError, "vínculo Unreal mudou"):
                ua.run(restarted, self.pid, {**payload, "revision": "stale"}, installs=self.installs)
            start.assert_not_called()

    def test_build_records_git_change_and_automation_refuses_a_different_commit(self):
        original = self.git_fixture()
        proc = FakeProcess()
        self.addCleanup(proc.done.set)
        with patch.object(engine_process, "start", return_value=proc) as start:
            started = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            pending = ua.get_run(Storage(self.store.projects_dir), self.pid, started["id"])["result"]["source_provenance"]
            self.assertEqual(pending["start"]["git"], {"commit": original, "branch": "fixture", "dirty": False})
            self.assertEqual(pending["comparison"], "pending")
            (self.game / "Source/GameEditor.Target.cs").write_text("// mudança durante o build")
            changed = self.commit_fixture("Avanço durante o build")
            proc.done.set()
            finished = ua.wait_for(self.store, self.pid, started["id"], 10)["result"]["source_provenance"]
            self.assertEqual(finished["finish"]["git"]["commit"], changed)
            self.assertEqual(finished["comparison"], "changed")
            self.assertEqual(finished["start"]["descriptor_sha256"], finished["finish"]["descriptor_sha256"])
            self.git("checkout", "-q", "--detach", original)
            self.assertIsNone(ua._source_checkpoint(self.uproject)["git"]["branch"])
            test = self.payload(action="test", build_run_id=started["id"], test_filter="Project")
            with self.assertRaisesRegex(StorageError, "origem mudou durante o build"):
                ua.run(self.store, self.pid, test, installs=self.installs)
            self.assertEqual(start.call_count, 1)
            stable = FakeProcess()
            stable.done.set()
            start.return_value = stable
            clean_build = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            self.assertEqual(ua.wait_for(self.store, self.pid, clean_build["id"], 10)
                             ["result"]["source_provenance"]["comparison"], "matching_clean_checkpoints")
            self.git("checkout", "-q", "fixture")
            with self.assertRaisesRegex(StorageError, "commit Git mudou"):
                ua.run(self.store, self.pid, {**test, "build_run_id": clean_build["id"]}, installs=self.installs)
            self.assertEqual(start.call_count, 2)

    def test_unchanged_dirty_git_capture_is_not_a_confirmed_source(self):
        self.git_fixture()
        (self.game / "untracked.note").write_text("preserve este conteúdo")
        started = ua._source_checkpoint(self.uproject)
        self.assertTrue(started["git"]["dirty"])
        self.assertEqual(ua._source_comparison(started, ua._source_checkpoint(self.uproject)), "unconfirmed")

    def test_invalid_and_incomplete_automation_reports(self):
        directory = self.root / "report"
        directory.mkdir()
        report = directory / "index.json"
        for bad in ({"succeeded": 1, "tests": [{"state": "NotRun"}]},
                    {"succeeded": True, "tests": [{"state": "Success"}]},
                    {"failed": -1, "tests": []}):
            with self.subTest(bad=bad):
                report.write_text(json.dumps(bad), encoding="utf-8")
                self.assertIsNone(ua.read_automation_report(directory))
        report.write_text(json.dumps({"succeeded": 1, "notRun": 1,
                                     "tests": [{"state": "Success"}, {"state": "NotRun"}]}), encoding="utf-8")
        self.assertEqual(ua.read_automation_report(directory)["not_run"], 1)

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
                                 ({"succeeded": 0, "failed": 0, "tests": []}, "failed"),
                                 ({"succeeded": 1, "notRun": 1, "tests": [{"state": "Success"}, {"state": "NotRun"}]}, "failed")):
            with self.subTest(expected=expected, report=report):
                proc = FakeProcess(code=255 if report and report.get("failed") else 0)
                with patch.object(engine_process, "start", return_value=proc) as start:
                    payload = self.payload(action="test", test_filter="Project")
                    payload.pop("target")
                    started = ua.run(self.store, self.pid, payload, installs=self.installs)
                    folder = ua.report_dir(self.uproject, started["id"])
                    if report:
                        folder.mkdir(parents=True)
                        (folder / "index.json").write_text(json.dumps(report), encoding="utf-8")
                    proc.done.set()
                    done = ua.wait_for(self.store, self.pid, started["id"], 10)
                self.assertEqual(done["state"], expected)
                validation = "passed" if expected == "completed" else "failed" if report and report.get("failed") else "not_run"
                self.assertEqual(done["result"]["validation_status"], validation)
                if validation == "failed":
                    self.assertEqual(done["result"]["automation"]["failed"], 1)
                self.assertIn(f"-ReportExportPath={folder}", start.call_args.args[0])

    def test_shared_history_links_automation_evidence_to_human_review(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        process = FakeProcess()
        with patch.object(engine_process, "start", return_value=process):
            payload = self.payload(action="test", test_filter="Project")
            payload.pop("target")
            rid = ua.run(self.store, self.pid, payload, installs=self.installs)["id"]
            directory = ua.report_dir(self.uproject, rid)
            directory.mkdir(parents=True)
            report = directory / "index.json"
            report.write_text('{"succeeded":1,"tests":[{"state":"Success"}]}', encoding="utf-8")
            process.done.set()
            ua.wait_for(self.store, self.pid, rid, 10)

        restarted = Storage(self.store.projects_dir)
        detail = run_history.run_detail(restarted, self.pid, rid)
        self.assertEqual(detail["run"]["kind"], "unreal-test")
        self.assertEqual(detail["run"]["result"]["validation_status"], "passed")
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        self.assertEqual(detail["evidence"][0]["sha256"], detail["run"]["result"]["automation"]["sha256"])
        review = run_history.add_review(restarted, self.pid, rid, {
            "decision": "approved", "reviewer": "Dev", "comment": "Conferi o relatório de Automation."})
        self.assertEqual(review["evidence_ids"], [f"source-{rid}"])
        self.assertEqual(planning.get_modules(restarted, self.pid)[0]["tasks"][0]["status"], "pendente")
        self.assertEqual(run_history.list_runs(restarted, self.pid)[0]["id"], rid)
        self.assertEqual(run_history.list_runs(restarted, self.pid, include_engine=False), [])
        with self.assertRaises(StorageError):
            run_history.run_detail(restarted, self.pid, rid, include_engine=False)

        report.write_text("substituído", encoding="utf-8")
        self.assertEqual(run_history.run_detail(restarted, self.pid, rid)["evidence"][0]["integrity"], "changed")
        report.unlink()
        self.assertEqual(run_history.run_detail(restarted, self.pid, rid)["evidence"][0]["integrity"], "unavailable")

    def test_automation_records_compatible_build_and_rejects_stale_descriptor(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        built, automation = FakeProcess(), FakeProcess()
        built.done.set()
        with patch.object(engine_process, "start", side_effect=[built, automation]) as start:
            build = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
            ua.wait_for(self.store, self.pid, build["id"], 10)
            request = self.payload(action="test", test_filter="Project", build_run_id=build["id"])
            request.pop("target")
            original = self.uproject.read_bytes()
            self.uproject.write_bytes(original + b"\n")
            with self.assertRaisesRegex(StorageError, "build incompatível"):
                ua.run(self.store, self.pid, request, installs=self.installs)
            self.assertEqual(start.call_count, 1)
            self.uproject.write_bytes(original)
            self.addCleanup(automation.done.set)
            run = ua.run(self.store, self.pid, request, installs=self.installs)
            folder = ua.report_dir(self.uproject, run["id"])
            folder.mkdir(parents=True)
            (folder / "index.json").write_text(
                '{"succeeded": 1, "tests": [{"state": "Success"}]}', encoding="utf-8")
            automation.done.set()
            record = ua.wait_for(Storage(self.store.projects_dir), self.pid, run["id"], 10)
        self.assertEqual(record["result"]["build_prerequisite"]["id"], build["id"])
        self.assertEqual(record["result"]["validation_status"], "passed")

    def test_worker_automation_binds_and_rechecks_editor_binaries(self):
        self.git_fixture()
        worker = self.editor_worker()
        built, automation = FakeProcess(), FakeProcess()
        self.addCleanup(built.done.set)
        self.addCleanup(automation.done.set)
        with patch.object(engine_process, "start", side_effect=[built, automation]) as start:
            build = ua.run(self.store, self.pid, self.payload(), installs=self.installs, **worker)
            receipt, dll = self.write_editor_artifacts()
            original = dll.read_bytes()
            built.done.set()
            done = ua.wait_for(self.store, self.pid, build["id"], 10)
            self.assertEqual(done["status"], "completed")
            manifest = done["result"]["editor_artifacts"]
            self.assertEqual({item["path"] for item in manifest["files"]},
                             {f"Binaries/Win64/{name}" for name in (receipt.name, dll.name, "UnrealEditor.modules")})
            restarted = Storage(self.store.projects_dir)
            self.assertEqual(ua.editor_artifact_integrity(ua.get_run(restarted, self.pid, done["id"])), "intact")
            evidence = run_history.run_detail(restarted, self.pid, done["id"])["evidence"][0]
            self.assertEqual(evidence["origin"], "unreal-build-editor-artifacts")
            self.assertEqual(evidence["sha256"], hashlib.sha256(receipt.read_bytes()).hexdigest())
            self.assertEqual(evidence["bytes"], receipt.stat().st_size)
            self.assertEqual(evidence["manifest_sha256"], manifest["sha256"])
            self.assertEqual(evidence["engine_modules_sha256"], hashlib.sha256(self.engine_map.read_bytes()).hexdigest())
            request = self.payload(action="test", test_filter="Project", build_run_id=done["id"])
            request.pop("target")
            with self.assertRaisesRegex(StorageError, "mesmo worker"):
                ua.run(self.store, self.pid, request, installs=self.installs, **{**worker, "agent_run_id": "cc0000000000"})
            with self.assertRaisesRegex(StorageError, "mesmo worker"):
                ua.run(self.store, self.pid, request, installs=self.installs)
            other_install = self.root / "another_engine"
            shutil.copytree(Path(self.installs[0]["root"]), other_install)
            with self.assertRaisesRegex(StorageError, "mesma instalação Unreal e changelist"):
                ua.run(self.store, self.pid, request, installs=[ua.read_install(other_install)], **worker)
            engine_version = Path(self.installs[0]["root"]) / ua.VERSION_REL
            original_version = engine_version.read_bytes()
            engine_version.write_text(json.dumps({**json.loads(original_version), "Changelist": 2}), encoding="utf-8")
            with self.assertRaisesRegex(StorageError, "mesma instalação Unreal e changelist"):
                ua.run(self.store, self.pid, request, installs=[ua.read_install(engine_version.parents[2])], **worker)
            engine_version.write_bytes(original_version)
            original_engine_map = self.engine_map.read_bytes()
            self.engine_map.write_bytes(original_engine_map + b"\n")
            with self.assertRaisesRegex(StorageError, "mapa de módulos da engine mudou"):
                ua.run(self.store, self.pid, request, installs=self.installs, **worker)
            self.engine_map.write_bytes(original_engine_map)
            dll.write_bytes(editor_dll_bytes(b"changed Editor"))
            self.assertEqual(ua.editor_artifact_integrity(done), "changed")
            with self.assertRaisesRegex(StorageError, "binários Editor"):
                ua.run(self.store, self.pid, request, installs=self.installs, **worker)
            dll.unlink()
            self.assertEqual(ua.editor_artifact_integrity(done), "unavailable")
            with self.assertRaisesRegex(StorageError, "binários Editor"):
                ua.run(self.store, self.pid, request, installs=self.installs, **worker)
            self.assertEqual(start.call_count, 1)
            dll.write_bytes(original)
            test = ua.run(self.store, self.pid, request, installs=self.installs, **worker)
            folder = ua.report_dir(self.uproject, test["id"])
            folder.mkdir(parents=True)
            (folder / "index.json").write_text('{"succeeded":1,"tests":[{"state":"Success"}]}', encoding="utf-8")
            automation.done.set()
            verified = ua.wait_for(restarted, self.pid, test["id"], 10)
        self.assertEqual(verified["result"]["build_prerequisite"]["editor_artifacts_sha256"], manifest["sha256"])
        self.assertEqual(verified["result"]["validation_status"], "passed")
        self.assertEqual(run_history.run_detail(restarted, self.pid, test["id"])["evidence"][0]["integrity"], "intact")
        self.engine_map.write_bytes(original_engine_map + b"\n")
        self.assertEqual(ua.editor_artifact_integrity(done), "changed")
        self.assertEqual(run_history.run_detail(restarted, self.pid, test["id"])["evidence"][0]["integrity"], "changed")
        self.engine_map.unlink()
        self.assertEqual(ua.editor_artifact_integrity(done), "unavailable")
        self.assertEqual(run_history.run_detail(restarted, self.pid, test["id"])["evidence"][0]["integrity"], "unavailable")
        self.engine_map.write_bytes(original_engine_map)
        dll.write_bytes(editor_dll_bytes(b"changed Editor"))
        self.assertEqual(run_history.run_detail(restarted, self.pid, test["id"])["evidence"][0]["integrity"], "changed")
        dll.unlink()
        self.assertEqual(run_history.run_detail(restarted, self.pid, test["id"])["evidence"][0]["integrity"], "unavailable")
        self.assertEqual(ua.get_run(restarted, self.pid, test["id"])["result"]["validation_status"], "passed")

    def test_worker_automation_fails_when_binaries_change_during_test(self):
        self.git_fixture()
        worker = self.editor_worker()
        built, automation = FakeProcess(), FakeProcess()
        self.addCleanup(built.done.set)
        self.addCleanup(automation.done.set)
        with patch.object(engine_process, "start", side_effect=[built, automation]):
            build = ua.run(self.store, self.pid, self.payload(), installs=self.installs, **worker)
            _, dll = self.write_editor_artifacts()
            built.done.set()
            ua.wait_for(self.store, self.pid, build["id"], 10)
            request = self.payload(action="test", test_filter="Project", build_run_id=build["id"])
            request.pop("target")
            test = ua.run(self.store, self.pid, request, installs=self.installs, **worker)
            folder = ua.report_dir(self.uproject, test["id"])
            folder.mkdir(parents=True)
            (folder / "index.json").write_text('{"succeeded":1,"tests":[{"state":"Success"}]}', encoding="utf-8")
            dll.unlink()
            automation.done.set()
            result = ua.wait_for(self.store, self.pid, test["id"], 10)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["code"], "editor_artifacts_changed")
        self.assertEqual(result["result"]["validation_status"], "failed")

    def test_worker_build_requires_a_stable_installed_editor_map(self):
        self.git_fixture()
        worker = self.editor_worker()
        original = self.engine_map.read_bytes()
        self.engine_map.unlink()
        process = FakeProcess()
        self.addCleanup(process.done.set)
        with patch.object(engine_process, "start", return_value=process) as start:
            with self.assertRaisesRegex(StorageError, "mapa de módulos do Editor Win64"):
                ua.run(self.store, self.pid, self.payload(), installs=self.installs, **worker)
            start.assert_not_called()
            self.engine_map.write_bytes(original)
            run = ua.run(self.store, self.pid, self.payload(), installs=self.installs, **worker)
            self.write_editor_artifacts()
            self.engine_map.write_bytes(original + b"\n")
            process.done.set()
            done = ua.wait_for(self.store, self.pid, run["id"], 10)
        self.assertEqual(done["result"]["code"], "editor_engine_evidence_changed")
        self.assertEqual(done["status"], "failed")

    def test_worker_build_cannot_claim_evidence_from_missing_escaped_or_oversize_files(self):
        self.git_fixture()
        worker = self.editor_worker()
        for condition in ("missing", "escaped", "oversize"):
            with self.subTest(condition=condition):
                process = FakeProcess()
                self.addCleanup(process.done.set)
                with patch.object(engine_process, "start", return_value=process):
                    run = ua.run(self.store, self.pid, self.payload(), installs=self.installs, **worker)
                    if condition == "escaped":
                        (self.root / "outside.dll").write_bytes(editor_dll_bytes(b"outside"))
                        self.write_editor_artifacts("$(ProjectDir)/../outside.dll")
                    elif condition == "oversize":
                        self.write_editor_artifacts()
                    with patch.object(ua, "EDITOR_ARTIFACT_LIMIT", 1 if condition == "oversize" else ua.EDITOR_ARTIFACT_LIMIT):
                        process.done.set()
                        done = ua.wait_for(self.store, self.pid, run["id"], 10)
                self.assertEqual(done["status"], "failed")
                self.assertEqual(done["result"]["exit_code"], 0)
                self.assertEqual(done["result"]["code"], "editor_artifacts_missing")
                self.assertEqual(ua.editor_artifact_integrity(done), "unavailable")

    def test_worker_unchanged_preexisting_binaries_require_previous_verification_in_same_scope(self):
        self.git_fixture()
        receipt, dll = self.write_editor_artifacts()
        receipt.unlink()  # A compiler can create a receipt without rebuilding a DLL already on disk.
        worker = self.editor_worker()

        def build(*, new_receipt=False, changed=False, identity=None, installs=None):
            process = FakeProcess()
            self.addCleanup(process.done.set)
            with patch.object(engine_process, "start", return_value=process):
                run = ua.run(self.store, self.pid, self.payload(), installs=installs or self.installs,
                             **(identity or worker))
                if new_receipt:
                    self.write_editor_artifacts()
                if changed:
                    dll.write_bytes(editor_dll_bytes(b"fresh output"))
                process.done.set()
                return ua.wait_for(self.store, self.pid, run["id"], 10)

        stale = build(new_receipt=True)
        self.assertEqual(stale["result"]["code"], "editor_artifacts_preexisting")
        verified = build(changed=True)
        self.assertEqual(verified["status"], "completed")
        unchanged = build()
        self.assertEqual(unchanged["result"]["editor_artifacts_reused_from"], verified["id"])
        self.assertEqual(unchanged["result"]["editor_artifacts"], verified["result"]["editor_artifacts"])
        other_worker = build(identity={**worker, "agent_run_id": "cc0000000000"})
        self.assertEqual(other_worker["result"]["code"], "editor_artifacts_preexisting")
        other_approval = build(identity={**worker, "technical_approval": "cc0000000000"})
        self.assertEqual(other_approval["result"]["code"], "editor_artifacts_preexisting")
        engine_version = Path(self.installs[0]["root"]) / ua.VERSION_REL
        original_version = engine_version.read_bytes()
        engine_version.write_text(json.dumps({**json.loads(original_version), "Changelist": 2}), encoding="utf-8")
        other_engine = build(installs=[ua.read_install(engine_version.parents[2])])
        self.assertEqual(other_engine["result"]["code"], "editor_artifacts_preexisting")
        engine_version.write_bytes(original_version)
        (self.game / "Source/GameEditor.Target.cs").write_text("// new snapshot commit")
        self.commit_fixture("Nova revisão de origem")
        self.assertEqual(build()["result"]["code"], "editor_artifacts_preexisting")

    def test_editor_manifest_rejects_non_amd64_dll_and_inconsistent_receipt_or_module_map(self):
        for reason in ("pe", "truncated", "machine", "characteristics", "type", "project", "build_id", "module_map", "engine_map"):
            with self.subTest(reason=reason):
                receipt, dll = self.write_editor_artifacts()
                metadata = json.loads(receipt.read_bytes())
                if reason == "pe":
                    dll.write_bytes(b"MZ fixture sem PE")
                elif reason == "truncated":
                    dll.write_bytes(editor_dll_bytes()[:100])
                elif reason == "machine":
                    dll.write_bytes(editor_dll_bytes(machine=0xAA64))
                elif reason == "characteristics":
                    dll.write_bytes(editor_dll_bytes(characteristics=0x0002))
                elif reason == "type":
                    metadata["BuildProducts"][-1]["Type"] = "Executable"
                elif reason == "project":
                    metadata["Project"] = "../../Outro.uproject"
                elif reason == "build_id":
                    metadata["Version"]["BuildId"] = ""
                elif reason == "module_map":
                    metadata["Version"]["BuildId"] = "differs from map"
                elif reason == "engine_map":
                    write_engine_editor_map(self.installs[0]["root"], build_id="different installed build")
                receipt.write_text(json.dumps(metadata), encoding="utf-8")
                self.assertIsNone(self.editor_artifacts())

    def test_editor_baseline_counts_changed_dll_mapped_by_local_plugin(self):
        plugin = self.game / "Plugins/Category/Support"
        outputs = plugin / "Binaries/Win64"
        outputs.mkdir(parents=True)
        (plugin / "Support.uplugin").write_text('{"FileVersion": 3}', encoding="utf-8")
        dll = outputs / "UnrealEditor-Support.dll"
        dll.write_bytes(editor_dll_bytes(b"preexisting plugin"))
        (outputs / "UnrealEditor.modules").write_text(json.dumps({
            "BuildId": "fixture-build", "Modules": {"Support": dll.name}}), encoding="utf-8")
        receipt, project_dll = self.write_editor_artifacts(f"$(ProjectDir)/{dll.relative_to(self.game).as_posix()}")
        baseline = ua._editor_baseline(self.uproject)
        unchanged = self.editor_artifacts()
        self.assertFalse(ua._editor_module_changed(self.uproject, unchanged, baseline))
        dll.write_bytes(editor_dll_bytes(b"changed plugin"))
        changed = self.editor_artifacts()
        self.assertTrue(ua._editor_module_changed(self.uproject, changed, baseline))
        metadata = json.loads(receipt.read_bytes())
        del metadata["BuildProducts"][1]
        receipt.write_text(json.dumps(metadata), encoding="utf-8")
        project_dll.unlink()
        project_dll.with_name("UnrealEditor.modules").unlink()
        plugin_only = self.editor_artifacts()
        self.assertEqual(plugin_only["modules"], [dll.relative_to(self.game).as_posix()])
        dll.with_name("UnrealEditor.modules").unlink()
        self.assertIsNone(self.editor_artifacts())

    @unittest.skipUnless(os.name == "nt", "junction de fixture requer Windows")
    def test_worker_editor_artifacts_reject_redirected_directory(self):
        _, dll = self.write_editor_artifacts()
        folder = dll.parent
        outside = folder.rename(self.root / "outside")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                        "New-Item -ItemType Junction -Path $env:LIA_FIXTURE_LINK "
                        "-Target $env:LIA_FIXTURE_TARGET -ErrorAction Stop | Out-Null"],
                       env={**os.environ, "LIA_FIXTURE_LINK": str(folder), "LIA_FIXTURE_TARGET": str(outside)},
                       timeout=10, check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertTrue((folder / dll.name).is_file())
        self.assertIsNone(self.editor_artifacts())
        with self.assertRaisesRegex(StorageError, "junctions"):
            ua._editor_baseline(self.uproject)

    def test_worker_start_failure_cancels_process_and_records_failure(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        with patch.object(ua, "threading") as threading_api, \
             patch.object(engine_process, "start") as launch:
            threading_api.Thread.return_value.start.side_effect = RuntimeError("fixture")
            run = ua.run(self.store, self.pid, self.payload(), installs=self.installs)
        launch.return_value.close.assert_called_once()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["result"]["code"], "supervision_error")
        self.assertFalse(ua.has_active(self.store, self.pid))

    def test_automation_timeout_never_records_a_pass(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        with patch.object(engine_process, "start") as launch:
            launch.return_value.wait.side_effect = TimeoutError
            payload = self.payload(action="test", test_filter="Project")
            payload.pop("target")
            started = ua.run(self.store, self.pid, payload, installs=self.installs)
            result = ua.wait_for(self.store, self.pid, started["id"], 10)
        launch.return_value.wait.assert_called_once_with(timeout=ua.AUTOMATION_TIMEOUT_S)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["code"], "timeout")
        self.assertEqual(result["result"]["validation_status"], "not_run")

    def test_package_requires_game_target_and_verified_artifacts(self):
        (self.game / ua.DISPOSABLE_MARKER).write_text("")
        (self.game / "Source/Game.Target.cs").write_text("    Type = TargetType.Game;\n")
        proc = FakeProcess()
        absent = FakeProcess()
        absent.done.set()
        with patch.object(engine_process, "start", side_effect=[proc, absent]) as start:
            with self.assertRaisesRegex(StorageError, "TargetType.Game"):
                ua.run(self.store, self.pid, self.payload(action="package"), installs=self.installs)
            start.assert_not_called()
            options = self.payload(action="package", target="Game")
            rid = ua.run(self.store, self.pid, options, installs=self.installs)["id"]
            output = ua.package_dir(self.uproject, rid)
            argv = start.call_args.args[0]
            self.assertIn("BuildCookRun", argv)
            self.assertIn(f"-archivedirectory={output}", argv)
            self.assertNotIn("-deploy", argv)
            _, paks = self.write_package(rid)
            proc.done.set()
            result = ua.wait_for(self.store, self.pid, rid, 10)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["result"]["package"]["cooked_containers"], ["Game-Windows.pak"])
            missing = ua.run(self.store, self.pid, options, installs=self.installs)["id"]
            self.assertEqual(ua.wait_for(self.store, self.pid, missing, 10)["result"]["code"], "package_missing")

        detail = run_history.run_detail(Storage(self.store.projects_dir), self.pid, rid)
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        (paks / "Game-Windows.pak").write_bytes(b"changed container")
        detail = run_history.run_detail(self.store, self.pid, rid)
        self.assertEqual(detail["evidence"][0]["integrity"], "changed")
        (paks / "Game-Windows.utoc").write_bytes(b"missing matching ucas")
        detail = run_history.run_detail(self.store, self.pid, rid)
        self.assertEqual(detail["evidence"][0]["integrity"], "unavailable")

    def test_playtest_inherits_task_and_rejects_modified_package_or_r0(self):
        marker = self.game / ua.DISPOSABLE_MARKER
        marker.touch()
        (self.game / "Source/Game.Target.cs").write_text("    Type = TargetType.Game;\n")
        config = editor_runs.save_config(self.store, self.pid, "unreal", {
            "project_path": str(self.uproject), "confirm": True,
            "executable": str(Path(self.installs[0]["root"]) / ua.EDITOR_REL),
        })
        package, playtest = FakeProcess(), FakeProcess()
        self.addCleanup(package.done.set)
        self.addCleanup(playtest.done.set)
        with patch.object(engine_process, "start", side_effect=[package, playtest]) as start:
            origin = ua.run(self.store, self.pid, self.payload(action="package", target="Game"),
                            installs=self.installs)["id"]
            executable, _ = self.write_package(origin)
            package.done.set()
            packed = ua.wait_for(self.store, self.pid, origin, 10)
            manifest = packed["result"]["package"]["manifest"]
            payload = {"action": "playtest", "revision": config["revision"], "package_run_id": origin, "confirm": True}
            with self.assertRaisesRegex(StorageError, "pacote Win64 registrado"):
                ua.run(self.store, self.pid, {**payload, "uproject": str(self.uproject)}, installs=self.installs)
            extra = executable.with_name("added.dll")
            extra.write_bytes(b"unexpected loose file")
            with self.assertRaisesRegex(StorageError, "distribuição do pacote"):
                ua.run(self.store, self.pid, payload, installs=self.installs)
            self.assertEqual(run_history.run_detail(self.store, self.pid, origin)["evidence"][0]["integrity"], "changed")
            extra.unlink()
            runtime_marker = executable.with_name("NotAllowedUnattendedBugReports")
            runtime_marker.write_bytes(b"unexpected data")
            with self.assertRaisesRegex(StorageError, "distribuição do pacote"):
                ua.run(self.store, self.pid, payload, installs=self.installs)
            runtime_marker.write_bytes(b"")
            self.assertEqual(run_history.run_detail(self.store, self.pid, origin)["evidence"][0]["integrity"], "intact")
            marker.unlink()
            with self.assertRaisesRegex(StorageError, "R0"):
                ua.run(self.store, self.pid, payload, installs=self.installs)
            marker.touch()
            self.assertEqual(start.call_count, 1)
            self.assertEqual(len(ua.list_runs(self.store, self.pid)), 1)

            started = ua.run(self.store, self.pid, payload, installs=self.installs)
            rid = started["id"]
            log = ua.playtest_dir(self.uproject, rid) / "game.log"
            self.assertEqual(start.call_args.args[0][0], str(executable))
            self.assertIn(f"-abslog={log}", start.call_args.args[0])
            self.assertEqual(start.call_args.args[1], executable.parent)
            self.assertEqual((started["module_id"], started["task_id"]), (self.mid, self.tid))
            self.assertEqual(ua.get_run(self.store, self.pid, rid)["result"]["package_prerequisite"]["id"], origin)
            log.write_text("gameplay log\n", encoding="utf-8")
            marker.unlink()  # Cancellation remains available without a valid launch marker.
            ua.cancel(self.store, self.pid, rid, {"confirm": True})
            ua.wait_for(self.store, self.pid, rid, 10)

        restarted = Storage(self.store.projects_dir)
        detail = run_history.run_detail(restarted, self.pid, rid)
        self.assertEqual(detail["run"]["status"], "cancelled")
        self.assertEqual(detail["run"]["result"]["validation_status"], "not_run")
        self.assertEqual(detail["run"]["result"]["package_prerequisite"]["manifest_sha256"], manifest["sha256"])
        self.assertEqual(detail["evidence"][0]["kind"], "log")
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        log.write_text("updated\n", encoding="utf-8")
        self.assertEqual(run_history.run_detail(restarted, self.pid, rid)["evidence"][0]["integrity"], "changed")

    def test_argument_injection_is_rejected(self):
        engine = self.installs[0]
        with self.assertRaises(StorageError):
            ua.build_argv(engine, self.uproject, "build", target="X -Foo")
        with self.assertRaises(StorageError):
            ua.build_argv(engine, self.uproject, "test", test_filter="A; Quit")
        self.assertIn("-nullrhi", ua.build_argv(engine, self.uproject, "test", test_filter="Project"))


if __name__ == "__main__":
    unittest.main()
