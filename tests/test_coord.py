"""Mutantes de dados e transições sem runner, rede, credenciais ou subprocessos."""
import datetime as dt
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from app.lia.coord import alethe, history, planning, policy, resources

NOW = dt.datetime(2026, 12, 21, 15, tzinfo=dt.UTC)
HEALTHY = dict(ram_mib=8192, reserved_mib=0, commit_mib=9000, disk_mib=16000,
               cpu_percent=25, processes=200, cores=12)


def task(name, *deps, **extra):
    return dict({"id": name, "state": "queued", "manual_block": False, "authorized": True,
                 "depends_on": list(deps), "attempts": 0, "max_attempts": 2, "history": []}, **extra)


def profile():
    return {"allowed": True, "billing": "subscription", "credits": False,
            "observed_at": NOW.isoformat(),
            "5h": {"remaining_percent": 60, "resets_at": (NOW + dt.timedelta(hours=4)).isoformat()},
            "week": {"remaining_percent": 50, "resets_at": (NOW + dt.timedelta(days=3)).isoformat()}}


class GraphTest(unittest.TestCase):
    def test_block_only_propagates_to_descendants(self):
        tasks = {"H": task("H", manual_block=True, state="blocked"), "D": task("D", "H"),
                 "E": task("E", "D"), **{n: task(n) for n in "ABC"}}
        self.assertEqual(planning.graph(tasks, {})[0], list("ABC"))
        tasks["H"].update(state="succeeded", manual_block=False)
        self.assertEqual(planning.graph(tasks, {})[0], list("DABC"))
        self.assertEqual(planning.graph(tasks, {"H": {"review": True}})[0], list("ABC"))
        tasks["D"].update(state="blocked", reason="dependencies: H")
        self.assertIn("D", planning.graph(tasks, {})[0])

    def test_cycle_ghost_superseded_and_isolated_component(self):
        tasks = {"A": task("A", "B"), "B": task("B", "A"), "C": task("C", "missing"),
                 "D": task("D", "old"), "old": task("old", state="succeeded"), "X": task("X")}
        ready, _, issues = planning.graph(tasks, {"old": {"superseded_by": "X"}, "Y": {}})
        self.assertEqual(ready, ["X"])
        self.assertEqual(issues, {"A": "ciclo", "B": "ciclo", "C": "dependencia_fantasma",
                                  "D": "dependencia_superada", "old": "superada", "Y": "fantasma"})

    def test_no_truthy_authorization_no_blind_restart(self):
        for auth in (None, 1, "true", False):
            with self.subTest(auth=auth):
                self.assertFalse(planning.graph({"A": task("A", authorized=auth)}, {})[0])
        tasks = {"A": task("A", state="interrupted", run_dir="run", attempt={"cleanup": "pending"})}
        self.assertEqual(planning.graph(tasks, {})[2]["A"], "limpeza_incerta")
        tasks["A"]["attempt"]["cleanup"] = "empty"
        tasks["A"]["history"].append({"event": "dispatch"})
        self.assertEqual(planning.graph(tasks, {})[2]["A"], "tentativa_sem_resultado")

    def test_digest_stable_diff_only_and_recurrence(self):
        tasks = {"A": task("A"), "B": task("B", state="failed", exit_code=5),
                 "C": task("C", manual_block=True), "D": task("D", state="succeeded"),
                 "E": task("E", state="succeeded"), "F": task("F")}
        rules = {"D": {"review": True}, "F": {"conflict": True}}
        first, cursor = history.digest(tasks, rules, [])
        self.assertEqual([i["kind"] for i in first["items"]],
                         ["falha", "bloqueio_humano", "revisao_pronta", "conflito"])
        self.assertEqual(history.digest(dict(reversed(tasks.items())), rules, [])[0], first)
        tasks["B"]["reason"] = "detalhes privados"
        self.assertFalse(history.digest(tasks, rules, cursor)[0]["items"])
        tasks["A"].update(state="failed")
        tasks["C"]["manual_block"] = False
        delta, cursor = history.digest(tasks, rules, cursor)
        self.assertEqual([i["id"] for i in delta["items"]], ["A"])
        tasks["C"]["manual_block"] = True
        self.assertEqual(history.digest(tasks, rules, cursor)[0]["items"][0]["id"], "C")

    def test_history_partial_unknown_zero_and_no_raw_fields(self):
        event = {"event": "succeeded", "result": "succeeded", "duration_seconds": 2.5,
                 "quota_before": {"5h": {"remaining_percent": 0}, "week": "not_reported"},
                 "quota_after": {"5h": {"remaining_percent": -1}},
                 "worker_receipts": [{"profile": "P1", "tokens": "not_reported", "model": "PRIVATE"},
                                     {"profile": "P1", "tokens": True}]}
        tasks = {"A": task("A", history=[event], state="succeeded", reason="PRIVATE")}
        self.assertIsNone(history.summarize(tasks)["totals"]["tokens"])
        for value in (0, 721):
            event["worker_receipts"][0]["tokens"] = value
            report = history.summarize(tasks)
            self.assertEqual(report["attempts"][0]["quota_before"], {"5h": 0})
            self.assertIsNone(report["attempts"][0]["quota_after"])
            self.assertEqual(report["totals"]["tokens"], value)
            self.assertFalse(report["totals"]["complete"])
            self.assertEqual(report["totals"]["accounts"], {"P1": 1})
            self.assertNotIn("PRIVATE", json.dumps(report))


class HostTest(unittest.TestCase):
    def test_worker_environment(self):
        with patch.dict("os.environ", ALETHE_ORCHESTRATE_WORKER="1"):
            self.assertTrue(alethe.is_worker())

    def test_limits_and_in_flight_reservations(self):
        limits = resources.Limits()
        self.assertEqual(resources.decision(HEALTHY, limits, 256), "admitir")
        for mutation in ({"ram_mib": 3071}, {"commit_mib": 3000}, {"disk_mib": 100},
                         {"cpu_percent": 95}, {"cores": None}, {"reserved_mib": 5121}):
            with self.subTest(mutation=mutation):
                self.assertEqual(resources.decision({**HEALTHY, **mutation}, limits, 256), "segurar")
        self.assertEqual(resources.decision(dict(HEALTHY, ram_mib=3328), limits, 256), "reduzir")
        self.assertEqual(resources.decision(HEALTHY, resources.Limits(cpu_percent=28)), "reduzir")
        self.assertEqual(resources.decision(HEALTHY, resources.Limits(max_processes=200)), "segurar")
        with self.assertRaises(ValueError):
            resources.Limits(ram_mib=1)

    def test_host_probe_is_injectable(self):
        pressure = {"memory_available_bytes": 7 * 1024**3, "memory_startup_reserved_bytes": 0,
                    "cpu_busy_percent": 50}
        with (patch.object(resources.host, "status", return_value=pressure),
              patch.object(resources, "_performance", return_value=(1234, 145))):
            data = resources.sample(Path.cwd())
        self.assertEqual((data["ram_mib"], data["commit_mib"], data["processes"]), (7168, 1234, 145))

    def test_stale_future_partial_and_reset_samples_unknown(self):
        self.assertIsNotNone(policy.quota(profile(), NOW, 60))
        for mutation in ({"observed_at": (NOW - dt.timedelta(minutes=1)).isoformat()},
                         {"observed_at": (NOW + dt.timedelta(seconds=1)).isoformat()},
                         {"observed_at": "2026-12-21"}, {"week": None}, {"5h": {}},
                         {"week": {"remaining_percent": 100, "resets_at": NOW.isoformat()}}):
            with self.subTest(mutation=mutation):
                self.assertIsNone(policy.quota({**profile(), **mutation}, NOW, 60))


if __name__ == "__main__":
    unittest.main()
