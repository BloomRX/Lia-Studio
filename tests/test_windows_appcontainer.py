"""Exercise real Windows tokens and the existing Job with disposable resources."""
import csv
from contextlib import ExitStack
import http.server
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import engine_process, godot, windows_appcontainer
from app.lia.storage import StorageError


class WorkspaceAclTests(unittest.TestCase):
    """Exercise the supervised command contract without creating a Windows profile."""

    def setUp(self):
        self.root = Path.cwd() / "fixture"
        self.work = self.root / "work"
        self.engine = self.root / "ue"
        self.profile = windows_appcontainer.Profile()
        self.profile._sid_text = "S-1-15-2-123"
        self.enterContext(patch.object(godot, "_local_path", side_effect=lambda path: path))
        self.enterContext(patch.object(godot, "_executable", return_value=self.root / "icacls.exe"))
        self.enterContext(patch.object(windows_appcontainer, "_api")).return_value.system_directory.return_value = 1
        self.enterContext(patch.object(Path, "is_dir", return_value=True))
        self.enterContext(patch.object(Path, "mkdir"))
        pins = self.enterContext(patch.object(windows_appcontainer, "_WorkspaceHandles"))
        self.handles = pins.return_value.__enter__.return_value
        self.handles.directory.return_value = (123, (1, 2))
        self.walk = self.enterContext(patch.object(windows_appcontainer, "_check_workspace_tree"))
        self.walk.side_effect = [200, 40_000, 204, 40_000, 204, 40_000, 500]
        self.low = self.enterContext(patch.object(windows_appcontainer, "_low_integrity", return_value=True))
        self.verify = self.enterContext(patch.object(windows_appcontainer, "_verify_revocation"))
        self.command = self.enterContext(patch.object(engine_process, "run_command"))
        self.ok = subprocess.CompletedProcess([], 0)
        self.command.return_value = self.ok

    def prepare(self, **options):
        windows_appcontainer.prepare_workspace(self.profile, self.root, self.work, self.work, self.engine, **options)

    def release(self):
        windows_appcontainer.release_workspace(self.profile, self.root, self.work, self.engine)

    def test_bounded_deadlines_follow_tree_counts_including_new_outputs(self):
        self.low.side_effect = [False, True]
        self.prepare()
        self.release()
        commands = [(Path(call.args[0][1]), call.args[0][2], call.kwargs["timeout"])
                    for call in self.command.call_args_list]
        self.assertEqual(commands, [
            (self.work, "/setintegritylevel", 32),
            (self.root, "/grant:r", 433), (self.engine, "/grant:r", 430), (self.work, "/grant:r", 33),
            (self.work, "/remove:g", 65), (self.engine, "/remove:g", 460), (self.root, "/remove:g", 465),
        ])
        for revoke in (False, True):
            self.assertEqual(windows_appcontainer._acl_timeout(10**9, revoke=revoke), 900)
        self.assertTrue(all(call.args[0][-1] == "/L" for call in self.command.call_args_list))
        self.assertEqual([(call.args[1], call.kwargs["entries"]) for call in self.verify.call_args_list],
                         [(self.work, 500), (self.engine, 40_000), (self.root, None)])

    def test_unreadable_descendant_after_success_keeps_only_its_grant_pending(self):
        self.prepare()
        self.verify.side_effect = [None, StorageError("DACL inacessível"), None]
        with self.assertRaisesRegex(OSError, "quarentena"):
            self.release()
        self.assertEqual(list(self.profile._workspace_grants), [self.engine])
        self.walk.side_effect = [40_000]
        self.verify.side_effect = None
        self.command.reset_mock()
        self.release()
        self.command.assert_called_once()
        self.verify.assert_called_with(self.profile, self.engine, self.handles, entries=40_000)
        self.assertFalse(self.profile._workspace_grants)

    def test_prelabelled_work_keeps_grants_scoped_to_package_and_tree(self):
        self.prepare()
        sid = f"*{self.profile.sid}"
        self.assertEqual([call.args[0][1:] for call in self.command.call_args_list], [
            [str(self.root), "/grant:r", f"{sid}:(RX)", "/L"],
            [str(self.engine), "/grant:r", f"{sid}:(OI)(CI)(RX)", "/L"],
            [str(self.work), "/grant:r", f"{sid}:(OI)(CI)(M)", "/L"],
        ])

    def test_denied_label_reports_path_and_step_before_any_grant(self):
        self.low.return_value = False
        self.command.return_value = subprocess.CompletedProcess([], 5, stderr=b"raw output")
        with self.assertRaisesRegex(OSError, "/setintegritylevel.*work.*5.*WRITE_OWNER") as error:
            self.prepare()
        self.release()
        self.assertIn(str(self.work), str(error.exception))
        self.assertNotIn("raw output", str(error.exception))
        self.command.assert_called_once()
        self.assertFalse(self.profile._workspace_grants)

    def test_missing_label_after_success_still_blocks_grants(self):
        self.low.return_value = False
        with self.assertRaisesRegex(OSError, "integridade baixa.*work"):
            self.prepare()
        self.command.assert_called_once()
        self.assertFalse(self.profile._workspace_grants)

    def test_label_timeout_has_no_grants_to_revoke(self):
        self.low.return_value = False
        self.command.side_effect = subprocess.TimeoutExpired([], 32)
        with self.assertRaisesRegex(TimeoutError, "/setintegritylevel.*work.*32 s"):
            self.prepare()
        self.release()
        self.command.assert_called_once()
        self.assertFalse(self.profile._workspace_grants)

    def test_denied_grant_identifies_tree_and_keeps_revocation_pending(self):
        self.command.side_effect = [self.ok, subprocess.CompletedProcess([], 5), self.ok, self.ok]
        with self.assertRaisesRegex(OSError, "/grant:r.*ue.*5.*WRITE_DAC") as error:
            self.prepare()
        self.assertIn(str(self.engine), str(error.exception))
        self.assertEqual(list(self.profile._workspace_grants), [self.root, self.engine])
        self.release()
        self.assertFalse(self.profile._workspace_grants)

    def test_timeout_in_grant_rolls_back_before_returning(self):
        for index in (1, 2):
            with self.subTest(index=index):
                self.profile = windows_appcontainer.Profile()
                self.profile._sid_text = "S-1-15-2-123"
                self.walk.side_effect = None
                self.walk.return_value = 40_000
                self.verify.reset_mock()
                self.command.reset_mock()
                paths = [self.engine, self.root] if index == 1 else [self.work, self.engine, self.root]
                self.command.side_effect = [self.ok] * index + [subprocess.TimeoutExpired([], 430)] + [self.ok] * len(paths)
                with self.assertRaisesRegex(TimeoutError, "430 s"):
                    self.prepare()
                self.release()
                self.assertEqual(self.profile._workspace_grants, {})
                self.assertEqual([call.args[0][1:] for call in self.command.call_args_list[index+1:]],
                                 [[str(path), "/remove:g", f"*{self.profile.sid}", "/L"] for path in paths])
                self.assertEqual([(call.args[1], call.kwargs["entries"] is not None) for call in self.verify.call_args_list],
                                 [(path, path != self.root) for path in paths])

    def test_repeated_revoke_timeout_quarantines_and_preserves_pending_grant(self):
        self.prepare()
        expired = subprocess.TimeoutExpired([], 460)
        self.command.side_effect = [self.ok, expired, expired, self.ok]
        with self.assertRaisesRegex(OSError, "quarentena"):
            self.release()
        self.assertEqual(list(self.profile._workspace_grants), [self.engine])
        self.walk.side_effect = [40_000]
        self.command.side_effect = None
        self.release()
        self.verify.assert_called_with(self.profile, self.engine, self.handles, entries=40_000)
        self.assertFalse(self.profile._workspace_grants)


class WorkspaceNameTests(unittest.TestCase):
    def test_noncanonical_names_never_reach_create_file(self):
        parent = r"C:\fixture"
        with patch.object(windows_appcontainer, "_winapi", create=True) as api, \
                windows_appcontainer._WorkspaceHandles() as handles:
            for name in ("", ".", "..", "child.", "child ", "child. ", "child:stream", "a\0b",
                         "a/b", r"a\b", r"..\child", r"\\.\NUL", r"\\?\C:\test", "file*", "file?",
                         "CON", "nuL.txt", "prn .log", "AUX", "COM1.log", "Lpt².txt", "conin$", "CONOUT$.log"):
                with self.subTest(name=name), self.assertRaisesRegex(StorageError, "não canônico"):
                    handles.child(parent, name, 1, 2, existing=False)
            for path in (r"\\?\C:\test", r"\\.\NUL", r"\\host\share", r"C:test", r"C:\.\x", r"C:\..\x"):
                with self.subTest(path=path), self.assertRaises(StorageError):
                    handles.open(path)
            api.CreateFile.assert_not_called()

    def test_invalid_directory_record_cannot_end_the_scan_as_if_empty(self):
        record = windows_appcontainer._DIRECTORY_RECORD
        for step, size in ((0, 0), (0, 1), (0, 6), (8, 2), (record.size + 8, 2)):
            with self.subTest(step=step, size=size), patch.object(windows_appcontainer, "_api") as api:
                api.return_value.directory_info.side_effect = [True, False]
                buffer = record.pack(step, size, 1) + b"a\x00b\x00"
                with self.assertRaisesRegex(StorageError, "registro"):
                    list(windows_appcontainer._directory_entries(123, buffer))


@unittest.skipUnless(os.name == "nt", "requires Windows directory handles")
class WorkspaceTreeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()).resolve() / f"lia-tree-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(self.root.rmdir)
        self.work = self.root / "work"
        self.work.mkdir()
        self.addCleanup(self.work.rmdir)
        self.child = self.work / "child"
        self.child.touch()
        self.addCleanup(self.child.unlink)
        self.profile = windows_appcontainer.Profile()
        self.profile._sid_text = "S-1-15-2-123"
        self.profile._workspace = (self.root, self.work)
        with windows_appcontainer._WorkspaceHandles() as handles:
            for path in (self.root, self.work):
                self.profile._workspace_grants[path] = handles.directory(path)[1]

    def assert_quarantined(self, reason):
        grants = self.profile._workspace_grants.copy()
        with patch.object(windows_appcontainer, "_workspace_acl") as acl:
            with self.assertRaisesRegex(OSError, reason + ".*quarentena"):
                windows_appcontainer.release_workspace(self.profile, self.root, self.work)
            acl.assert_not_called()
        self.assertEqual(self.profile._workspace_grants, grants)

    def test_distinct_trailing_dot_and_space_siblings_quarantine_before_acl(self):
        for suffix in (".", " "):
            alias = "\\\\?\\" + str(self.child) + suffix
            with self.subTest(suffix=suffix), ExitStack() as cleanup:
                with open(alias, "xb"):
                    pass
                cleanup.callback(os.unlink, alias)
                self.assertFalse(os.path.samefile(self.child, alias))
                self.assert_quarantined("não canônico")

    def test_wrong_enumerated_id_and_duplicate_id_quarantine(self):
        index = self.child.stat().st_ino
        for records, reason in (([("child", index + 1)], "identidade"),
                                ([("child", index), ("other", index)], "duplicada")):
            with self.subTest(reason=reason), patch.object(windows_appcontainer, "_directory_entries",
                                                          return_value=records):
                self.assert_quarantined(reason)

    def test_wrong_final_path_closes_handle_and_quarantines(self):
        api = windows_appcontainer._api()
        native = api.final_path

        def wrong_case(handle, buffer, size, flags):
            length = native(handle, buffer, size, flags)
            if buffer.value.endswith(r"\child"):
                buffer.value = buffer.value[:-5] + "Child"
            return length

        with patch.object(api, "final_path", side_effect=wrong_case):
            self.assert_quarantined("caminho final")
        self.child.rename(self.work / "moved").rename(self.child)

    def test_entry_and_shared_handle_budgets_quarantine(self):
        with patch.object(windows_appcontainer, "_MAX_TREE_ENTRIES", 0):
            self.assert_quarantined("limite de entradas")
        with patch.object(windows_appcontainer, "_MAX_WORKSPACE_HANDLES", len(self.work.parts)):
            self.assert_quarantined("limite de handles")

    def test_second_walk_reuses_extended_handles_and_rechecks_enumerated_identity(self):
        api = windows_appcontainer._api()
        winapi = windows_appcontainer._winapi
        with windows_appcontainer._WorkspaceHandles() as handles:
            handles.directory(self.work)
            with patch.object(winapi, "CreateFile", wraps=winapi.CreateFile) as create, \
                    patch.object(api, "final_path", wraps=api.final_path) as final:
                count = windows_appcontainer._check_workspace_tree(self.work, handles)
                self.assertEqual(count, 1)
                windows_appcontainer._check_workspace_tree(self.work, handles, expected=count)
                for index in (0, self.child.stat().st_ino + 1):
                    with patch.object(windows_appcontainer, "_directory_entries", return_value=[("child", index)]):
                        with self.assertRaisesRegex(StorageError, "identidade"):
                            windows_appcontainer._check_workspace_tree(self.work, handles, expected=count)
                create.assert_called_once()
                self.assertEqual(create.call_args.args[0], "\\\\?\\" + str(self.child))
                final.assert_called_once()


@unittest.skipUnless(os.name == "nt", "requires Windows mandatory integrity labels")
class WorkDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()).resolve() / f"lia-label-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(self.root.rmdir)
        self.work = self.root / "work"
        windows_appcontainer.create_work_directory(self.work)
        self.addCleanup(self.work.rmdir)

    def test_inherits_low_integrity_without_relabelling_read_only_files(self):
        nested = self.work / "nested"
        nested.mkdir()
        self.addCleanup(nested.rmdir)
        canary = nested / "canary.txt"
        canary.write_bytes(b"fixture")
        self.addCleanup(canary.unlink)
        canary.chmod(0o400)
        self.addCleanup(canary.chmod, 0o600)
        with patch.object(windows_appcontainer, "_workspace_acl") as acl, windows_appcontainer._WorkspaceHandles() as pins:
            windows_appcontainer._ensure_work_integrity(self.work, 2, None, pins)
            acl.assert_not_called()
        self.assertFalse(os.access(canary, os.W_OK))
        with self.assertRaisesRegex(OSError, "criar.*work"):
            windows_appcontainer.create_work_directory(self.work)

    def test_unlabelled_file_moved_into_work_is_rejected(self):
        source = self.root / "unlabelled.txt"
        source.touch()
        self.addCleanup(source.unlink, missing_ok=True)
        moved = self.work / source.name
        source.rename(moved)
        self.addCleanup(moved.unlink)
        with self.assertRaisesRegex(StorageError, "herança.*unlabelled.txt"), windows_appcontainer._WorkspaceHandles() as pins:
            windows_appcontainer._ensure_work_integrity(self.work, 1, None, pins)

    def test_tree_pins_prevent_replacement_and_detect_new_entries(self):
        nested = self.work / "nested"
        nested.mkdir()
        self.addCleanup(nested.rmdir)
        child = nested / "child"
        child.touch()
        self.addCleanup(child.unlink)
        with windows_appcontainer._WorkspaceHandles() as handles:
            handles.directory(self.work)
            count = windows_appcontainer._check_workspace_tree(self.work, handles)
            for path in (self.work, nested, child):
                with self.subTest(path=path.name), self.assertRaises(PermissionError):
                    path.rename(path.with_suffix(".moved"))
            added = nested / "added"
            added.touch()
            self.addCleanup(added.unlink)
            with self.assertRaisesRegex(StorageError, "mudou"):
                windows_appcontainer._check_workspace_tree(self.work, handles, expected=count)
        child.rename(child.with_suffix(".moved")).rename(child)


class _Listener(http.server.ThreadingHTTPServer):
    accepts = 0
    requests = 0

    def get_request(self):
        result = super().get_request()
        self.accepts += 1
        return result


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests += 1
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


@unittest.skipUnless(os.name == "nt", "requires native Windows AppContainer")
class WindowsAppContainerTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="lia-container-fixture-"))).resolve()
        self.tools = Path(os.environ["SystemRoot"]) / "System32"
        self.sources = self.root / "inputs"
        self.output = self.root / "output"
        self.outside = self.root / "outside"
        self.aap_only = self.root / "all_packages"
        for path in (self.sources, self.output, self.outside, self.aap_only):
            path.mkdir()
            (path / "canary.txt").write_text(path.name, encoding="utf-8")
        user = self._system_command("whoami.exe", "/user", "/fo", "csv", "/nh").stdout.decode(errors="replace")
        sid = next(csv.reader(user.splitlines()))[1]
        self.user_sid = sid
        self._acl(self.outside, "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F")
        self._acl(self.outside / "canary.txt", "/inheritance:r", "/grant:r", f"*{sid}:F")
        self._acl(self.aap_only, "/grant:r", "*S-1-15-2-1:(OI)(CI)RX")

    def _system_command(self, exe, *args):
        result = engine_process.run_command([str(self.tools / exe), *args], env=engine_process.build_env(), cwd=self.root, timeout=10)
        result.check_returncode()
        return result

    def _acl(self, path, *args):
        self.assertTrue(path.is_relative_to(self.root))
        self._system_command("icacls.exe", str(path), *args)

    def _profile(self, least_privileged):
        profile = self.stack.enter_context(windows_appcontainer.Profile(least_privileged=least_privileged))
        windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output, self.sources)
        return profile

    def _launch(self, profile, exe, *args, home=None):
        keys = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEPATH", "TEMP", "TMP")
        overrides = dict.fromkeys(keys, str(home or self.output))
        environ = env_for(EnvProfile.BUILD, os.environ, dict(overrides, PATH=str(self.tools)))
        supervised = engine_process.start([str(self.tools / exe), *args], self.root, environ,
                                          appcontainer=profile, stdin_pipe=True)
        self.stack.callback(supervised.close)
        return supervised

    def _read_canary(self, profile, path):
        return self._launch(profile, "cmd.exe", "/d", "/c", "type", str(path.relative_to(self.root))).wait(10)

    def test_modify_only_parent_allows_creation_but_not_late_relabelling(self):
        parent = self.root / "modify-only"
        parent.mkdir()
        self._acl(parent, "/inheritance:r", "/grant:r", f"*{self.user_sid}:(OI)(CI)M")
        old = parent / "old"
        old.mkdir()
        with self.assertRaisesRegex(OSError, "/setintegritylevel.*old.*5.*WRITE_OWNER"):
            windows_appcontainer._workspace_acl(old, "/setintegritylevel", "(OI)(CI)L", entries=0)

        work = parent / "work"
        windows_appcontainer.create_work_directory(work)
        profile = self.stack.enter_context(windows_appcontainer.Profile(least_privileged=False))
        self.stack.callback(windows_appcontainer.release_workspace, profile, self.root, work, self.sources)
        windows_appcontainer.prepare_workspace(profile, self.root, work, work, self.sources)
        for target, allowed in ((work, True), (old, False), (self.sources, False)):
            output = target / "result.txt"
            result = self._launch(profile, "cmd.exe", "/d", "/c",
                                  f"echo ok> {output.relative_to(self.root)}", home=work).wait(10)
            self.assertEqual(result["exit_code"] == 0, allowed, result["stderr"])
            self.assertEqual(output.exists(), allowed)

    def test_prepared_workspace_creates_writable_profile_temp_under_home(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        home = self.output / "home"
        home.mkdir()
        temp = windows_appcontainer.prepare_workspace(profile, self.root, self.output, home, self.sources)
        self.assertEqual(temp, home / "Packages" / profile.name.casefold() / "AC" / "Temp")
        self.assertTrue(temp.is_dir())
        relative = temp.relative_to(self.root) / "written.txt"
        outcome = self._launch(profile, "cmd.exe", "/d", "/c", f"echo prepared> {relative}", home=home).wait(10)
        self.assertEqual(outcome["exit_code"], 0, outcome["stderr"])
        self.assertEqual((self.root / relative).read_text(encoding="utf-8").strip(), "prepared")

    def test_releases_only_the_retiring_profile_and_reuses_the_copy(self):
        first = self._profile(least_privileged=False)
        second = self._profile(least_privileged=False)
        canary = self.sources / "canary.txt"
        self.assertEqual(self._read_canary(first, canary)["exit_code"], 0)
        self.assertEqual(self._read_canary(second, canary)["exit_code"], 0)

        windows_appcontainer.release_workspace(first, self.root, self.output, self.sources)
        self.assertNotEqual(self._read_canary(first, canary)["exit_code"], 0)
        self.assertEqual(self._read_canary(second, canary)["exit_code"], 0)
        with patch.object(engine_process, "run_command") as command:
            windows_appcontainer.release_workspace(first, self.root, self.output, self.sources)
            command.assert_not_called()
        windows_appcontainer.release_workspace(second, self.root, self.output, self.sources)
        self.assertNotEqual(self._read_canary(second, canary)["exit_code"], 0)
        self.assertEqual(canary.read_text(encoding="utf-8"), "inputs")

    def test_cleans_uncertain_grant_and_retries_only_pending_revocations(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        native = windows_appcontainer._workspace_acl

        def fail_during_work_grant(path, operation, *args, **kwargs):
            native(path, operation, *args, **kwargs)
            if path == self.output and operation == "/grant:r":
                raise OSError("fixture: uncertain grant")

        with patch.object(windows_appcontainer, "_workspace_acl", side_effect=fail_during_work_grant):
            with self.assertRaisesRegex(OSError, "uncertain grant"):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output, self.sources)
        self.assertEqual(list(profile._workspace_grants), [self.root, self.sources, self.output])

        def fail_during_read_only_revocation(path, *args, **kwargs):
            if path == self.sources:
                raise OSError("fixture: incomplete cleanup")
            native(path, *args, **kwargs)

        with patch.object(windows_appcontainer, "_workspace_acl", side_effect=fail_during_read_only_revocation) as acl:
            with self.assertRaisesRegex(OSError, "quarentena"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            self.assertEqual([item.args[0] for item in acl.call_args_list], [self.output, self.sources, self.root])

        with patch.object(windows_appcontainer, "_workspace_acl", wraps=native) as acl:
            with self.assertRaisesRegex(OSError, "escopo preparado"):
                windows_appcontainer.release_workspace(profile, self.root, self.outside, self.sources)
            acl.assert_not_called()
            windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            acl.assert_called_once_with(self.sources, "/remove:g", f"*{profile.sid}", entries=1)

    def _verify_object(self, profile, path):
        with windows_appcontainer._WorkspaceHandles() as handles:
            handles.directory(path.parent)
            handles.open(str(path))
            windows_appcontainer._verify_revocation(profile, path, handles)

    def test_real_inherited_grant_is_gone_after_reported_timeout(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        native = engine_process.run_command
        canary = self.sources / "canary.txt"

        def timeout_after_grant(argv, **kwargs):
            result = native(argv, **kwargs)
            result.check_returncode()
            if argv[1:3] == [str(self.sources), "/grant:r"]:
                with self.assertRaisesRegex(OSError, "SID"):
                    self._verify_object(profile, canary)
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return result

        with patch.object(engine_process, "run_command", side_effect=timeout_after_grant):
            with self.assertRaises(TimeoutError):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output, self.sources)
        self.assertFalse(profile._workspace_grants)
        for path in (self.root, self.sources, canary):
            self._verify_object(profile, path)
        self.assertNotEqual(self._read_canary(profile, canary)["exit_code"], 0)

    def test_successful_revoke_with_residual_child_ace_quarantines_tree(self):
        profile = self._profile(least_privileged=False)
        child = self.output / "new" / "generated.txt"
        child.parent.mkdir()
        child.touch()
        self._acl(child, "/grant:r", f"*{profile.sid}:(RX)")
        with self.assertRaisesRegex(OSError, "SID.*quarentena"):
            windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self.assertEqual(list(profile._workspace_grants), [self.output])
        self._acl(child, "/remove:g", f"*{profile.sid}")
        windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self.assertFalse(profile._workspace_grants)

    def test_explicit_grant_on_distinct_dot_sibling_cannot_hide_behind_canary(self):
        profile = self._profile(least_privileged=False)
        child = self.output / "explicit.txt"
        child.touch()
        self._acl(child, "/grant:r", f"*{profile.sid}:(RX)")
        canary = self.output / "canary.txt"
        alias = "\\\\?\\" + str(canary) + "."
        os.rename(child, alias)
        try:
            self.assertFalse(os.path.samefile(alias, canary))
            with self.assertRaisesRegex(OSError, "não canônico.*quarentena"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            self.assertIn(self.output, profile._workspace_grants)
        finally:
            os.rename(alias, child)
        # Once the name is unambiguous the residual explicit ACE must still block reuse.
        with self.assertRaisesRegex(OSError, "SID.*quarentena"):
            windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self._acl(child, "/remove:g", f"*{profile.sid}")
        windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self.assertFalse(profile._workspace_grants)

    def test_revoke_timeout_with_residual_child_ace_quarantines_tree(self):
        profile = self._profile(least_privileged=False)
        canary = self.sources / "canary.txt"
        self._acl(canary, "/grant:r", f"*{profile.sid}:(RX)")
        native = engine_process.run_command
        attempts = 0

        def timeout_once(argv, **kwargs):
            nonlocal attempts
            if argv[1:3] == [str(self.sources), "/remove:g"]:
                attempts += 1
                if attempts == 1:
                    raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return native(argv, **kwargs)

        with patch.object(engine_process, "run_command", side_effect=timeout_once):
            with self.assertRaisesRegex(OSError, "quarentena"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self.assertEqual(attempts, 2)
        self.assertEqual(list(profile._workspace_grants), [self.sources])
        self._acl(canary, "/remove:g", f"*{profile.sid}")
        windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
        self.assertFalse(profile._workspace_grants)

    def test_release_refuses_a_redirected_path_added_after_preparation(self):
        profile = self._profile(least_privileged=True)
        relative = self.output.relative_to(self.root) / "redirected"
        redirected = self.root / relative
        self._system_command("cmd.exe", "/d", "/c", "mklink", "/J", str(relative), self.outside.name)
        try:
            with patch.object(engine_process, "run_command") as command, self.assertRaisesRegex(OSError, "área.*mudou"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            command.assert_not_called()
        finally:
            redirected.rmdir()
        windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)

    def test_release_refuses_a_directory_replaced_at_the_prepared_path(self):
        profile = self._profile(least_privileged=True)
        displaced = self.output.with_name("displaced")
        self.output.rename(displaced)
        self.output.mkdir()
        try:
            with patch.object(engine_process, "run_command") as command, self.assertRaisesRegex(OSError, "diretório.*mudou"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            command.assert_not_called()
        finally:
            self.output.rmdir()
            displaced.rename(self.output)
        windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)

    def test_cancelled_workspace_walk_finishes_before_granting_permissions(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        (self.sources / "first.txt").write_bytes(b"fixture")
        with patch.object(windows_appcontainer, "_workspace_acl") as acl:
            with self.assertRaisesRegex(StorageError, "cancelada"):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output,
                                                        self.sources, is_cancelled=lambda: True)
            windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            acl.assert_not_called()

    def test_rejects_overlapping_and_outside_trees_before_changing_permissions(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        for root, work, home, read_only in (
                (self.sources, self.output, self.output, ()),
                (self.root, self.output, self.outside, ()),
                (self.root, self.output, self.output, (self.output,)),
                (self.root, self.output, self.output, (self.sources, self.sources))):
            with self.subTest(root=root, work=work, home=home, read_only=read_only), patch.object(engine_process, "run_command") as command:
                with self.assertRaises(StorageError):
                    windows_appcontainer.prepare_workspace(profile, root, work, home, *read_only)
                command.assert_not_called()

    def test_rejects_junction_and_hardlink_inside_declared_trees(self):
        profile = self.stack.enter_context(windows_appcontainer.Profile())
        redirected = self.sources / "redirected"
        self._system_command("cmd.exe", "/d", "/c", "mklink", "/J",
                             str(redirected.relative_to(self.root)), self.outside.name)
        try:
            with patch.object(engine_process, "run_command") as command, self.assertRaisesRegex(StorageError, "junctions"):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output, self.sources)
            command.assert_not_called()
        finally:
            redirected.rmdir()
        hardlink = self.output / "shared.txt"
        os.link(self.outside / "canary.txt", hardlink)
        try:
            with patch.object(engine_process, "run_command") as command, self.assertRaisesRegex(StorageError, "hardlinks"):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output)
            command.assert_not_called()
        finally:
            hardlink.unlink()

    def test_profiles_access_declared_fixture_trees(self):
        for least_privileged in (False, True):
            with self.subTest(least_privileged=least_privileged):
                profile = self._profile(least_privileged=least_privileged)
                result = self._read_canary(profile, self.sources / "canary.txt")
                self.assertEqual((result["exit_code"], result["stdout"]), (0, "inputs"))
                outside = self._read_canary(profile, self.outside / "canary.txt")
                self.assertNotEqual(outside["exit_code"], 0)
                self.assertNotIn("outside", outside["stdout"])
                for relative, allowed in (("output", True), ("inputs", False), ("outside", False)):
                    filename = f"written-{least_privileged}.txt"
                    result = self._launch(profile, "cmd.exe", "/d", "/c", f"echo safe> {relative}\\{filename}").wait(10)
                    self.assertEqual(result["exit_code"] == 0, allowed, relative)
                    self.assertEqual((self.root / relative / filename).exists(), allowed, relative)
        self.assertEqual((self.outside / "canary.txt").read_text(encoding="utf-8"), "outside")

    def test_lpac_opt_out_differs_from_ordinary_appcontainer(self):
        ordinary = self._profile(least_privileged=False)
        least_privileged = self._profile(least_privileged=True)
        self.assertNotEqual(ordinary.sid, least_privileged.sid)
        canary = self.aap_only / "canary.txt"
        self.assertEqual(self._read_canary(ordinary, canary)["exit_code"], 0)
        result = self._read_canary(least_privileged, canary)
        self.assertNotEqual(result["exit_code"], 0)
        self.assertNotIn("all_packages", result["stdout"])

    def test_ordinary_profile_keeps_the_previous_snapshot_outside_its_writable_tree(self):
        selected = self.output / "snapshots" / "selected"
        previous = selected.with_name("previous")
        selected.mkdir(parents=True)
        previous.mkdir()
        profile = self.stack.enter_context(windows_appcontainer.Profile(least_privileged=False))
        windows_appcontainer.prepare_workspace(profile, self.root, selected, selected, self.sources)
        for target, allowed in ((selected, True), (previous, False)):
            relative = target.relative_to(self.root) / "result.txt"
            result = self._launch(profile, "cmd.exe", "/d", "/c", f"echo result> {relative}", home=selected).wait(10)
            self.assertEqual(result["exit_code"] == 0, allowed, result["stderr"])
            self.assertEqual((target / "result.txt").exists(), allowed)

    def test_appcontainer_with_no_capabilities_cannot_connect_to_fixture_loopback(self):
        profile = self._profile(least_privileged=False)
        with _Listener(("127.0.0.1", 0), _Handler) as listener:
            worker = Thread(target=listener.serve_forever)
            worker.start()
            try:
                args = ("-q", "--silent", "--noproxy", "*", "--proto", "=http", "--max-time", "2",
                        f"http://127.0.0.1:{listener.server_port}/canary")
                self._system_command("curl.exe", *args)
                self.assertEqual((listener.accepts, listener.requests), (1, 1))
                restricted = self._launch(profile, "curl.exe", *args).wait(10)
                self.assertIn(restricted["exit_code"], (7, 28))  # connection denied or timed out
                self.assertEqual((listener.accepts, listener.requests), (1, 1))
            finally:
                listener.shutdown()
                worker.join(5)

    def test_existing_job_cancels_lpac_process(self):
        profile = self._profile(least_privileged=True)
        child = self._launch(profile, "cmd.exe", "/d", "/c", "set /p pending=waiting")
        self.assertTrue(child.is_running())
        self.assertTrue(child.cancel())
        self.assertEqual(child.wait(10)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertFalse(child.is_running())

    def test_existing_job_reaps_lpac_process_on_timeout(self):
        profile = self._profile(least_privileged=True)
        child = self._launch(profile, "cmd.exe", "/d", "/c", "set /p pending=waiting")
        with self.assertRaises(TimeoutError):
            child.wait(0.5)
        self.assertFalse(child.is_running())

    def test_failed_token_verification_never_resumes_child(self):
        profile = self._profile(least_privileged=True)
        with patch.object(windows_appcontainer, "_verify_token", side_effect=OSError("token failure")) as verify:
            with self.assertRaisesRegex(OSError, "token failure"):
                self._launch(profile, "cmd.exe", "/d", "/c", "echo wrong> output\\unexpected.txt")
        verify.assert_called_once()
        self.assertFalse((self.output / "unexpected.txt").exists())


if __name__ == "__main__":
    unittest.main()
