"""Windows process-tree cleanup using headless Python fixtures only."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.lia import engine_process  # noqa: E402

PYTHON = [sys.executable, "-I", "-S", "-B", "-c"]
STILL_ACTIVE = 259
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
PROCESS_CONSOLE_HOST_PROCESS = 49
PARENT = """
import subprocess, sys, time
from pathlib import Path

own_console = '--own-console' in sys.argv[2:]
grandchild_code = 'import time; time.sleep(60)'
flags = subprocess.CREATE_NO_WINDOW
startup = None
if own_console:
    flags = subprocess.CREATE_NEW_CONSOLE
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE
    # Publish readiness from the grandchild after Windows attaches its console.
    grandchild_code = '''
import os, time
from pathlib import Path
Path('grandchild.pid').write_text(str(os.getpid()), encoding='ascii')
time.sleep(60)
'''

grandchild = subprocess.Popen(
    [sys.executable, '-I', '-S', '-B', '-c', grandchild_code],
    creationflags=flags,
    startupinfo=startup,
)
if not own_console:
    Path('grandchild.pid').write_text(str(grandchild.pid), encoding='ascii')
print('reader fixture', flush=True)
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    if Path('exit').is_file():
        sys.exit(int(sys.argv[1]))
    time.sleep(.02)
"""


@unittest.skipUnless(os.name == "nt", "requires Windows Job Objects and Win32 process handles")
class TestProcessCleanup(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lia-process-cleanup-")))
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        bind = engine_process.windows_process_launch.bind
        self.open_process = bind(kernel, "OpenProcess", wintypes.HANDLE,
                                 wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.get_exit_code = bind(kernel, "GetExitCodeProcess", wintypes.BOOL,
                                  wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        self.terminate = bind(kernel, "TerminateProcess", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
        self.close_handle = bind(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)

    def read_pid(self, folder, name):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                value = (folder / name).read_text(encoding="ascii")
            except FileNotFoundError:
                pass
            else:
                if value.isdecimal():
                    return int(value)
            time.sleep(.02)
        self.fail(f"fixture did not report {name}")

    def exit_code(self, handle):
        code = wintypes.DWORD()
        if not self.get_exit_code(handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value

    def open_fixture(self, pid, *, query=PROCESS_QUERY_LIMITED_INFORMATION, job=None):
        handle = self.open_process(query | PROCESS_TERMINATE, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.addCleanup(self.close_handle, handle)
        if job is not None:
            member = wintypes.BOOL()
            if not engine_process._kernel.IsProcessInJob(handle, job, ctypes.byref(member)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.assertTrue(member.value, f"console host {pid} is outside the fixture Job")

        def cleanup():
            if self.exit_code(handle) == STILL_ACTIVE:
                # This handle has been retained since this fixture was running.
                self.terminate(handle, 1)

        self.addCleanup(cleanup)
        self.assertEqual(self.exit_code(handle), STILL_ACTIVE)
        return handle

    def start_tree(self, folder=None, parent_exit=0, *, own_console=False):
        folder = self.folder if folder is None else folder
        folder.mkdir(exist_ok=True)
        argv = [*PYTHON, PARENT, str(parent_exit)]
        if own_console:
            argv.append("--own-console")
        process = engine_process.start(argv, folder, engine_process.minimal_env())
        self.addCleanup(process.close)
        parent = self.open_fixture(process.pid)
        query = PROCESS_QUERY_INFORMATION if own_console else PROCESS_QUERY_LIMITED_INFORMATION
        grandchild = self.open_fixture(self.read_pid(folder, "grandchild.pid"), query=query)
        return process, parent, grandchild

    def start_console_tree(self, parent_exit=0):
        process, parent, grandchild = self.start_tree(parent_exit=parent_exit, own_console=True)
        ntdll = ctypes.WinDLL("ntdll")
        query = engine_process.windows_process_launch.bind(
            ntdll, "NtQueryInformationProcess", wintypes.LONG, wintypes.HANDLE, wintypes.ULONG,
            ctypes.POINTER(ctypes.c_size_t), wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
        )
        host = ctypes.c_size_t()
        status = query(grandchild, PROCESS_CONSOLE_HOST_PROCESS, ctypes.byref(host), ctypes.sizeof(host), None)
        self.assertEqual(status, 0, f"ProcessConsoleHostProcess failed with NTSTATUS 0x{status & 0xffffffff:08x}")
        host_pid = host.value & ~3  # The low two bits carry flags.
        self.assertGreater(host_pid, 0, "grandchild has no console host")
        conhost = self.open_fixture(host_pid, job=process._job)
        return process, parent, grandchild, conhost

    def assert_exited(self, *handles):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if all(self.exit_code(handle) != STILL_ACTIVE for handle in handles):
                return
            time.sleep(.02)
        self.assertTrue(all(self.exit_code(handle) != STILL_ACTIVE for handle in handles),
                        "fixture process survived for five seconds after cleanup")

    def test_parent_success_reaps_grandchild(self):
        process, parent, grandchild = self.start_tree()
        process._expect_descendant = True
        (self.folder / "exit").touch()
        self.assertEqual(process.wait(5)["exit_code"], 0)
        self.assert_exited(parent, grandchild)

    def test_parent_failure_reaps_grandchild(self):
        process, parent, grandchild = self.start_tree(parent_exit=1)
        process._expect_descendant = True
        (self.folder / "exit").touch()
        self.assertEqual(process.wait(5)["exit_code"], 1)
        self.assert_exited(parent, grandchild)

    def test_stdout_reader_exception_reaps_tree(self):
        process, parent, grandchild = self.start_tree()

        def fail_reader(chunk):
            self.assertIn(b"reader fixture", chunk)
            raise ValueError("fixture reader failed")

        with self.assertRaisesRegex(ValueError, "fixture reader failed"):
            process.wait(5, on_stdout=fail_reader)
        self.assert_exited(parent, grandchild)

    def test_cancellation_reaps_tree(self):
        process, parent, grandchild = self.start_tree()
        self.assertTrue(process.cancel())
        self.assertEqual(process.wait(5)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assert_exited(parent, grandchild)

    def test_timeout_reaps_tree(self):
        process, parent, grandchild = self.start_tree()
        with self.assertRaises(TimeoutError):
            process.wait(.05)
        self.assert_exited(parent, grandchild)

    def test_parent_success_reaps_console_host(self):
        process, *tree = self.start_console_tree()
        process._expect_descendant = True
        (self.folder / "exit").touch()
        self.assertEqual(process.wait(5)["exit_code"], 0)
        self.assert_exited(*tree)
        self.assertEqual(process.resource_usage()["job_active_processes"], 0)

    def test_parent_failure_reaps_console_host(self):
        process, *tree = self.start_console_tree(parent_exit=1)
        process._expect_descendant = True
        (self.folder / "exit").touch()
        self.assertEqual(process.wait(5)["exit_code"], 1)
        self.assert_exited(*tree)

    def test_cancellation_reaps_console_host(self):
        process, *tree = self.start_console_tree()
        self.assertTrue(process.cancel())
        self.assertEqual(process.wait(5)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assert_exited(*tree)

    def test_timeout_reaps_console_host(self):
        process, *tree = self.start_console_tree()
        with self.assertRaises(TimeoutError):
            process.wait(.05)
        self.assert_exited(*tree)

    def test_shutdown_closes_all_registered_jobs_only(self):
        first, *first_tree = self.start_tree(self.folder / "first")
        second, *second_tree = self.start_tree(self.folder / "second")
        unrelated = subprocess.Popen([*PYTHON, "import time; time.sleep(60)"],
                                     creationflags=subprocess.CREATE_NO_WINDOW)

        def reap_unrelated():
            if unrelated.poll() is None:
                unrelated.kill()
            unrelated.wait(5)

        self.addCleanup(reap_unrelated)
        reading, release_reader = Event(), Event()

        def receive_stdout(_):
            reading.set()
            self.assertTrue(release_reader.wait(8), "shutdown is waiting for the reader")

        with patch.object(engine_process, "_shutting_down", False), ThreadPoolExecutor(1) as pool:
            waiter = pool.submit(first.wait, 10, on_stdout=receive_stdout)
            try:
                self.assertTrue(reading.wait(5))
                engine_process.shutdown()
                self.assert_exited(*first_tree, *second_tree)
                self.assertNotIn(first, engine_process._active_jobs)
                self.assertNotIn(second, engine_process._active_jobs)
                self.assertIsNone(unrelated.poll())
                with self.assertRaisesRegex(OSError, "Studio está encerrando"):
                    unexpected = engine_process.start([*PYTHON, "pass"], self.folder, engine_process.minimal_env())
                    self.addCleanup(unexpected.close)
                engine_process.shutdown()
            finally:
                release_reader.set()
            self.assertEqual(waiter.result(5)["exit_code"], engine_process.CANCEL_EXIT_CODE)

    def test_desktop_finally_reaps_tree_if_window_fails(self):
        import app
        import desktop

        _, parent, grandchild = self.start_tree()
        server = Mock()
        server.storage.projects_dir = self.folder
        server.local_server.claim.return_value = nullcontext()
        httpd = Mock(server_address=("127.0.0.1", 12345))
        webview = Mock(settings={})
        loaded, closing, closed = MagicMock(), MagicMock(), MagicMock()
        events = webview.create_window.return_value.events
        events.loaded, events.closing, events.closed = loaded, closing, closed
        webview.start.side_effect = RuntimeError("fixture window failed")
        with patch.object(app, "server", server, create=True), patch.object(engine_process, "_shutting_down", False):
            with self.assertRaisesRegex(RuntimeError, "fixture window failed"):
                desktop.run_window(webview, server_factory=Mock(return_value=httpd))
        loaded.__iadd__.assert_called_once()
        closing.__iadd__.assert_called_once_with(httpd.desktop_session.begin_close)
        closed.__iadd__.assert_called_once_with(httpd.desktop_session.close)
        webview.start.assert_called_once_with(gui="edgechromium")
        httpd.server_close.assert_called_once()
        self.assert_exited(parent, grandchild)

    def test_atexit_reaps_registered_tree_before_interpreter_exit(self):
        program = f"""
import atexit, sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})

@atexit.register
def report():
    Path('remaining-jobs').write_text(str(len(engine_process._active_jobs)), encoding='ascii')

from app.lia import engine_process, storage
storage.resolve_root()
parent = engine_process.start([sys.executable, '-I', '-S', '-B', '-c', {PARENT!r}, '0'], Path.cwd(), engine_process.minimal_env())
Path('parent.pid').write_text(str(parent.pid), encoding='ascii')
deadline = time.monotonic() + 10
while time.monotonic() < deadline and not Path('shutdown').exists():
    time.sleep(.02)
"""
        supervisor = engine_process.start([*PYTHON, program], self.folder, engine_process.minimal_env())
        self.addCleanup(supervisor.close)
        parent = self.open_fixture(self.read_pid(self.folder, "parent.pid"))
        grandchild = self.open_fixture(self.read_pid(self.folder, "grandchild.pid"))
        (self.folder / "shutdown").touch()
        self.assertEqual(supervisor.wait(5)["exit_code"], 0)
        self.assertEqual((self.folder / "remaining-jobs").read_text(encoding="ascii"), "0")
        self.assert_exited(parent, grandchild)


if __name__ == "__main__":
    unittest.main()
