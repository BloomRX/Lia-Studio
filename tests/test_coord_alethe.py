"""Harness opt-in do Alethe 68ab9d7. Toda fila nasce num TEMP exclusivo."""
from contextlib import redirect_stdout, redirect_stderr
import datetime as dt
from io import StringIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.lia import agent_cli, agent_runtime, codex_transport, headless
from app.lia.coord import alethe, dispatcher, history, ledger, planning, telemetry
from app.lia.coord.__main__ import main
from tests.test_coord import HEALTHY, NOW, profile

SCRIPT = os.environ.get("ALETHE_QUEUE_PY")
WORKER = """import pathlib, sys, time
assert not sys.stdin.read()
time.sleep(0.05)
with pathlib.Path('calls').open('a') as stream:
    print(sys.argv[1], file=stream)
print('PRIVATE')
sys.exit(int(sys.argv[1]))
"""


def forbidden(*args, **kwargs):
    raise AssertionError("processo, leitura de sessão ou inferência não autorizada")


@unittest.skipUnless(SCRIPT and os.name == "nt", "informe ALETHE_QUEUE_PY no Windows")
class AletheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = alethe.load(Path(SCRIPT))

    def setUp(self):
        parent = Path(tempfile.gettempdir()).resolve()
        self.assertFalse(parent.is_relative_to(Path(__file__).resolve().parents[1]))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent)))
        self.directory = self.root / "queue"
        self.allowlist = self.root / "gates.json"
        self.path = self.root / "policy.json"
        self.worker = self.root / "worker.py"
        self.worker.write_text(WORKER, encoding="utf-8")
        self.now = NOW
        self.config = {"version": 1, "tasks": {}, "profiles": {}}
        self.gates = {"version": 1, "gates": {}}
        self.sample = HEALTHY
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.enterContext(patch.object(self.api, "gate_revision", return_value=("a" * 40, False)))
        self.enterContext(patch.object(self.api, "available_memory_mib", return_value=8192))
        for owner, name in ((subprocess, "Popen"), (socket, "create_connection"),
                            (agent_runtime, "run"), (agent_runtime, "_run"), (agent_cli, "run_bounded"),
                            (codex_transport, "start"), (headless, "delegate"), (self.api, "detach"),
                            (self.api, "latest_windows"), (self.api, "session_context"),
                            (self.api.alethe, "start_process"), (self.api.Queue, "dispatch")):
            self.enterContext(patch.object(owner, name, forbidden))
        create = self.api.create_windows_gate_process

        def only_fixture(job, argv, cwd, output):
            self.assertEqual(cwd, self.root)
            self.assertEqual(argv[:4], [str(Path(sys.executable).resolve()), "-I", "-B", str(self.worker)])
            self.assertIn(argv[4:], [["0"], ["7"]])
            self.assertEqual(self.worker.read_text(encoding="utf-8"), WORKER)
            return create(job, argv, cwd, output)

        self.enterContext(patch.object(self.api, "create_windows_gate_process", only_fixture))
        self.save()
        self.cli("status")

    def save(self):
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.allowlist.write_text(json.dumps(self.gates), encoding="utf-8")

    def cli(self, *args):
        argv = [SCRIPT, "--dir", str(self.directory), "--gate-allowlist", str(self.allowlist), *args]
        out, err = StringIO(), StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(self.api.main(), 0, err.getvalue())
        return out.getvalue()

    def add(self, name, *deps, code=0, authorized=True, **rule):
        gate_id = "check" + str(code)
        self.gates["gates"][gate_id] = {
            "argv": [sys.executable, "-I", "-B", str(self.worker), str(code)],
            "cwd": str(self.root), "heavy": False, "timeout_seconds": 8}
        self.config["tasks"][name] = {"gate": gate_id, **rule}
        self.save()
        if os.environ.get(self.api.alethe.WORKER_ENV_FLAG):
            # Fixture da API como em test_queue.py. A CLI operacional continua recusando workers.
            with self.api.queue_lock(self.directory, timeout=5):
                self.api.Queue(self.directory).add_gate(name, gate_id, self.allowlist, deps, authorized)
        else:
            options = [arg for dep in deps for arg in ("--depends-on", dep)]
            self.cli("add-gate", name, "--gate", gate_id, *options, *(["--authorized"] if authorized else []))

    def query(self, command="plan", **kwargs):
        return alethe.execute(self.api, self.directory, command, path=self.path, allowlist=self.allowlist,
                              sample=lambda _: self.sample, clock=lambda: self.now, **kwargs)

    def tick(self):
        # Exercita a unidade sob lock com relógio e processos controlados, sem agendar a CLI.
        with self.api.queue_lock(self.directory, timeout=5), patch.object(dispatcher, "guard"):
            return alethe._tick(self.api, self.directory, self.path, self.allowlist,
                                lambda _: self.sample, lambda: self.now)

    def profiles(self, *names):
        labels = {name: str(self.root / name) for name in names if name != "reserva"}
        (self.directory / "accounts.json").write_text(json.dumps(labels), encoding="utf-8")
        if "reserva" in names:
            self.config["reserve_home"] = str(self.root / "reserve")
        self.config["profiles"] = {name: {"allowed": True, "billing": "subscription", "credits": False}
                                   for name in names}
        self.save()
        self.telemetry = {}
        for name in names:
            home = Path(labels.get(name, self.config.get("reserve_home")))
            self.telemetry[name] = {
                "profile": "codex-" + self.api.profile_key(home)[:16], "observed_at": NOW.isoformat(),
                "result": {"rateLimits": {
                    key: {"windowDurationMins": minutes, "usedPercent": 40,
                          "resetsAt": int((NOW + dt.timedelta(minutes=minutes)).timestamp())}
                    for key, minutes in [("primary", 300), ("secondary", 10080)]}}}
        self.refresh()

    def refresh(self):
        source = self.root / "telemetry.json"
        source.write_text(json.dumps(self.telemetry), encoding="utf-8")
        return self.query("quota", source=source, apply=True)

    def test_block_three_independent_then_release_and_review(self):
        self.add("H")
        self.add("D", "H", review=True)
        for name in "ABC":
            self.add(name)
        self.cli("block", "H")
        self.assertEqual(self.query()["available"], list("ABC"))
        self.assertEqual(self.query("digest", apply=True)["items"][0]["kind"], "bloqueio_humano")
        self.assertEqual(self.query("digest", apply=True)["items"], [])
        for name in "ABC":
            self.assertEqual(self.tick()["dispatched"], [name])
        self.cli("unblock", "H")
        self.assertEqual(self.tick()["dispatched"], ["H"])
        self.assertEqual(self.query()["available"], ["D"])
        self.assertEqual(self.tick()["dispatched"], ["D"])
        self.assertEqual(self.query("digest", apply=True)["items"][0]["kind"], "revisao_pronta")
        self.assertEqual(self.query("digest", apply=True)["items"], [])

    def test_restart_after_dispatch_before_ledger_preserves_exit_and_key(self):
        self.add("A", code=7, key="same")
        self.add("B", code=7, key="same")
        self.add("D", "A")
        with patch.object(ledger, "record", side_effect=OSError("queda simulada")):
            with self.assertRaises(OSError):
                self.tick()
        self.assertEqual(self.tick()["dispatched"], [])
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["7"])
        self.assertEqual(json.loads(self.cli("status"))["tasks"]["A"]["attempts"], 1)
        report = self.query("report")
        self.assertEqual(report["attempts"][0]["exit_code"], 7)
        self.assertGreater(report["attempts"][0]["seconds"], 0)
        self.assertEqual(report["totals"]["failures"], 1)
        self.assertIsNone(report["totals"]["tokens"])
        self.assertEqual(self.query("digest")["items"][0]["kind"], "falha")
        self.assertNotIn("PRIVATE", history.markdown(report))
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertTrue(self.cli("report"))

    def test_dry_run_worker_guard_and_missing_authorization(self):
        self.add("pending", authorized=False)
        self.add("ok")
        argv = ["admit", "--queue-py", SCRIPT, "--dir", str(self.directory),
                "--gate-allowlist", str(self.allowlist), "--policy", str(self.path)]
        out = StringIO()
        with (redirect_stdout(out), patch.object(alethe.resources.host, "status", return_value={
                "memory_available_bytes": 8192 * 1024**2, "memory_startup_reserved_bytes": 0,
                "cpu_busy_percent": 0})):
            self.assertEqual(main(argv), 0)
        self.assertTrue(json.loads(out.getvalue())["dry_run"])
        self.assertFalse((self.directory / ledger.FILE).exists())
        if os.environ.get(self.api.alethe.WORKER_ENV_FLAG):
            with redirect_stderr(StringIO()):
                self.assertEqual(main([*argv, "--apply"]), 2)
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(self.tick()["dispatched"], ["ok"])
        self.assertEqual(self.query()["waiting"]["pending"], "sem_autorizacao")

    def test_idle_once_elapsed_then_resource_recovery(self):
        self.add("A")
        self.sample = dict(HEALTHY, ram_mib=3000)
        first = self.tick()
        self.assertEqual(first["notification"], "sem trabalho autorizado: aguardando A")
        self.now += dt.timedelta(seconds=32)
        self.assertIsNone(self.tick()["notification"])
        self.assertFalse((self.root / "calls").exists())
        self.sample = HEALTHY
        self.assertEqual(self.tick()["dispatched"], ["A"])
        last = self.query("ledger")
        self.assertEqual(last["idle_seconds"], 32)
        self.assertEqual(last["model_calls"], 0)
        self.assertEqual(last["after"]["calls_avoided"], 3)
        self.assertEqual(last["after"]["attempts"], 1)
        self.assertEqual(last["before"]["attempts"], 0)

    def test_profiles_cache_revocation_reserve_and_billing(self):
        self.profiles("P1", "P2", "reserva")
        self.add("A", profiles=["reserva", "P1", "P2"])
        self.assertEqual(self.query()["dispatch"], {"A": "P1"})
        self.config["profiles"]["P1"]["revoked"] = True
        self.save()
        self.assertEqual(self.query()["dispatch"], {"A": "P2"})
        self.config["deny"] = ["P2"]
        self.save()
        self.assertEqual(self.query()["dispatch"], {"A": "reserva"})
        reserve = self.config["profiles"]["reserva"]
        original = dict(reserve)
        for mutation in ({"credits": True}, {"billing": "api_paid"}, {"allowed": False}):
            reserve.clear()
            reserve.update({**original, **mutation})
            self.save()
            self.assertFalse(self.tick()["dispatched"])
        reserve.update(original)
        self.save()
        windows = self.telemetry["reserva"]["result"]["rateLimits"]
        for key in ("primary", "secondary"):
            temp = windows.pop(key)
            self.refresh()
            self.assertFalse(self.tick()["dispatched"])
            windows[key] = temp
        self.assertIn("franquia_desconhecida", self.query()["waiting"]["A"])
        self.refresh()
        self.assertEqual(self.tick()["after"]["accounts"], {"reserva": 1})

    def test_revoke_after_checkout_check_before_launch(self):
        self.profiles("P1")
        self.add("A", profiles=["P1"])

        def revoke(cwd):
            self.config["deny"] = ["P1"]
            self.save()
            return "a" * 40, False

        with patch.object(self.api, "gate_revision", side_effect=revoke):
            self.assertFalse(self.tick()["dispatched"])
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(self.query()["waiting"]["A"], "revogada")

    def test_ram_drops_during_gate_preparation(self):
        self.add("A")

        def pressure(cwd):
            self.sample = dict(HEALTHY, ram_mib=2400)
            return "a" * 40, False

        with patch.object(self.api, "gate_revision", side_effect=pressure):
            receipt = self.tick()
            self.assertFalse(receipt["dispatched"])
            self.assertEqual(receipt["resources"]["ram_mib"], 2400)
            self.assertEqual(receipt["waiting"]["A"], "recursos")
        self.assertEqual(self.query()["decision"], "segurar")
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(json.loads(self.cli("status"))["tasks"]["A"]["attempts"], 0)

    def test_bad_account_map_preserves_unrelated_local_gate(self):
        self.profiles("P1")
        self.add("A", profiles=["P1"])
        self.add("B")
        (self.directory / "accounts.json").write_text('{"P1":0}', encoding="utf-8")
        result = self.tick()
        self.assertEqual(result["dispatched"], ["B"])
        self.assertEqual(result["waiting"], {"A": "sem_mapa"})

    def test_cli_digest_consumption_and_reports(self):
        self.add("H")
        self.cli("block", "H")
        self.tick()

        def invoke(*args):
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main([*args, "--dir", str(self.directory), "--queue-py", SCRIPT,
                                       "--policy", str(self.path)]), 0)
            return out.getvalue()

        preview = invoke("digest", "--dry-run")
        self.assertEqual(preview, invoke("digest"))
        self.assertEqual(json.loads(invoke("digest"))["items"], [])
        self.assertEqual(json.loads(invoke("ledger"))["waiting"], {"H": "humano"})
        self.assertEqual(json.loads(invoke("report"))["tasks"], {"H": "blocked"})
        self.assertIn("RAM livre", invoke("report", "--format", "markdown"))

    def test_empty_queue_notifies_once_even_after_reopen(self):
        self.assertIsNotNone(self.tick()["notification"])
        self.assertIsNone(self.tick()["notification"])
        self.assertEqual(self.query("ledger")["model_calls"], 0)
        self.assertFalse(self.query("digest")["items"])

    def test_tampered_gate_and_invalid_policy_fail_closed(self):
        self.add("A")
        self.worker.write_text(WORKER + "# alterado", encoding="utf-8")
        self.assertEqual(self.tick()["dispatched"], [])
        self.assertEqual(self.query("digest")["items"][0]["code"], "gate_sem_aprovacao_valida")
        self.path.write_text('{"version":1,"deny":["P1"],"deny":[]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.tick()
        self.assertFalse((self.root / "calls").exists())

    def test_queued_plans_use_alethe_costs_busy_slots_and_both_windows(self):
        self.profiles("P1", "P2")
        source = self.root / "plan.json"
        source.write_text("{}", encoding="utf-8")
        for name in "ABC":
            self.cli("add", name, "--plan", str(source), "--checkpoint", str(self.root / name),
                     "--codex-home", str(self.root / "P1"), "--codex-home", str(self.root / "P2"),
                     "--cost", "medium", "--authorized")
        self.assertEqual(self.query()["proposals"], {"A": "P1", "B": "P2"})
        for window in ("primary", "secondary"):
            sample = self.telemetry["P2"]["result"]["rateLimits"][window]
            sample["usedPercent"] = 85
            self.refresh()
            sample["usedPercent"] = 40
            self.assertEqual(self.query()["proposals"], {"A": "P1"})
        self.config["deny"] = ["P1"]
        self.save()
        self.assertEqual(self.tick()["dispatched"], [])
        self.assertFalse(self.query()["proposals"])
        with self.api.queue_lock(self.directory, timeout=5):
            queue = self.api.Queue(self.directory, read_only=True)
            # Mutante em memória apenas. A fila persistida permanece intocada.
            queue.tasks["A"].update(state="running", env={"CODEX_HOME": str(self.root / "P1")})
            config = telemetry.attach(self.api, queue, {"profiles": self.config["profiles"]}, NOW)
            for row in config["observations"].values():
                row.update(profile())
            low = dict(HEALTHY, ram_mib=1000)
            self.assertFalse(planning.plan(self.api, queue, config, None, low, NOW)["proposals"])
            self.assertEqual(queue.tasks["A"]["state"], "running")
            result = planning.plan(self.api, queue, config, None, HEALTHY, NOW)
            self.assertEqual(result["proposals"], {"B": "P2"})


if __name__ == "__main__":
    unittest.main()
