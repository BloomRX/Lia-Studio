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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import engine_process, windows_appcontainer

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
        self._acl(self.output, "/setintegritylevel", "(OI)(CI)L")

    def _system_command(self, exe, *args):
        return subprocess.run([str(self.tools / exe), *args], capture_output=True, check=True,
                              creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)

    def _acl(self, path, *args):
        self.assertTrue(path.is_relative_to(self.root))
        self._system_command("icacls.exe", str(path), *args)

    def _profile(self, least_privileged):
        profile = self.stack.enter_context(windows_appcontainer.Profile(least_privileged=least_privileged))
        self._acl(self.root, "/grant", f"*{profile.sid}:(RX)")
        self._acl(self.sources, "/grant", f"*{profile.sid}:(OI)(CI)RX")
        self._acl(self.output, "/grant", f"*{profile.sid}:(OI)(CI)M")
        return profile

    def _launch(self, profile, exe, *args):
        environ = engine_process.build_env()
        for key in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEPATH", "TEMP", "TMP"):
            environ[key] = str(self.output)
        environ["PATH"] = str(self.tools)
        supervised = engine_process.start([str(self.tools / exe), *args], self.root, environ,
                                          appcontainer=profile, stdin_pipe=True)
        self.stack.callback(supervised.close)
        return supervised

    def _read_canary(self, profile, path):
        return self._launch(profile, "cmd.exe", "/d", "/c", "type", str(path.relative_to(self.root))).wait(10)

    def test_lpac_reads_only_granted_files_and_writes_only_output(self):
        profile = self._profile(least_privileged=True)
        result = self._read_canary(profile, self.sources / "canary.txt")
        self.assertEqual((result["exit_code"], result["stdout"]), (0, "inputs"))
        outside = self._read_canary(profile, self.outside / "canary.txt")
        self.assertNotEqual(outside["exit_code"], 0)
        self.assertNotIn("outside", outside["stdout"])
        for relative, allowed in (("output", True), ("inputs", False), ("outside", False)):
            with self.subTest(relative=relative):
                result = self._launch(profile, "cmd.exe", "/d", "/c", f"echo safe> {relative}\\written.txt").wait(10)
                self.assertEqual(result["exit_code"] == 0, allowed)
                self.assertEqual((self.root / relative / "written.txt").exists(), allowed)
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
