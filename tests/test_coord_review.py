"""Testes permanentes da revisao independente (fases A e B). Cada teste mata um mutante
sobrevivente da suite original; ver docs/COORDENACAO-DETERMINISTICA-EVIDENCIAS.md."""
import datetime as dt
import json
import os
import unittest
from unittest.mock import patch

from app.lia.coord import alethe, dispatcher as d, ledger, planning
from tests import test_coord_b as b
from tests import test_coord_alethe as harness
from tests.test_coord import HEALTHY, NOW


class ReviewTest(b.PhaseB):
    def calls(self):
        p = self.root / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def attempts(self, name):
        return json.loads(self.cli("status"))["tasks"][name]["attempts"]

    def test_x1_shadow_never_dispatches(self):
        self.add("A")
        self.query("shadow", apply=True)
        self.query("shadow", apply=True)
        self.assertEqual(self.attempts("A"), 0)
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)
        self.assertEqual(self.attempts("A"), 0)
        self.assertEqual(self.calls(), [])
        self.assertNotIn(d.NEW, self.tasks)
        self.assertTrue(self.old["enabled"])

    def test_x2_activate_refused_with_legacy_live(self):
        self.observe()
        for upd in (dict(enabled=True, state=3, instances=0), dict(enabled=False, state=1, instances=1),
                    dict(enabled=False, state=4, instances=0)):
            self.old.update(upd)
            with self.assertRaises(PermissionError):
                self.query("activate", apply=True)
            self.assertNotIn(d.NEW, self.tasks)
            lease = json.loads((self.directory / d.FILE).read_text())
            self.assertEqual(lease["owner"], d.OLD)

    def test_x3_two_dispatchers_never(self):
        self.activate()
        self.add("B")
        n = len(self.calls())
        for upd in (dict(enabled=True, state=3), dict(enabled=False, state=1, instances=1)):
            self.old.update(upd)
            with self.assertRaises(PermissionError):
                self.query("admit", apply=True)
            self.old.update(enabled=False, state=1, instances=0)
        self.assertEqual(len(self.calls()), n)
        self.tasks[d.NEW]["enabled"] = False
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)
        self.tasks[d.NEW]["enabled"] = True
        self.assertEqual(self.query("admit", apply=True)["dispatched"], ["B"])

    def test_x4_rollback(self):
        self.activate()
        self.assertEqual(self.query("rollback", apply=True), {"owner": d.OLD})
        self.assertTrue(self.old["enabled"])
        self.assertFalse(self.tasks[d.NEW]["enabled"])
        self.assertFalse((self.directory / d.FILE).exists())
        self.add("B")
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)
        # reconcile still allowed, never dispatches
        self.assertEqual(self.query("tick", apply=True)["dispatched"], [])
        self.assertEqual(self.attempts("B"), 0)
        # reativar depois de rollback exige nova sombra
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)

    def test_x6_quota_unknown_never_invented(self):
        self.profiles("P1")
        self.add("A", profiles=["P1"])
        self.assertEqual(self.query()["dispatch"], {"A": "P1"})
        # sem cache
        os.remove(self.directory / "coord-quota.json")
        r = self.query()
        self.assertEqual(r["dispatch"], {})
        self.assertIn("franquia_desconhecida", r["waiting"]["A"])
        # vencida
        self.refresh()
        self.now += dt.timedelta(minutes=11)
        self.assertEqual(self.query()["dispatch"], {})
        self.now = NOW
        # observacao futura
        self.telemetry["P1"]["observed_at"] = (NOW + dt.timedelta(minutes=5)).isoformat()
        out = self.refresh()
        self.assertEqual(out["status"]["P1"], "desconhecida")
        self.assertEqual(self.query()["dispatch"], {})

    def test_x7_restart_via_full_path_no_dup(self):
        self.activate()
        self.add("B")
        with patch.object(ledger, "record", side_effect=OSError("queda")):
            with self.assertRaises(OSError):
                self.query("admit", apply=True)
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.assertEqual(self.attempts("B"), 1)
        self.assertEqual(self.calls().count("0"), 2)  # A (observe) + B

    def test_x8_unauthorized_never(self):
        self.activate()
        self.add("U", authorized=False)
        for _ in range(3):
            self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.assertEqual(self.attempts("U"), 0)

    def test_x9_ram_low_blocks_new_only(self):
        self.activate()
        self.add("B")
        self.sample = dict(HEALTHY, ram_mib=2900)
        r = self.query("admit", apply=True)
        self.assertEqual(r["dispatched"], [])
        self.assertEqual(r["waiting"]["B"], "recursos")
        self.sample = dict(HEALTHY, ram_mib=None)
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.sample = dict(HEALTHY, cpu_percent=99)
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.sample = dict(HEALTHY, disk_mib=100)
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.sample = HEALTHY
        self.assertEqual(self.query("admit", apply=True)["dispatched"], ["B"])

    def test_x10_digest_zero_model(self):
        self.add("H")
        self.cli("block", "H")
        self.add("F", code=7)
        self.query("shadow", apply=True)
        a = self.query("digest", apply=True)
        self.assertTrue(a["items"])
        self.assertEqual(self.query("digest", apply=True)["items"], [])
        self.assertEqual(self.query("ledger")["model_calls"], 0)


    # ---- testes de mutantes sobreviventes (prefixo test_x para o runner)
    def test_x12_reserve_last_resort(self):
        for reserve_used in (5,):
            with self.subTest(reserve_used=reserve_used):
                self.profiles("P1", "reserva")
                self.telemetry["reserva"]["result"]["rateLimits"]["primary"]["usedPercent"] = reserve_used
                self.telemetry["reserva"]["result"]["rateLimits"]["secondary"]["usedPercent"] = reserve_used
                self.refresh()
                self.add("A" + str(reserve_used), profiles=["reserva", "P1"])
                self.assertEqual(self.query()["dispatch"], {"A" + str(reserve_used): "P1"})

    def test_x13_backoff(self):
        self.profiles("P1")
        self.add("A", profiles=["P1"])
        opaque = "codex-" + self.api.profile_key(self.root / "P1")[:16]
        qf = self.directory / "queue.json"
        data = json.loads(qf.read_text())
        data["quota_backoff"] = {opaque: {"until": (NOW + dt.timedelta(hours=1)).isoformat()}}
        qf.write_text(json.dumps(data))
        self.assertEqual(self.query()["dispatch"], {})
        self.assertIn("backoff", self.query()["waiting"]["A"])
        data["quota_backoff"] = {opaque: {"until": (NOW - dt.timedelta(hours=1)).isoformat()}}
        qf.write_text(json.dumps(data))
        self.assertEqual(self.query()["dispatch"], {"A": "P1"})

    def test_x26_activate_refused_when_sequence_moved(self):
        self.add("C", authorized=False)
        self.observe()
        self.cli("block", "C")  # evento novo na fila depois da sombra, politica e allowlist intactas
        self.old.update(enabled=False, state=1)
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)

    def test_x24_shadow_gap(self):
        self.observe()
        self.old["last"] += 20 * 60 * 10**7
        r = self.query("shadow", apply=True)
        self.assertTrue(r["gap"])
        self.assertTrue(r["divergent"])

    def test_x28_lease_marker(self):
        self.activate()
        self.add("B")
        lf = self.directory / d.FILE
        lease = json.loads(lf.read_text())
        lease["marker"] = "outro"
        lf.write_text(json.dumps(lease))
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)

    def test_x0_attempts_exhausted(self):
        from tests.test_coord import task
        t = {"A": task("A", state="interrupted", attempts=2, max_attempts=2)}
        self.assertEqual(planning.graph(t, {})[1]["A"], "tentativas_esgotadas")

    def test_x23_digest_exhausted(self):
        from tests.test_coord import task
        from app.lia.coord import history
        t = {"A": task("A", state="interrupted", attempts=2, max_attempts=2)}
        self.assertEqual(history.digest(t, {}, [])[0]["items"][0]["kind"], "falha")

    def test_x30_gate_must_be_isolated_python(self):
        import sys
        self.gates["gates"]["raw"] = {"argv": [sys.executable, "-B", str(self.worker), "0"],
                                      "cwd": str(self.root), "heavy": False, "timeout_seconds": 8}
        self.config["tasks"]["R"] = {"gate": "raw"}
        self.save()
        self.cli("add-gate", "R", "--gate", "raw", "--authorized")
        self.assertEqual(self.query()["dispatch"], {})
        self.assertEqual(self.query()["waiting"]["R"], "gate_sem_aprovacao_valida")

    def test_x31_heavy_lock_divergence(self):
        self.add("A")
        self.assertEqual(self.query()["dispatch"], {"A": None})
        qf = self.directory / "queue.json"
        data = json.loads(qf.read_text())
        data["heavy_lock"] = str(self.root / "outro.lock")
        qf.write_text(json.dumps(data))
        r = self.query()
        self.assertEqual(r["dispatch"], {})
        self.assertEqual(r["waiting"]["A"], "lock_divergente")

    def test_x32_account_map_change_between_plan_and_start(self):
        # Troca de rotulos entre plano e partida: ambas as contas continuam validas,
        # so a comparacao mapping != initial_labels impede o despacho.
        self.activate()
        self.profiles("P1", "P2")
        self.add("B", profiles=["P1"])
        real = planning.plan

        def plan_then_swap(*args, **kwargs):
            out = real(*args, **kwargs)
            swapped = {"P1": str(self.root / "P2"), "P2": str(self.root / "P1")}
            (self.directory / "accounts.json").write_text(json.dumps(swapped), encoding="utf-8")
            return out

        with patch.object(planning, "plan", plan_then_swap):
            r = self.query("admit", apply=True)
        self.assertEqual(r["dispatched"], [])
        self.assertEqual(r["waiting"]["B"], "mapa_alterado")
        self.assertEqual(self.attempts("B"), 0)

    def test_x33_generate_rejects_end_after_now(self):
        # Resultado com instante de termino no futuro nao vira leitura de franquia.
        from types import SimpleNamespace
        from app.lia.coord import telemetry
        self.profiles("P1")
        opaque = "codex-" + self.api.profile_key(self.root / "P1")[:16]
        window = {"remaining_percent": 60, "resets_at": (NOW + dt.timedelta(hours=3)).isoformat()}
        quota = {"5h": window, "week": window}
        history_rows = [
            {"event": "dispatch", "profile": opaque, "attempt_id": "t1",
             "at": (NOW - dt.timedelta(minutes=1)).isoformat()},
            {"event": "result", "profile": opaque, "attempt_id": "t1", "result": {"code": 0},
             "quota_after": quota, "at": (NOW + dt.timedelta(hours=1)).isoformat()}]
        fake = SimpleNamespace(directory=self.directory, tasks={"T": {"history": history_rows}})
        _, status = telemetry.generate(self.api, fake, self.config, NOW)
        self.assertEqual(status["P1"], "desconhecida")
        # controle: o mesmo evento com termino no passado e aceito
        history_rows[1]["at"] = (NOW - dt.timedelta(seconds=30)).isoformat()
        _, status = telemetry.generate(self.api, fake, self.config, NOW)
        self.assertEqual(status["P1"], "observada")

    def test_x34_gate_argv_requires_dash_I_dash_B(self):
        import sys
        # argv[3] e o script absoluto (a checagem de caminho passa); so o par -I -B
        # em argv[1:3] difere. Sem o teste, a condicao -I -B ficaria redundante.
        for n, flags in enumerate((["-B", "-B"], ["-I", "-I"], ["-B", "-I"], ["-X", "-B"])):
            with self.subTest(flags=flags):
                gate_id, name = "iso%d" % n, "R%d" % n
                self.gates["gates"][gate_id] = {
                    "argv": [sys.executable, *flags, str(self.worker), "0"],
                    "cwd": str(self.root), "heavy": False, "timeout_seconds": 8}
                self.config["tasks"][name] = {"gate": gate_id}
                self.save()
                self.cli("add-gate", name, "--gate", gate_id, "--authorized")
                r = self.query()
                self.assertNotIn(name, r["dispatch"])
                self.assertEqual(r["waiting"][name], "gate_sem_aprovacao_valida")

    def test_x35_worker_context_refused(self):
        # Guarda is_worker() de execute: com o marcador de worker, nenhum comando que
        # grava e recusado e nenhuma tentativa e feita. Sem depender de variavel opt-in.
        self.activate()
        self.add("B")
        n = len(self.calls())
        with patch.object(alethe, "is_worker", return_value=True):
            for command in ("admit", "tick", "shadow", "activate", "rollback"):
                with self.subTest(command=command), self.assertRaises(PermissionError):
                    self.query(command, apply=True)
        self.assertEqual(self.attempts("B"), 0)
        self.assertEqual(len(self.calls()), n)

    # Mutantes equivalentes ou de baixo risco, sem teste (justificativa, ver
    # docs/COORDENACAO-DETERMINISTICA-EVIDENCIAS.md, secao "Revisao independente"):
    # - ledger.record sem os.fsync: durabilidade so se prova com queda real do sistema.
    # - resources.decision sem commit_mib na lista de obrigatorios: a chave ausente vira
    #   TypeError mais adiante (nunca admissao), logo o resultado observavel e o mesmo.
    # - _tick.revalidate sem 'authorized is not True': o plano ja exclui tarefas nao
    #   autorizadas e a fila esta sob queue_lock entre plano e partida, a checagem e
    #   redundante (defesa em profundidade). Ver test_x8 para o comportamento externo.

if __name__ == "__main__":
    unittest.main()
