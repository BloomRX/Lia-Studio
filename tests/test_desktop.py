"""Teste do ciclo de vida da shell sem exigir Windows, GUI ou rede externa."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from urllib.request import urlopen
from urllib.parse import urlsplit
import socket
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desktop  # noqa: E402


class FakeWebView:
    def __init__(self, fail=False):
        self.settings = {}
        self.fail = fail
        self.window = None
        self.gui = None
        self.health = None
        self.index = None
        self.headless = None

    def create_window(self, *args, **kwargs):
        self.window = (args, kwargs)

    def start(self, *, gui):
        self.gui = gui
        url = self.window[0][1]
        with urlopen(url + "api/health", timeout=2) as response:
            self.health = response.read().decode("utf-8")
        with urlopen(url + "api/headless/status", timeout=2) as response:
            self.headless = json.load(response)
        with urlopen(url, timeout=2) as response:
            self.index = response.read().decode("utf-8")
        with urlopen(url + "static/v2-shell.js", timeout=2) as response:
            self.shell_script = response.read().decode("utf-8")
        if self.fail:
            raise RuntimeError("GUI não abriu")


class TestDesktopShell(unittest.TestCase):
    def setUp(self):
        from app import server
        from app.lia.storage import Storage
        sandbox = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(server, "storage", Storage(Path(sandbox))))


    def open_server(self, *args):
        self.httpd = desktop.ThreadingHTTPServer(*args)
        return self.httpd

    def assert_closed(self, parts):
        self.assertEqual(self.httpd.server_address, (parts.hostname, parts.port))
        self.assertEqual(self.httpd.socket.fileno(), -1)
        if "p05.sandbox" in sys.modules:
            # Depois do close, uma conexão poderia atingir outro listener.
            self.assertNotIn(parts.port, sys.modules["p05.sandbox"].PORTS)
        else:
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex((parts.hostname, parts.port)), 0)

    def test_window_uses_existing_api_on_random_loopback_port_then_closes_it(self):
        view = FakeWebView()
        desktop.run_window(view, server_factory=self.open_server)
        self.assertEqual(view.gui, "edgechromium")
        title, url = view.window[0]
        self.assertEqual(title, "Lia Studio")
        self.assertTrue(view.window[1]["text_select"])
        self.assertTrue(view.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"])
        self.assertTrue(view.window[1]["zoomable"])  # pywebview desabilita por padrão
        parts = urlsplit(url)
        self.assertEqual(parts.hostname, "127.0.0.1")
        self.assertNotEqual(parts.port, 8080)  # sem conflito com o preview/CLI normal
        self.assertIn('"offline": true', view.health)
        self.assertEqual(view.headless["owner_channel"], "unconfigured")
        self.assertIn("Lia Studio", view.index)
        self.assertIn('src="/static/v2-shell.js"', view.index)
        self.assertRegex(view.index, r'<nav id="v2-sidebar"[^>]* hidden>')
        self.assertIn("window.LiaV2Shell", view.shell_script)
        self.assertFalse(view.settings["ALLOW_FILE_URLS"])
        self.assertFalse(view.settings["ALLOW_DOWNLOADS"])
        self.assert_closed(parts)

    def test_window_loads_the_same_owner_verifier_as_the_cli(self):
        from app import server
        from app.lia.storage import storage_id

        token = server.local_server.enroll_owner(server.storage.projects_dir)
        view = FakeWebView()
        desktop.run_window(view)
        self.assertEqual(view.headless["owner_channel"], "available")
        self.assertEqual(view.headless["store"], storage_id(server.storage.projects_dir))
        self.assertNotIn(token, json.dumps(view.headless))

    def test_packaged_health_uses_embedded_identity_without_git(self):
        from app import server
        for dirty in (False, True):
            view = FakeWebView()
            with (mock.patch.object(sys, "frozen", True, create=True),
                  mock.patch.object(sys, "_lia_revision", ("a" * 40, dirty), create=True)):
                desktop.run_window(view)
            health = json.loads(view.health)
            self.assertEqual(health["revision"], "a" * 40)
            self.assertIs(health["revision_dirty"], dirty)
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertIsNone(server.local_server.source_revision(server.ROOT_DIR)["revision"])

    def test_server_is_closed_even_when_webview_fails(self):
        view = FakeWebView(fail=True)
        with self.assertRaisesRegex(RuntimeError, "GUI não abriu"):
            desktop.run_window(view, server_factory=self.open_server)
        parts = urlsplit(view.window[0][1])
        self.assert_closed(parts)

    def test_second_instance_points_to_open_window_and_data_folder(self):
        from app import server

        projects_dir = server.storage.projects_dir
        view = FakeWebView()
        with server.local_server.claim(projects_dir, ("127.0.0.1", 12345)), \
             mock.patch.object(desktop.sys, "platform", "win32"), \
             mock.patch.dict("os.environ", {"HOST": "127.0.0.1"}), \
             mock.patch.dict(sys.modules, {"webview": view}), \
             mock.patch.object(desktop, "webview2_available", return_value=True), \
             mock.patch.object(desktop, "_show_error") as show:
            self.assertEqual(desktop.main(), 1)
            self.assertTrue(server.local_server.active(projects_dir)[0])
        self.assertIsNone(view.window)
        show.assert_called_once_with(
            "Já existe um Lia Studio aberto com esta pasta de dados. "
            "Use a janela aberta ou feche-a antes de tentar novamente.\n\n"
            f"Pasta de dados: {projects_dir}"
        )

    def test_other_storage_error_keeps_generic_message_without_paths(self):
        from app import server
        from app.lia.storage import StorageError

        view = FakeWebView()
        with mock.patch.object(desktop.sys, "platform", "win32"), \
             mock.patch.dict("os.environ", {"HOST": "127.0.0.1"}), \
             mock.patch.dict(sys.modules, {"webview": view}), \
             mock.patch.object(desktop, "webview2_available", return_value=True), \
             mock.patch.object(server.local_server, "claim", side_effect=StorageError(r"C:\privado\arquivo")), \
             mock.patch.object(desktop, "_show_error") as show:
            self.assertEqual(desktop.main(), 1)
        show.assert_called_once_with(
            "Não foi possível iniciar a janela desktop. Confira o WebView2 Runtime "
            "e as dependências opcionais antes de tentar novamente."
        )

    def test_linux_launcher_does_not_attempt_to_start_gui(self):
        with mock.patch.object(desktop.sys, "platform", "linux"), contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(desktop.main(), 2)
        self.assertIn("Windows", errors.getvalue())

    def test_webview2_registry_missing_or_invalid_fails_closed(self):
        class Registry:
            HKEY_CURRENT_USER = 1
            HKEY_LOCAL_MACHINE = 2
            def __init__(self, version=None): self.version = version
            def OpenKey(self, root, path):
                if root != 1 or not self.version: raise FileNotFoundError()
                return contextlib.nullcontext("key")
            def QueryValueEx(self, key, name): return self.version, 1
        for version in (None, "", "0.0.0.0", "nonsense"):
            self.assertFalse(desktop.webview2_available(Registry(version)))
        self.assertTrue(desktop.webview2_available(Registry("154.0.4258.53")))

    def test_missing_webview2_stops_before_server_or_gui_import(self):
        with mock.patch.object(desktop.sys, "platform", "win32"), \
             mock.patch.dict("os.environ", {"HOST": "127.0.0.1"}), \
             mock.patch.object(desktop, "webview2_available", return_value=False), \
             mock.patch.object(desktop, "_show_error") as show:
            self.assertEqual(desktop.main(), 2)
        self.assertIn("WebView2 Runtime", show.call_args.args[0])

    def test_external_host_is_rejected_by_desktop_before_importing_webview(self):
        with mock.patch.object(desktop.sys, "platform", "win32"), mock.patch.dict("os.environ", {"HOST": "0.0.0.0"}), mock.patch.object(desktop, "_show_error") as show:
            self.assertEqual(desktop.main(), 2)
        self.assertIn("HOST externo", show.call_args.args[0])


if __name__ == "__main__":
    with contextlib.ExitStack() as stack:
        if "p05.sandbox" not in sys.modules:
            from app.lia.storage import resolve_root
            home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(mock.patch.object(Path, "home", return_value=home))
            resolve_root(home / "store")
        unittest.main(verbosity=2)
