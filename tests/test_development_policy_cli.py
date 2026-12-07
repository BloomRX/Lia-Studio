"""Exercise the owner's policy command with in-memory HTTP responses."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


TOKEN = "a" * 43
REVISION = "b" * 64
SERVICE_PORT = run._service_port


class Terminal(io.StringIO):
    def isatty(self):
        return True


class DevelopmentPolicyCLI(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.out = self.stack.enter_context(redirect_stdout(Terminal()))
        self.err = self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.project = str(Path("Projeto São Paulo").absolute())
        self.root = Path("data").absolute()
        self.stack.enter_context(patch.object(run, "default_projects_dir", return_value=self.root))
        self.port = self.stack.enter_context(patch.object(run, "_service_port", return_value=8118))
        self.status = self.stack.enter_context(patch.object(run, "_headless_status", return_value={
            "mode": "coordinator", "owner_channel": "available",
        }))
        self.credentials = self.stack.enter_context(patch.object(run.getpass, "getpass", return_value=TOKEN))
        self.confirm = self.stack.enter_context(patch("builtins.input", return_value="APLICAR"))
        self.connect = self.stack.enter_context(patch.object(run.http.client, "HTTPConnection"))
        self.ensure = self.stack.enter_context(patch.object(run, "ensure"))
        self.stop = self.stack.enter_context(patch.object(run, "stop"))
        self.addCleanup(self.ensure.assert_not_called)
        self.addCleanup(self.stop.assert_not_called)
        self.preview = {
            "state": "preview", "revision": REVISION, "workspace": self.project,
            "accounts": [{"name": "Trabalho", "agent": "codex"}, {"name": "Revisão", "agent": "claude"}],
            "write_roots": ["Source", "Config"], "engine_actions": ["build", "test"],
            "additional_budget_usd": 0,
        }

    def cli(self, argv=None, *, tty=True):
        args = argv if argv is not None else ["--development-policy", self.project, "--port", "8400",
                                               "--account", "Trabalho", "--account", "Revisão",
                                               "--write-root", "Source", "--write-root", "Config",
                                               "--engine-action", "build", "--engine-action", "test"]
        stream = Terminal() if tty else io.StringIO()
        with patch.object(sys, "argv", ["run.py", *args]), patch.object(sys, "stdin", stream):
            return run.main()

    def respond(self, *responses):
        connections = []
        for status, payload in responses:
            connection = Mock()
            connection.getresponse.return_value.status = status
            connection.getresponse.return_value.read.return_value = json.dumps(payload).encode("utf-8")
            self.addCleanup(connection.close.assert_called_once_with)
            connections.append(connection)
        self.connect.side_effect = connections
        return connections

    def test_uses_discovered_port_and_confirms_exact_preview(self):
        before, after = self.respond((200, {**self.preview, "unrecognized": TOKEN}),
                                     (201, {**self.preview, "state": "configured", "unrecognized": TOKEN}))
        self.assertEqual(self.cli(), 0)
        for connection in (before, after):
            method, route, _, headers = connection.request.call_args.args
            self.assertEqual((method, route), ("POST", "/api/headless/development-policy"))
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual([(call.args, call.kwargs) for call in self.connect.call_args_list],
                         [(('127.0.0.1', 8118), {"timeout": 15})] * 2)
        first, second = (json.loads(connection.request.call_args.args[2]) for connection in (before, after))
        self.assertEqual(first, {"path": self.project, "accounts": ["Trabalho", "Revisão"],
                                 "write_roots": ["Source", "Config"], "engine_actions": ["build", "test"]})
        self.assertEqual(second, {**first, "revision": REVISION, "confirm": True})
        self.assertNotIn(TOKEN, self.out.getvalue() + self.err.getvalue())
        self.assertIn("Política de desenvolvimento configurada", self.out.getvalue())
        self.assertIn("Revisão", self.out.getvalue())

    def test_cancel_discards_preview_without_posting_confirmation(self):
        self.respond((200, self.preview))
        self.confirm.return_value = "sair"
        self.assertEqual(self.cli(), 1)
        self.connect.assert_called_once()
        self.assertIn("cancelada", self.out.getvalue())

    def test_no_credential_when_service_is_unavailable(self):
        self.status.return_value = None
        self.assertEqual(self.cli(), 1)
        self.credentials.assert_not_called()
        self.connect.assert_not_called()

    def test_policy_port_requires_the_existing_storage_lock(self):
        with patch.object(run, "active", return_value=(False, None)):
            with self.assertRaisesRegex(ValueError, "detenha o armazenamento local"):
                SERVICE_PORT(self.root, 8118, require_claim=True)

    def test_detects_changed_port_after_confirmation(self):
        self.respond((200, self.preview))
        self.port.side_effect = [8118, 8118, 8119]
        self.assertEqual(self.cli(), 1)
        self.connect.assert_called_once()
        self.assertIn("a instância local mudou após a prévia", self.err.getvalue())

    def test_checks_tty_before_authentication_and_discovery(self):
        with self.assertRaises(SystemExit) as raised:
            self.cli(tty=False)
        self.assertEqual(raised.exception.code, 2)
        self.port.assert_not_called()
        self.credentials.assert_not_called()

    def test_refuses_response_with_additional_cost(self):
        self.respond((200, {**self.preview, "additional_budget_usd": 1}))
        self.assertEqual(self.cli(), 1)
        self.confirm.assert_not_called()
        self.assertIn("orçamento adicional diferente de zero", self.err.getvalue())

    def test_conflict_is_reported_once_without_echoing_http_body(self):
        self.respond((200, self.preview), (409, {"error": TOKEN}))
        self.assertEqual(self.cli(), 1)
        self.assertEqual(self.connect.call_count, 2)
        self.assertIn("HTTP 409", self.err.getvalue())
        self.assertNotIn(TOKEN, self.out.getvalue() + self.err.getvalue())

    def test_rejects_success_with_a_different_scope(self):
        self.respond((200, self.preview), (201, {**self.preview, "state": "configured", "write_roots": ["Content"]}))
        self.assertEqual(self.cli(), 1)
        self.assertIn("política diferente da prévia", self.err.getvalue())
        self.assertNotIn("Política de desenvolvimento configurada", self.out.getvalue())

    def test_owner_mode_and_optional_engine_actions(self):
        self.status.return_value["mode"] = "owner"
        preview = {**self.preview, "engine_actions": []}
        before, _ = self.respond((200, preview), (200, {**preview, "state": "configured"}))
        self.assertEqual(self.cli(["--development-policy", self.project, "--account", "Trabalho",
                                   "--account", "Revisão", "--write-root", "Source", "--write-root", "Config"]), 0)
        self.assertEqual(json.loads(before.request.call_args.args[2])["engine_actions"], [])


if __name__ == "__main__":
    unittest.main()
