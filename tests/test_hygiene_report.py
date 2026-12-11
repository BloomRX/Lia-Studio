import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from app import server
from app.lia import engine_process, hygiene_report


class HygieneReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(hygiene_report._REPORT_ENV, None)
        self.enterContext(patch.object(hygiene_report, "_cached", None))
        if os.name == "nt":
            launcher = engine_process.windows_process_launch
            create_suspended = launcher.create_suspended

            def headless(*args, **kwargs):
                self.assertEqual(kwargs["window"], subprocess.CREATE_NO_WINDOW)
                self.assertTrue(kwargs["job"])
                return create_suspended(*args, **kwargs)

            self.enterContext(patch.object(launcher, "create_suspended", side_effect=headless))

    def stub(self, output="", *, sleep=0, exit_code=0):
        script = self.root / "hub_stub.py"
        script.write_text(f"import sys, time\ntime.sleep({sleep!r})\n"
                          f"sys.stdout.buffer.write({output.encode('utf-8')!r})\n"
                          f"sys.exit({exit_code!r})\n", encoding="utf-8")
        return self.enterContext(patch.object(hygiene_report, "_hub_command",
                                            return_value=[sys.executable, "-I", "-B", str(script)]))

    def test_reads_json_after_stdout_logs_and_projects_known_fields(self):
        payload = {
            "status": "warning", "generated_at": "2026-12-11T16:00:00Z",
            "counts": {"orphan_consoles": 2, "negative": -1, "boolean": True, "string": "3"},
            "findings": [{"kind": "orphan_consoles", "count": 2, "detail": "Detectados localmente",
                          "raw": "ignored"}],
            "actions": ["Revisar consoles", {"action": "Revisar temporários", "result": "Sugerida"}],
            "secret": "ignored",
        }
        self.stub("Log da consulta\n" + json.dumps(payload, indent=2) + "\nFim da consulta")
        self.assertEqual(hygiene_report.get_report(), {
            "status": "attention", "generated_at": "2026-12-11T16:00:00+00:00",
            "counts": {"orphan_consoles": 2},
            "findings": [{"kind": "orphan_consoles", "count": 2, "detail": "Detectados localmente"}],
            "actions": [{"action": "Revisar consoles", "result": ""},
                        {"action": "Revisar temporários", "result": "Sugerida"}],
        })

    def test_provisional_hub_contract_treats_exit_one_as_attention(self):
        self.stub(json.dumps({
            "estado": "alerta", "ts": "2026-12-11T16:00:00+00:00", "host_ok": True,
            "contagens": {"descendente_orfao": 1},
            "anomalias": [{"codigo": "descendente_orfao", "qtd": 1, "resumo": "Sem lançador"}],
            "acoes": [{"acao": "candidato", "resultado": "observado", "pid": 3456}],
        }), exit_code=1)
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "attention")
        self.assertEqual(report["generated_at"], "2026-12-11T16:00:00+00:00")
        self.assertEqual(report["counts"], {"descendente_orfao": 1})
        self.assertEqual(report["findings"], [{"kind": "descendente_orfao", "count": 1, "detail": "Sem lançador"}])
        self.assertEqual(report["actions"], [{"action": "candidato", "result": "observado"}])

    def test_invalid_json(self):
        self.stub('Log\n{"status":')
        self.assert_unavailable("inválido")

    def test_nonzero_exit_with_valid_json_is_a_failure(self):
        self.stub('{"status":"ok"}', exit_code=2)
        self.assert_unavailable("falhou")

    def test_timeout(self):
        self.stub('{"status":"ok"}', sleep=10)
        with patch.object(hygiene_report, "_TIMEOUT", .5):
            self.assert_unavailable("excedeu")

    def test_missing_executable(self):
        name = "hub-ausente.exe" if os.name == "nt" else "hub-ausente"
        with patch.object(hygiene_report, "_hub_command", return_value=[str(self.root / name)]):
            self.assert_unavailable("indisponível")

    def test_command_discovery_selects_only_read_only_hub_arguments(self):
        executable = self.root / ("lia-agenthub.exe" if os.name == "nt" else "lia-agenthub")
        resolver = patch.object(engine_process, "path_executable", return_value=executable) if os.name == "nt" else (
            patch.object(hygiene_report.shutil, "which", return_value=str(executable))
        )
        with resolver:
            self.assertEqual(hygiene_report._hub_command({}),
                             [str(executable), "higiene", "--once", "--json"])

    def test_reads_configured_file_and_sanitizes_text(self):
        source = self.root / "relatorio.json"
        private = r"C:\Users\Nome Privado\AppData\arquivo.txt"
        source.write_text(json.dumps({
            "estado": " OK ", "gerado_em": "2026-12-11T12:00:00-03:00",
            "contagens": {private: 4, "temporarios_descartaveis": 0},
            "achados": [{"tipo": "temporarios_descartaveis", "contagem": 0, "detalhe": f"No local {private}"}],
            "acoes": [f"Revisar {private}", "Avisar dev@example.com", "git status", "util.exe listar",
                      {"action": "Revisar localmente\ud800", "result": " ".join(["Verificado"] * 100)}],
        }), encoding="utf-8-sig")
        os.environ[hygiene_report._REPORT_ENV] = str(source)
        with patch.object(engine_process, "run_command") as launch:
            report = hygiene_report.get_report()
        launch.assert_not_called()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["generated_at"], "2026-12-11T12:00:00-03:00")
        self.assertEqual(report["counts"], {"temporarios_descartaveis": 0})
        self.assertEqual(report["findings"], [{"kind": "temporarios_descartaveis", "count": 0, "detail": ""}])
        self.assertEqual(len(report["actions"]), 1)
        self.assertEqual(report["actions"][0]["action"], "Revisar localmente")
        self.assertEqual(len(report["actions"][0]["result"]), 160)
        self.assertNotIn("Nome Privado", str(report))

    def test_cache_expires_after_sixty_seconds_and_does_not_share_mutable_data(self):
        command = self.stub('{"status":"ok"}')
        with patch.object(hygiene_report, "time") as clock:
            clock.monotonic.return_value = 100
            hygiene_report.get_report()["status"] = "changed"
            clock.monotonic.return_value = 159.99
            self.assertEqual(hygiene_report.get_report()["status"], "ok")
            self.assertEqual(command.call_count, 1)
            clock.monotonic.return_value = 160
            self.assertEqual(hygiene_report.get_report()["status"], "ok")
            self.assertEqual(command.call_count, 2)

    def test_route_get_is_read_only_and_requires_both_ends_on_loopback(self):
        source = self.root / "relatorio.json"
        source.write_text('{"estado":"indisponivel"}', encoding="utf-8")
        os.environ[hygiene_report._REPORT_ENV] = str(source)
        handler = Mock(path="/api/supervision/hygiene", command="GET", _body={},
                       client_address=("127.0.0.1", 1234))
        handler.server.server_address = ("127.0.0.1", 4321)
        report, status = server.Handler._dispatch_api(handler)
        self.assertEqual(status, 200)
        self.assertEqual(report["status"], "unavailable")

        with patch.object(hygiene_report, "get_report") as read:
            handler.command = "POST"
            self.assertIsNone(server.Handler._dispatch_api(handler))
            handler.command = "GET"
            handler.client_address = ("192.0.2.1", 1234)
            self.assertEqual(server.Handler._dispatch_api(handler)[1], 403)
            handler.client_address = ("127.0.0.1", 1234)
            handler.server.server_address = ("0.0.0.0", 4321)
            self.assertEqual(server.Handler._dispatch_api(handler)[1], 403)
        read.assert_not_called()

    def assert_unavailable(self, reason):
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "unavailable")
        self.assertIn(reason, report["reason"])
