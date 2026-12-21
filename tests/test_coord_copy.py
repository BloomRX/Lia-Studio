"""Validação opt-in com cópias efêmeras. Nunca passar a raiz original ao motor."""
from collections import Counter
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.lia.coord import alethe, dispatcher, history, resources
from tests.test_coord import task

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = os.environ.get("ALETHE_QUEUE_PY")
SNAPSHOT = os.environ.get("COORD_QUEUE_SNAPSHOT")
HUB = os.environ.get("HUB_HIGIENE")


class CopyTest(unittest.TestCase):
    def setUp(self):
        parent = Path(tempfile.gettempdir()).resolve()
        self.assertFalse(parent.is_relative_to(ROOT))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent)))

    def test_legacy_history_and_partial_coverage(self):
        events = [{"event": "dispatch"}, {"event": "interrupted"}, {"event": "interrupted"},
                  {"event": "dispatch"}, {"event": "succeeded", "result": "succeeded",
                    "worker_receipts": [{"tokens": 11, "profile": "P2"}, {"profile": "P2", "tokens": 9}]}]
        totals = history.summarize({"X": task("X", history=events)})["totals"]
        self.assertEqual(totals["attempts"], 2)
        self.assertEqual(totals["accounts"], {"P2": 1})
        self.assertEqual(totals["tokens_by_account"], {"P2": 20})
        self.assertEqual((totals["measured"], totals["receipts_expected"]), (2, 3))

    def test_idle_excludes_overlapping_attempts(self):
        tasks = {}
        for name, start, end in (("A", 1, 7), ("B", 3, 4), ("C", 9, 11)):
            events = [{"event": "dispatch", "at": f"2026-12-21T00:00:{start:02}Z"},
                      {"event": "succeeded", "at": f"2026-12-21T00:00:{end:02}Z"}]
            tasks[name] = task(name, history=events)
        totals = history.summarize(tasks)["totals"]
        self.assertEqual(totals["timed_attempts"], 3)
        self.assertEqual(totals["history_idle_seconds"], 2)

    @unittest.skipUnless(SNAPSHOT and SCRIPT, "informe COORD_QUEUE_SNAPSHOT e ALETHE_QUEUE_PY")
    def test_v1_copy_only(self):
        api = alethe.load(Path(SCRIPT))
        directory = self.temp / "copy"
        directory.mkdir()
        target = directory / "queue.json"
        shutil.copyfile(SNAPSHOT, target)
        (directory / ".queue.lock").touch()
        raw = target.read_bytes()
        data = json.loads(raw)
        counts = Counter(t["state"] for t in data["tasks"].values())
        self.assertEqual(data["version"], 1)
        self.assertGreaterEqual(len(data["tasks"]), 814)
        policy = self.temp / "policy.json"
        policy.write_text('{"version":1}', encoding="utf-8")
        gates = self.temp / "gates.json"
        gates.write_text('{"version":1,"gates":{}}', encoding="utf-8")
        for obj, field in ((api, "system_tool"), (api, "latest_windows"), (api.Queue, "save"),
                           (api.Queue, "dispatch"), (api.Queue, "dispatch_gate"), (api, "session_context")):
            self.enterContext(patch.object(obj, field, side_effect=AssertionError(field)))
        self.enterContext(patch.object(Path, "home", return_value=self.temp))

        def run(command, **opts):
            result = alethe.execute(api, directory, command, path=policy, allowlist=gates,
                                    sample=resources.sample, **opts)
            self.assertTrue(target.read_bytes() == raw, command)
            return result

        self.assertEqual(Counter(run("status")["tasks"].values()), counts)
        initial = run("baseline", apply=True)
        baseline = initial["totals"]
        self.assertEqual(baseline["states"], counts)
        self.assertEqual(run("report")["totals"], baseline)
        self.assertEqual(baseline["tokens"], sum(
            r["tokens"] for t in data["tasks"].values() for e in t["history"]
            for r in e.get("worker_receipts", []) if type(r.get("tokens")) is int))
        run("quota", apply=True)
        preview = run("admit")
        # Exercitar somente a seleção original. Nunca recuperar locks, resolver
        # referências externas ou reabrir os perfis mencionados na cópia.
        dry = api.Queue(directory, read_only=True)
        predicted = []
        for name in ("recover_gate_lease", "recover_plan_lease", "reconcile", "reconcile_gate",
                     "hold", "change", "remember_heavy_lock"):
            self.enterContext(patch.object(dry, name, return_value=None))
        dry.dispatch_gate = lambda record, _: predicted.append(record["id"])
        dry.tick(launch=alethe._forbid, gate_allowlist=gates, gates_only=True)
        self.assertEqual(list(preview["dispatch"]), predicted)
        with patch.object(dispatcher, "authority", return_value=(
                SimpleNamespace(findtext=lambda _: "fixture"), {"last": 1}, None)):
            self.assertEqual(run("shadow")["expected"], predicted)
        first = run("digest", apply=True)
        self.assertFalse(run("digest", apply=True)["items"])
        comparison = run("compare")
        self.assertEqual(comparison["delta"]["attempts"], 0)
        self.assertEqual(Counter(run("status")["tasks"].values()), counts)
        print(json.dumps({"v1": baseline, "historical": initial["historical_signals"],
                          "signals": len(first["items"]), "legacy_gates": len(predicted),
                          "resources": initial["resources"], "delta": comparison["delta"]}, sort_keys=True))

    @unittest.skipUnless(HUB and SCRIPT, "informe HUB_HIGIENE e ALETHE_QUEUE_PY")
    def test_patch_against_hub_copy(self):
        target = self.temp / "src/lia_agenthub/adapters/higiene.py"
        target.parent.mkdir(parents=True)
        shutil.copyfile(HUB, target)
        proposal = ROOT / "docs/propostas/higiene-leases.patch"
        applied = subprocess.run(["git", "apply", str(proposal)], cwd=self.temp, timeout=10,
                                 capture_output=True, stdin=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("return proteger(candidato", target.read_text(encoding="utf-8"))
        spec = importlib.util.spec_from_file_location("protect", target.with_name("fila_higiene.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.exercise_patch(module)

    def exercise_patch(self, module):
        api = alethe.load(Path(SCRIPT))
        base = self.temp / "fixture"
        base.mkdir()
        directory = base / "queue"
        directory.mkdir()
        (directory / ".queue.lock").touch()
        target = directory / "queue.json"
        target.write_text("{", encoding="utf-8")
        output = base / "work" / "report"
        candidate = SimpleNamespace(registro=SimpleNamespace(saida_path=str(output)))
        calls = []

        def finish():
            calls.append(True)
            self.assertEqual(module.proteger(candidate, lambda: "sem trava"), "condicao_mudou")
            return "encerrado"

        with patch.dict(os.environ, ALETHE_QUEUE_DIR=str(directory)):
            self.assertEqual(module.proteger(candidate, finish), "condicao_mudou")
            record = {"version": 1, "tasks": {}}
            for mutation in ({"gate_lease": {}}, {"plan_lease": {}}, {"version": 2},
                             {"tasks": {"A": {"state": "running"}}},
                             {"tasks": {"A": {"state": "failed", "attempt": {"cleanup": "pending"}}}},
                             {"tasks": {"A": {"state": "blocked", "evidence_paths": [str(output)]}}},
                             {"tasks": {"A": {"state": "queued",
                                                "attempt": {"worktrees": [str(output.parent)]}}}}):
                target.write_text(json.dumps({**record, **mutation}), encoding="utf-8")
                self.assertEqual(module.proteger(candidate, finish), "condicao_mudou")
            target.write_text(json.dumps(record), encoding="utf-8")
            with api.queue_lock(directory, timeout=1):
                self.assertEqual(module.proteger(candidate, finish), "condicao_mudou")
            self.assertFalse(calls)
            self.assertEqual(module.proteger(candidate, finish), "encerrado")
            self.assertEqual(calls, [True])


if __name__ == "__main__":
    unittest.main()
