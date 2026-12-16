import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import server
from app.lia import engine_process, hygiene_report


def sample(state="ok"):
    return {
        "v": 1, "ts": "2026-12-11T16:00:00Z", "host_ok": True, "estado": state,
        "modo": {"limpar": False, "dry_run": False},
        "recursos": {"ram_livre_gb": 6.25, "ram_uso_pct": 70, "cpu_pct": 12.5,
                     "vram_gb": None, "vram_motivo": "Contador indisponível",
                     "disco": [{"unidade": "C:", "livre_gb": 40}, {"unidade": "D:", "livre_gb": 19.5}]},
        "contagens": {"processos": 30, "processos_sem_consulta": 1, "candidatos_limpeza": 0},
        "acoes": [], "recuperado": {"processos": 0, "ram_mb": 0},
        "anomalias": [],
        "relatado_apenas": {"temporarios": [], "caches": [], "worktrees": []},
    }


class HygieneReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(hygiene_report._REPORT_ENV, None)
        self.enterContext(patch.object(hygiene_report, "_cached", None))
        self.enterContext(patch.object(hygiene_report, "_pending", None))
        if os.name == "nt":
            popen = subprocess.Popen

            def headless(*args, **kwargs):
                self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
                return popen(*args, **kwargs)

            self.enterContext(patch.object(subprocess, "Popen", side_effect=headless))

    def stub(self, output="", *, sleep=0, exit_code=0):
        script = self.root / "hub_stub.py"
        script.write_text(f"import sys, time\ntime.sleep({sleep!r})\n"
                          f"sys.stdout.buffer.write({output.encode('utf-8')!r})\n"
                          f"sys.exit({exit_code!r})\n", encoding="utf-8")
        return self.enterContext(patch.object(hygiene_report, "_hub_command",
                                            return_value=[sys.executable, "-I", "-B", str(script)]))

    def test_reads_ok_after_stdout_logs_and_projects_resources(self):
        self.stub("Log da consulta\n{}\n" + json.dumps(sample(), ensure_ascii=False) + "\nFim da consulta")
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "ok")
        self.assertIs(report["host_ok"], True)
        self.assertEqual(report["generated_at"], "2026-12-11T16:00:00+00:00")
        self.assertEqual(report["recursos"], {
            "ram_livre_gb": 6.25, "ram_uso_pct": 70, "cpu_pct": 12.5, "vram_gb": None,
            "vram_motivo": "Contador indisponível", "menor_disco_livre_gb": 19.5,
        })
        self.assertEqual(report["contagens"], sample()["contagens"])
        self.assertEqual(report["recuperado"], sample()["recuperado"])
        self.assertEqual(report["acoes"], [])
        self.assertEqual(report["anomalias_total"], 0)

    def test_exit_zero_accepts_attention(self):
        payload = sample("atencao")
        payload["anomalias"] = [{"codigo": "ram_livre_baixa", "severidade": "aviso",
                                 "qtd": 1, "resumo": "RAM física livre abaixo do limite"}]
        self.stub(json.dumps(payload))
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "attention")
        self.assertEqual(report["anomalias"], payload["anomalias"])

    def test_exit_one_preserves_alert(self):
        payload = sample("alerta")
        payload["acoes"] = [{"categoria": "descendente_orfao", "pid": 3456, "nome": "worker.exe",
                             "acao": "candidato", "justificativa": "Sem lançador",
                             "resultado": "observado", "recuperado_mb": 0}]
        self.stub(json.dumps(payload), exit_code=1)
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "alert")
        self.assertEqual(report["acoes"], [{
            "categoria": "descendente_orfao", "acao": "candidato", "resultado": "observado", "recuperado_mb": 0,
        }])

    def test_exit_two_with_valid_report_preserves_data_as_incomplete(self):
        payload = sample("alerta")
        payload["host_ok"] = False
        self.stub(json.dumps(payload), exit_code=2)
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "attention")
        self.assertIn("Coleta incompleta", report["reason"])
        self.assertIs(report["host_ok"], False)
        self.assertEqual(report["contagens"], payload["contagens"])

    def test_invalid_json(self):
        self.stub('Log\n{"estado":')
        self.assert_unavailable("inválido")

    def test_exit_two_without_json_is_unavailable(self):
        self.stub(exit_code=2)
        self.assert_unavailable("falhou")

    def test_exit_two_with_invalid_report_is_unavailable(self):
        payload = sample("atencao")
        payload["modo"]["limpar"] = 0
        self.stub(json.dumps(payload), exit_code=2)
        self.assert_unavailable("inválido")

    def test_unknown_version_is_unavailable(self):
        for version in (2, True, "1"):
            with self.subTest(version=version):
                report = hygiene_report._parse(json.dumps(sample() | {"v": version}).encode(), exit_code=0)
                self.assertEqual(report["status"], "unavailable")
                self.assertIn("Versão desconhecida", report["reason"])

    def test_invalid_types_are_omitted_without_discarding_valid_fields(self):
        payload = sample()
        payload.update(host_ok=1, ts="2026-12-11", acoes=["encerrar"], extra="ignorar")
        payload["recursos"].update(cpu_pct=101, ram_livre_gb=True, vram_gb=-1,
                                   disco=[{"unidade": "Z:", "livre_gb": -1}])
        payload["contagens"].update(processos=True, negativo=-1, texto="3", inteiro=3)
        payload["anomalias"] = [{"codigo": "ram_livre_baixa", "severidade": "urgente",
                                 "qtd": 0, "resumo": 17}]
        self.stub(json.dumps(payload))
        report = hygiene_report.get_report()
        self.assertEqual(report["status"], "ok")
        self.assertTrue({"generated_at", "host_ok", "extra"}.isdisjoint(report))
        self.assertEqual(report["recursos"], {
            "ram_uso_pct": 70, "vram_motivo": "Contador indisponível", "menor_disco_livre_gb": None,
        })
        self.assertEqual(report["contagens"], {"processos_sem_consulta": 1, "candidatos_limpeza": 0, "inteiro": 3})
        self.assertEqual(report["anomalias"], [{"codigo": "ram_livre_baixa"}])
        self.assertEqual(report["acoes"], [])

    def test_timeout(self):
        command = self.stub(json.dumps(sample()), sleep=1)
        with patch.object(hygiene_report, "_TIMEOUT", .1):
            self.assert_unavailable("excedeu")
            active = hygiene_report._pending
            try:
                self.assertTrue(active.is_alive())
                hygiene_report._cached = None
                self.assert_unavailable("excedeu")
                self.assertEqual(command.call_count, 1)
            finally:
                active.join(5)
            self.assertFalse(active.is_alive())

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

    def test_module_fallback_sets_only_discovered_source_in_pythonpath(self):
        hub = self.root / "Hub checkout"
        self.enterContext(patch.dict(os.environ, {"LIA_AGENTHUB_ROOT": str(hub)}))
        package = hub / "src" / "lia_agenthub"
        package.mkdir(parents=True)
        (package / "__main__.py").write_text("print(" + repr(json.dumps(sample())) + ")", encoding="utf-8")
        self.enterContext(patch.object(engine_process, "build_env", return_value=engine_process.build_env() | {"PATH": ""}))
        resolver = (patch.object(engine_process, "path_executable", return_value=None) if os.name == "nt" else
                    patch.object(hygiene_report.shutil, "which", return_value=None))
        with resolver, patch.object(hygiene_report.PathFinder, "find_spec", return_value=None):
            self.assertEqual(hygiene_report.get_report()["status"], "ok")

    def test_reads_configured_file_and_sanitizes_every_display_field(self):
        source = self.root / "relatorio.json"
        private = r"C:\Fixtures\Nome Privado\Dados\arquivo.txt"
        payload = sample()
        payload["contagens"][private] = 4
        payload["recursos"]["vram_motivo"] = f"Contador em {private}"
        payload["anomalias"] = [
            {"codigo": f"codigo_{index}", "qtd": 1, "severidade": "info", "resumo": detail}
            for index, detail in enumerate([private, "Avisar dev@example.com", "git status", "util.exe listar",
                                            "Verificado\ud800 " * 100, "Sexta anomalia"])
        ]
        payload["acoes"] = [{"categoria": "descendente_orfao", "pid": 3456, "nome": private,
                             "acao": "encerrar", "justificativa": "git status", "resultado": "encerrado",
                             "recuperado_mb": 512}]
        payload["relatado_apenas"]["worktrees"] = [{"caminho": private, "idade_dias": 42, "alteracoes": 1}]
        source.write_text(json.dumps(payload), encoding="utf-8-sig")
        os.environ[hygiene_report._REPORT_ENV] = str(source)
        with patch.object(hygiene_report, "_collect") as launch:
            report = hygiene_report.get_report()
        launch.assert_not_called()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["recursos"]["vram_motivo"], "")
        self.assertEqual(report["anomalias_total"], 6)
        self.assertEqual(len(report["anomalias"]), 5)
        self.assertEqual([row["resumo"] for row in report["anomalias"][:4]], [""] * 4)
        self.assertEqual(len(report["anomalias"][4]["resumo"]), 160)
        self.assertEqual(report["relatado_apenas"]["worktrees"], [{"idade_dias": 42, "alteracoes": 1}])
        for value in ("Nome Privado", "dev@example.com", "git status", "util.exe listar", "3456"):
            self.assertNotIn(value, str(report))

    def test_cache_expires_after_sixty_seconds_and_does_not_share_mutable_data(self):
        command = self.stub(json.dumps(sample()))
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
        source.write_text(json.dumps(sample()), encoding="utf-8")
        os.environ[hygiene_report._REPORT_ENV] = str(source)
        handler = Mock(path="/api/supervision/hygiene", command="GET", _body={},
                       client_address=("127.0.0.1", 1234))
        handler.server.server_address = ("127.0.0.1", 4321)
        report, status = server.Handler._dispatch_api(handler)
        self.assertEqual(status, 200)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["recursos"]["menor_disco_livre_gb"], 19.5)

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


if __name__ == "__main__":
    unittest.main()
