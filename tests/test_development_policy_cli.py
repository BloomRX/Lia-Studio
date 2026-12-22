"""Exercise the owner's policy command with in-memory HTTP responses."""
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import run
from app.lia import agent_accounts, local_server


TOKEN = "a" * 43
VERIFIER = hashlib.sha256(TOKEN.encode("ascii")).hexdigest().encode("ascii")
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
        self.addCleanup(self.check_cli_output)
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

    def check_cli_output(self):
        self.assertFalse(TOKEN in self.out.getvalue() + self.err.getvalue(), "credencial na saída do CLI")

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
            self.assertTrue(headers["Authorization"] == f"Bearer {TOKEN}")
            connection.set_debuglevel.assert_called_once_with(0)
        self.assertEqual([(call.args, call.kwargs) for call in self.connect.call_args_list],
                         [(('127.0.0.1', 8118), {"timeout": 15})] * 2)
        first, second = (json.loads(connection.request.call_args.args[2]) for connection in (before, after))
        self.assertEqual(first, {"path": self.project, "accounts": ["Trabalho", "Revisão"],
                                 "write_roots": ["Source", "Config"], "engine_actions": ["build", "test"]})
        self.assertEqual(second, {**first, "revision": REVISION, "confirm": True})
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

    def test_bad_request_identifies_only_public_policy_reasons(self):
        errors = [
            "a pasta não contém um projeto reconhecido. Selecione a raiz de um repositório Git local ou um descritor de engine",
            "accounts: um nome não identifica uma conta única",
            "accounts: a conta informada não está cadastrada",
            "accounts: a conta precisa estar habilitada, autenticada e limitada à assinatura",
            "accounts: o executável oficial de um agente não foi localizado",
            "accounts: um executável autorizado está indisponível",
            "caminho de edição inválido; use arquivos relativos à raiz Git",
            "o escopo contém caminhos de edição sobrepostos",
            "nesta política, as operações de engine exigem projeto Unreal",
        ]
        for reason in errors:
            with self.subTest(reason=reason):
                self.respond((400, {"error": reason, "validation": {"action": TOKEN}}))
                self.assertEqual(self.cli(), 1)
                self.assertIn(f"HTTP 400: {reason}", self.err.getvalue())
        self.confirm.assert_not_called()

    def test_bad_request_ignores_arbitrary_or_invalid_bodies(self):
        private = "identidade@fixture.invalid"
        for raw in (b"{", b"[]", b'{"error":{}}', b"[" * 1500, b"x" * 65537,
                    json.dumps({"error": f"accounts: um nome não identifica uma conta única {self.project}",
                                "validation": {"reason": private, "action": TOKEN}}).encode()):
            connection, = self.respond((400, {}))
            response = connection.getresponse.return_value
            response.read.return_value = raw
            self.assertEqual(self.cli(), 1)
            response.read.assert_called_once_with(64 * 1024 + 1)
            self.assertIn("HTTP 400", self.err.getvalue())
            for value in (private, self.project, TOKEN):
                self.assertNotIn(value, self.err.getvalue() + self.out.getvalue())

    def test_rejects_credential_in_displayed_preview(self):
        self.respond((200, {**self.preview, "accounts": [{"name": TOKEN, "agent": "codex"}]}))
        self.assertEqual(self.cli(), 1)
        self.confirm.assert_not_called()
        self.assertIn("resposta inválida", self.err.getvalue())

    def test_credential_arguments_are_rejected_without_echo(self):
        with (patch.object(local_server, "owner_verifier", return_value=VERIFIER),
              patch.object(run.owner_guard, "_state", None)):
            for argv in (["--owner-token", TOKEN], ["--port", TOKEN], ["--account", TOKEN]):
                with self.assertRaises(SystemExit) as rejected:
                    self.cli(argv)
                self.assertEqual(rejected.exception.code, 2)
        self.port.assert_not_called()
        self.credentials.assert_not_called()
        self.connect.assert_not_called()

    def test_environment_credential_cannot_replace_private_prompt(self):
        self.credentials.side_effect = EOFError
        with patch.dict(os.environ, {"LIA_OWNER_TOKEN": TOKEN}):
            self.assertEqual(self.cli(), 1)
        self.credentials.assert_called_once()
        self.connect.assert_not_called()

    def test_fails_closed_when_getpass_cannot_hide_input(self):
        def warn_before_echo(_):
            warnings.warn(run.getpass.GetPassWarning(TOKEN))
            self.fail("getpass prosseguiu após o aviso de eco")

        self.credentials.side_effect = warn_before_echo
        self.assertEqual(self.cli(), 1)
        self.assertIn("sem eco", self.err.getvalue())
        self.connect.assert_not_called()

    def test_provisioning_sends_credential_only_to_private_terminal(self):
        for mode, operation in (("--init-owner", "enroll_owner"), ("--reset-owner", "reset_owner")):
            with self.subTest(mode=mode):
                tty = Terminal()
                with (patch.object(run, "_owner_console", return_value=nullcontext(tty)),
                      patch.object(run, operation, return_value=TOKEN) as provision):
                    self.assertEqual(self.cli([mode]), 0)
                    provision.assert_called_once()
                self.assertTrue(tty.getvalue() == TOKEN + "\n")

    def test_unavailable_private_terminal_stops_before_provisioning(self):
        with (patch.object(run, "_owner_console", side_effect=OSError),
              patch.object(run, "enroll_owner") as provision):
            self.assertEqual(self.cli(["--init-owner"]), 1)
        provision.assert_not_called()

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


class OwnerProcessEnvironment(unittest.TestCase):
    def setUp(self):
        self.root = Path("fixture-store").absolute()
        self.enterContext(patch.object(run.owner_guard, "_state", None))
        self.enterContext(patch.object(local_server, "owner_verifier", return_value=VERIFIER))
        self.enterContext(patch.dict(os.environ, {
            "LIA_OWNER_TOKEN": TOKEN,
            "LIA_OWNER_CREDENTIAL": "obsolete",
            "LIA_FIXTURE_KEEP": "preserved",
        }))

    def assert_clean_process(self, call):
        self.assertFalse(TOKEN in repr(call), "credencial no argv/env do processo filho")

    def test_bootstrap_refuses_aliased_credentials_before_launch(self):
        for mode in ("--ensure", "--coordinator"):
            for key in ("TEMP", "FIXTURE_ALIAS"):
                with (self.subTest(mode=mode, key=key), patch.dict(os.environ, {key: f"prefix{TOKEN}suffix"}),
                      patch.object(sys, "argv", ["run.py", mode]), redirect_stderr(io.StringIO()) as errors,
                      patch.object(run, "ensure") as ensure, patch.object(app, "server", create=True) as server):
                    self.assertNotEqual(run.main(), 0)
                    self.assertFalse(TOKEN in errors.getvalue())
                    ensure.assert_not_called()
                    server.run.assert_not_called()

    def test_bootstrap_environment_excludes_named_credentials(self):
        launcher = Mock()
        with (patch.object(run, "_service_port", return_value=8118),
              patch.object(run, "_instance", side_effect=[False, True]),
              patch.object(run.engine_process, "start", return_value=launcher) as start_job,
              patch.object(run.subprocess, "Popen", return_value=launcher) as start):
            self.assertEqual(run.ensure(8118)["state"], "ready")
        if os.name == "nt":
            call = start_job.call_args
            env = call.args[2]
            start.assert_not_called()
        else:
            call = start.call_args
            env = call.kwargs["env"]
            start_job.assert_not_called()
        self.assert_clean_process(call)
        self.assertNotIn("LIA_OWNER_CREDENTIAL", env)
        self.assertNotIn("LIA_FIXTURE_KEEP", env)
        self.assertEqual(os.environ["LIA_FIXTURE_KEEP"], "preserved")

    def test_agent_and_engine_processes_derive_clean_environments_at_startup(self):
        def start_server(**_):
            executable = self.root / "codex.exe"
            with patch.object(agent_accounts, "profile_path", return_value=self.root / "profile"):
                env = agent_accounts.profile_overrides(None, {"agent": "codex", "profile": "fixture"})
            self.assertEqual(env["CODEX_HOME"], str(self.root / "profile"))
            agent_accounts._capture([str(executable), "auth", "status"], self.root, env)
            run.engine_process.start(["engine-fixture"], self.root, run.engine_process.minimal_env())
            self.assertNotIn("LIA_OWNER_CREDENTIAL", os.environ)
            self.assertNotIn("LIA_FIXTURE_KEEP", os.environ)

        process = Mock()
        process.wait.return_value = {"exit_code": 0, "stdout": "", "stderr": ""}
        server = Mock()
        server.run.side_effect = start_server
        with (patch.object(sys, "argv", ["run.py", "--coordinator", "--port", "8118"]),
              patch.object(run.engine_process, "configure_headless_errors"),
              patch.object(app, "server", server, create=True),
              patch.object(run.engine_process, "start", return_value=process) as start_job,
              patch.object(agent_accounts.subprocess, "run") as start):
            self.assertEqual(run.main(), 0)
        server.run.assert_called_once()
        self.assertEqual(start_job.call_count + start.call_count, 2)
        for call in (*start_job.call_args_list, *start.call_args_list):
            self.assert_clean_process(call)


if __name__ == "__main__":
    unittest.main()
