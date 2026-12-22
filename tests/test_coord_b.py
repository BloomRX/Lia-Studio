"""Integração local em TEMP. O único Agendador aqui é uma fixture em memória."""
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET

from app.lia.coord import alethe, dispatcher as d, legacy, planning, telemetry
from tests import test_coord_alethe as harness
from tests.test_coord import HEALTHY, NOW, task


def collector():
    root = Path(__file__).resolve().parents[1]
    path = root / "docs/adaptadores/franquia-real.py"
    spec = importlib.util.spec_from_file_location("export_fixture", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, COORD_STUDIO=str(root)), patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(module)
    return module


@unittest.skipUnless(harness.SCRIPT and os.name == "nt", "harness Alethe no Windows")
class PhaseB(unittest.TestCase):
    setUpClass = classmethod(harness.AletheTest.setUpClass.__func__)
    save = harness.AletheTest.save
    cli = harness.AletheTest.cli
    add = harness.AletheTest.add
    query = harness.AletheTest.query
    profiles = harness.AletheTest.profiles
    refresh = harness.AletheTest.refresh

    def setUp(self):
        harness.AletheTest.setUp(self)
        self.enterContext(patch.object(self.api, "system_tool", self.system))
        # Simula a identidade do operador apenas com o Agendador falso desta fixture.
        self.enterContext(patch.object(alethe, "is_worker", return_value=False))
        root = self.api.schedule_xml(self.directory, "legado", "S-1-1",
                                     Path(sys.executable), self.allowlist)
        self.old = dict(enabled=True, instances=0, state=3, last=300 * 10**7,
                        xml=ET.tostring(root, encoding="unicode"), result=0)
        self.tasks = {d.OLD: self.old}

    def system(self, exe, *args):
        out = b""
        if exe.endswith("powershell.exe"):
            self.assertEqual(args[:2], ("-NoProfile", "-NonInteractive"))
            out = json.dumps(self.tasks).encode()
        elif exe == "whoami.exe":
            out = b'"user","S-1-5-21"'
        else:
            self.assertEqual(exe, "schtasks.exe")
            if args[0] == "/Create":
                self.assertEqual(args[:4], ("/Create", "/TN", d.NEW, "/XML"))
                self.assertNotIn("/F", args)
                self.assertFalse(self.old["enabled"])
                root = ET.parse(args[4])
                self.assertEqual(root.findtext(".//{*}UserId"), "S-1-5-21")
                self.tasks[d.NEW] = dict(enabled=True, state=3, instances=0,
                                         xml=Path(args[4]).read_text(encoding="utf-16"))
            else:
                self.assertEqual(args[:2], ("/Change", "/TN"))
                enabled = args[3] == "/Enable"
                self.assertNotEqual(self.tasks[args[2]]["enabled"], enabled)
                self.tasks[args[2]].update(enabled=enabled, state=3 if enabled else 1)
                self.assertLessEqual(sum(t["enabled"] for t in self.tasks.values()), 1)
        return SimpleNamespace(returncode=0, stdout=out)

    def observe(self):
        self.add("A")
        self.assertEqual(self.query("shadow", apply=True)["expected"], ["A"])
        self.assertTrue(self.query("shadow", apply=True)["pending"])
        self.assertFalse((self.root / "calls").exists())
        with self.api.queue_lock(self.directory, timeout=5):
            self.api.Queue(self.directory).tick(launch=harness.forbidden, gates_only=True,
                                                gate_allowlist=self.allowlist)
        self.old["last"] += 300 * 10**7
        result = self.query("shadow", apply=True)
        self.assertEqual(result["observed"], ["A"])
        self.assertEqual(result["matches"], 1)
        self.assertFalse(result["divergent"])
        self.assertEqual(self.query("ledger")["details"]["observed"], ["A"])
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["0"])

    def activate(self):
        self.observe()
        self.old.update(enabled=False, state=1)
        self.assertEqual(self.query("activate", apply=True), {"owner": d.NEW})

    def test_shadow_activation_rollback_and_reconciliation(self):
        self.observe()
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)
        self.old.update(enabled=False, state=1, instances=1)
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)
        self.old.update(instances=0)
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True, cycles=2)
        self.query("activate", apply=True)
        self.assertFalse(list(self.directory.glob(".coord-*.xml")))
        self.assertIn("app.lia.coord admit --apply", self.tasks[d.NEW]["xml"])
        self.add("B", "A")
        self.assertFalse(self.query("tick", apply=True)["dispatched"])
        self.assertEqual(self.query("admit", apply=True)["dispatched"], ["B"])
        self.assertEqual(self.query("admit", apply=True)["dispatched"], [])
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["0", "0"])
        self.assertEqual(self.query("rollback", apply=True), {"owner": d.OLD})
        self.assertFalse(self.tasks[d.NEW]["enabled"])
        self.assertTrue(self.old["enabled"])
        self.assertFalse((self.directory / d.FILE).exists())
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)

    def test_guard_disallows_live_legacy_missing_lease_and_changed_xml(self):
        self.activate()
        self.add("B")
        self.old.update(enabled=True, state=3)
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)
        self.old.update(enabled=False, state=1)
        new = self.tasks[d.NEW]
        xml = new["xml"]
        for original, wrong in [("PT5M", "PT4M"), ("admit", "tick"), ("IgnoreNew", "Parallel")]:
            new["xml"] = xml.replace(original, wrong)
            with self.assertRaises(PermissionError):
                self.query("admit", apply=True)
        new["xml"] = xml
        (self.directory / d.FILE).unlink()
        with self.assertRaises(PermissionError):
            self.query("admit", apply=True)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["0"])

    def test_shadow_divergence_and_no_fake_empty_proof(self):
        self.query("shadow", apply=True)
        self.old["last"] += 300 * 10**7
        self.assertEqual(self.query("shadow", apply=True)["cycles"], 1)
        self.old.update(enabled=False, state=1)
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)
        self.old.update(enabled=True, state=3)
        self.add("X")
        self.query("shadow", apply=True, reset=True)
        self.old["last"] += 300 * 10**7
        delta = self.query("shadow", apply=True)
        self.assertTrue(delta["divergent"])
        self.assertEqual(delta["differences"], 1)
        self.assertEqual(self.query("ledger")["details"]["expected"], ["X"])
        self.assertFalse((self.root / "calls").exists())
        self.old.update(enabled=False, state=1)
        with self.assertRaises(PermissionError):
            self.query("activate", apply=True)

    def test_shadow_rejects_wrong_queue_or_failed_scheduler(self):
        self.old.update(xml=self.old["xml"].replace("--dir", "--bad-dir"))
        with self.assertRaises(PermissionError):
            self.query("shadow", apply=True)
        with patch.object(self.api, "system_tool", return_value=SimpleNamespace(returncode=1)):
            with self.assertRaises(PermissionError):
                d.inspect_tasks(self.api)

    def test_restart_during_gate_and_ram_preserves_active(self):
        self.activate()
        self.add("B")
        self.add("C", "B")
        original = self.api.run_gate

        def interrupt(*args):
            raise SystemExit("queda entre evento e filho")

        with patch.object(self.api, "run_gate", interrupt):
            with self.assertRaises(SystemExit):
                self.query("admit", apply=True)
        original_queue = self.api.Queue(self.directory, read_only=True)
        self.assertEqual(original_queue.tasks["B"]["state"], "running")
        self.sample = dict(HEALTHY, ram_mib=800)
        self.add("D")
        result = self.query("admit", apply=True)
        self.assertEqual(result["dispatched"], [])
        self.assertEqual(self.query("status")["tasks"]["B"], "running")
        self.assertEqual(result["waiting"]["D"], "recursos")
        self.sample = HEALTHY
        with patch.object(self.api, "process_is_gone", return_value=True):
            self.query("tick", apply=True)
        self.assertIs(self.api.run_gate, original)
        self.assertEqual(self.query("admit", apply=True)["dispatched"], ["D"])
        report = self.query("report")
        self.assertEqual([a["result"] for a in report["attempts"] if a["id"] == "B"], ["interrupted"])
        self.assertIn("C", self.query()["waiting"])
        self.assertIn("B", {item["id"] for item in self.query("digest")["items"] if "id" in item})

    def test_cache_generated_bound_expired_and_manual_rejected(self):
        self.profiles("P1")
        self.add("A", profiles=["P1"])
        self.assertEqual(self.query()["dispatch"], {"A": "P1"})
        self.now += dt.timedelta(seconds=600)
        self.assertFalse(self.query()["dispatch"])
        self.assertEqual(self.refresh()["status"]["P1"], "desconhecida")
        self.now = NOW
        self.telemetry["P1"]["result"]["rateLimits"]["credits"] = {"hasCredits": True}
        self.assertEqual(self.refresh()["status"]["P1"], "desconhecida")
        self.telemetry["P1"]["profile"] = "outra"
        with self.assertRaises(ValueError):
            self.refresh()
        self.config["profiles"]["P1"]["observed_at"] = NOW.isoformat()
        self.save()
        with self.assertRaises(ValueError):
            self.query()

    def test_collector_projects_rpc_and_discards_extra_fields(self):
        self.profiles("P1")
        response = self.telemetry["P1"]
        now = dt.datetime.now(dt.UTC)
        response["result"]["private"] = "PRIVATE"
        for w in response["result"]["rateLimits"].values():
            w["resetsAt"] = int((now + dt.timedelta(hours=3)).timestamp())
        with (patch.object(alethe, "load", return_value=self.api),
              patch.dict(os.environ, ALETHE_QUEUE_DIR=str(self.directory), COORD_POLICY=str(self.path))):
            summary = collector().publicar([("P1", self.root / "P1", now, response)])
        self.assertEqual(summary["status"]["P1"], "observada")
        self.assertNotIn("PRIVATE", (self.directory / telemetry.FILE).read_text(encoding="utf-8"))

    def test_ram_drop_with_real_job_child(self):
        self.activate()
        self.add("pending")
        source = self.root / "plan.json"
        source.write_text("{}", encoding="utf-8")
        self.cli("add", "active", "--plan", str(source), "--checkpoint", str(self.root / "checkpoint"),
                 "--codex-home", str(self.root / "P1"), "--authorized")
        gate = self.api.gate_definition(self.directory, self.allowlist, "check0")

        def reserved(pid):
            birth = self.api.gate_process_birth(pid)
            self.assertIsNotNone(birth)
            with self.api.queue_lock(self.directory, timeout=5):
                queue = self.api.Queue(self.directory)
                plan = queue.tasks["active"]
                plan["attempt"] = {"child": {"pid": pid, "birth": birth}, "cleanup": "pending"}
                queue.change(plan, "running")
            self.sample = dict(HEALTHY, ram_mib=800)
            result = self.query("admit", apply=True)
            self.assertEqual(result["dispatched"], [])
            self.assertEqual(result["waiting"]["pending"], "recursos")
            self.assertEqual(self.query("status")["tasks"]["active"], "running")
            self.assertEqual(self.api.gate_process_birth(pid), birth)

        with (self.root / "job.log").open("xb") as output:
            self.assertEqual(self.api.run_gate(gate, output, reserved), (0, False))
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["0", "0"])

    def test_receipt_uses_dispatch_bound_and_never_renews(self):
        self.profiles("P1")
        opaque = self.telemetry["P1"]["profile"]
        times = [NOW - dt.timedelta(minutes=2), NOW]
        windows = {name: {"remaining_percent": 30, "resets_at": (NOW + dt.timedelta(hours=1)).isoformat()}
                   for name in ("5h", "week")}
        events = [dict(event="dispatch", attempt_id="a", profile=opaque, at=times[0].isoformat()),
                  dict(event="succeeded", result="succeeded", profile=opaque, attempt_id="a",
                       at=times[1].isoformat(), quota_after=windows)]
        queue = SimpleNamespace(directory=self.directory, tasks={"A": task("A", history=events)})
        cache, _ = telemetry.generate(self.api, queue, self.config, NOW)
        row = cache["observations"][opaque]
        self.assertEqual(row["observed_at"], times[0].isoformat())
        self.assertEqual(row["source"], "alethe")
        self.assertEqual(row["5h"], windows["5h"])
        self.api.alethe.atomic_write_json(self.directory / telemetry.FILE, cache)
        self.assertIn(opaque, telemetry.attach(self.api, queue, {}, NOW)["observations"])
        events.append(dict(event="dispatch", profile=opaque, attempt_id="b",
                           at=(NOW + dt.timedelta(seconds=1)).isoformat()))
        self.assertFalse(telemetry.attach(self.api, queue, {}, NOW)["observations"])
        events.pop()
        cache, _ = telemetry.generate(self.api, queue, self.config, NOW + dt.timedelta(minutes=8))
        self.assertFalse(cache["observations"])

    def test_baseline_after_digest_and_idle(self):
        self.add("A")
        self.sample = dict(HEALTHY, ram_mib=900)
        self.query("baseline", apply=True)
        first = self.query("digest", apply=True)
        self.assertEqual(first["items"], [{"kind": "ociosidade", "code": "recursos", "count": 1}])
        self.now += dt.timedelta(seconds=70)
        self.assertEqual(self.query("digest", apply=True)["items"], [])
        self.assertEqual(self.query("tick", apply=True)["model_calls"], 0)
        self.sample = HEALTHY
        self.assertEqual(self.query("digest", apply=True)["items"], [])
        self.assertFalse((self.root / "calls").exists())
        report = self.query("compare")
        self.assertEqual(report, self.query("compare"))
        self.assertEqual(report["queries"], {"digest": 3, "tick": 1})
        self.assertEqual(report["delta"]["idle_seconds"], 70)
        self.assertEqual(report["delta"]["calls_avoided"], 3)
        self.assertIsNone(report["delta"]["tokens"])
        self.assertEqual(report["before"]["resources"]["ram_mib"], 900)
        self.assertEqual(report["after"]["resources"], HEALTHY)

    def test_first_baseline_marks_only_old_failures_and_blocks(self):
        self.add("old", code=7)
        self.add("review", review=True)
        self.add("blocked", authorized=False)
        with self.api.queue_lock(self.directory, timeout=5):
            self.api.Queue(self.directory).tick(launch=harness.forbidden, gates_only=True,
                                                gate_allowlist=self.allowlist)
        self.assertEqual(self.query("baseline", apply=True)["historical_signals"], 2)
        self.add("new", authorized=False)
        self.assertEqual(self.query("baseline", apply=True)["historical_signals"], 0)
        delta = self.query("digest", apply=True)
        self.assertEqual([item["id"] for item in delta["items"]], ["new", "review"])
        self.assertEqual(self.query("digest", apply=True)["items"], [])

    def test_legacy_watch_does_not_consume_or_dispatch(self):
        self.add("H")
        self.cli("block", "H")
        self.add("ok")
        self.add("other", authorized=False)
        opts = {"path": self.path, "allowlist": self.allowlist, "sample": lambda _: HEALTHY}
        states, delta = legacy.poll(self.api, self.directory, ["H", "ok"], opts, False)
        self.assertEqual(states, {"H": "blocked", "ok": "queued"})
        self.assertEqual([r["id"] for r in delta["items"]], ["H"])
        self.assertFalse((self.directory / "coord-digest.json").exists())
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(self.query("ledger")["action"], "tick")
        self.assertEqual(legacy.watch(["../unsafe"]), 2)

    def test_legacy_gate_requires_pinned_digest_and_script(self):
        self.add("A")
        task_a = self.api.Queue(self.directory, read_only=True).tasks["A"]
        gate = self.api.gate_definition(self.directory, self.allowlist, task_a["gate_id"])
        script = self.root / "studio_gate.py"
        gate.update(argv=[sys.executable, "-B", str(script), str(self.root)],
                    control_hashes={str(script): {"path": str(script)},
                                    "verify_alpha.py": {"path": str(self.root / "verify_alpha.py")}})
        task_a["gate_digest"] = self.api.gate_digest(gate)
        rule = self.config["tasks"]["A"]

        def approved():
            return planning.local_gate(self.api, self.directory, task_a, rule, self.allowlist)

        with patch.object(self.api, "gate_definition", return_value=gate):
            self.assertIsNone(approved())
            rule["legacy_digest"] = task_a["gate_digest"]
            self.assertEqual(approved(), gate)
            gate["argv"][1] = "-c"
            rule["legacy_digest"] = task_a["gate_digest"] = self.api.gate_digest(gate)
            self.assertIsNone(approved())

    @unittest.skipUnless(os.environ.get("DESPACHO_ORIGINAL"), "adaptador original opt-in")
    def test_registration_conflict_and_budget(self):
        with (patch.object(alethe, "load", return_value=self.api),
              patch.dict(os.environ, ALETHE_QUEUE_DIR=str(self.directory),
                         DESPACHO_HOMES=str(self.root / "P1"))):
            work = self.root / "work"
            # A busca de raiz do cadastrador deve parar dentro do TEMP da fixture.
            (work / ".git").mkdir(parents=True)
            (work / "sub").mkdir()
            legacy.add("A", work, "write", "medium", "auto", "fixture")
            with self.assertRaisesRegex(ValueError, "Escrita em conflito com A"):
                legacy.add("B", work / "sub", "write", "medium", "auto", "fixture")
            self.assertEqual(self.query("status")["tasks"], {"A": "queued"})
            plan = json.loads((self.directory / "A" / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["budget"]["maxCalls"], 1)
            self.assertEqual(plan["workers"][0]["mode"], "write")
            self.assertFalse((self.root / "calls").exists())


if __name__ == "__main__":
    unittest.main()
