"""Exercise real Windows tokens and the existing Job with disposable resources."""
import csv
from contextlib import ExitStack
import http.server
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import engine_process, windows_appcontainer
from app.lia.storage import StorageError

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
        self._acl(self.outside, "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F")
        self._acl(self.outside / "canary.txt", "/inheritance:r", "/grant:r", f"*{sid}:F")
        self._acl(self.aap_only, "/grant:r", "*S-1-15-2-1:(OI)(CI)RX")

    def _system_command(self, exe, *args):
        result = engine_process.run_command([str(self.tools / exe), *args], cwd=self.root, timeout=10)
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
        environ = engine_process.build_env()
        for key in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEPATH", "TEMP", "TMP"):
            environ[key] = str(home or self.output)
        environ["PATH"] = str(self.tools)
        supervised = engine_process.start([str(self.tools / exe), *args], self.root, environ,
                                          appcontainer=profile, stdin_pipe=True)
        self.stack.callback(supervised.close)
        return supervised

    def _read_canary(self, profile, path):
        return self._launch(profile, "cmd.exe", "/d", "/c", "type", str(path.relative_to(self.root))).wait(10)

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

        def fail_during_work_grant(path, *args):
            native(path, *args)
            if path == self.output:
                raise OSError("fixture: uncertain grant")

        with patch.object(windows_appcontainer, "_workspace_acl", side_effect=fail_during_work_grant):
            with self.assertRaisesRegex(OSError, "uncertain grant"):
                windows_appcontainer.prepare_workspace(profile, self.root, self.output, self.output, self.sources)

        def fail_during_read_only_revocation(path, *args):
            if path == self.sources:
                raise OSError("fixture: incomplete cleanup")
            native(path, *args)

        with patch.object(windows_appcontainer, "_workspace_acl", side_effect=fail_during_read_only_revocation) as acl:
            with self.assertRaisesRegex(OSError, "quarentena"):
                windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            self.assertEqual([item.args[0] for item in acl.call_args_list], [self.output, self.sources, self.root])

        with patch.object(windows_appcontainer, "_workspace_acl", wraps=native) as acl:
            with self.assertRaisesRegex(OSError, "escopo preparado"):
                windows_appcontainer.release_workspace(profile, self.root, self.outside, self.sources)
            acl.assert_not_called()
            windows_appcontainer.release_workspace(profile, self.root, self.output, self.sources)
            acl.assert_called_once_with(self.sources, "/remove:g", f"*{profile.sid}")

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
