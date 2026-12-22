"""Mutantes de dados e transições sem runner, rede, credenciais ou subprocessos."""
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.lia.coord import alethe, history, planning, policy, processes, resources, telemetry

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


def process(pid=29, parent=21, age=60, now=NOW, **extra):
    birth = int(((now - processes.EPOCH).total_seconds() - age) * processes.TICKS)
    return dict({"pid": pid, "ppid": parent, "birth": birth, "image": "python.exe",
                 "cpu_ticks": 0, "ram_bytes": 2000, "io_bytes": 10,
                 "system": False, "foreign": False}, **extra)


def binding(row, **extra):
    return dict({"pid": row["pid"], "birth": row["birth"], "command_sha256": "a" * 64,
                 "session": "run1", "role": "worker", "agent": "a1"}, **extra)


def observe(rows, bindings=(), *, rates=(92, 93), progress=False, tasks=None, data=None, **rules):
    queue = SimpleNamespace(tasks=tasks or {}, data=data or {})
    source = Mock()
    source.command.return_value = ("a" * 64, True)
    frames = []
    for index, total in enumerate((0, rates[0], sum(rates))):
        frame = {r["pid"]: dict(r, cpu_ticks=total*100000,
                                io_bytes=r["io_bytes"] + index * int(progress)) for r in rows}
        frames.append((index, frame))
    config = {"processes": dict(bindings=list(bindings), **rules)}
    return processes.inventory(frames, source, NOW, queue=queue, config=config)


class ProcessTest(unittest.TestCase):
    def test_combined_evidence(self):
        target = process()
        parent = process(21, 4, 120)
        def check(expected, *, rows=None, **options):
            with self.subTest(expected=expected, options=options):
                view = observe(rows or [target], [binding(target)], **options)
                self.assertEqual(view["rows"][-1]["verdict"], expected)
        check("candidato")
        check("sem_desligamento", rows=[parent, target])
        check("sem_pressao_ou_idade", rates=(100, 0))
        check("sem_pressao_ou_idade", rates=(0, 0), max_age_seconds=60)
        check("candidato", rates=(0, 0), max_age_seconds=59)
        check("progresso_ou_amostra_incompleta", progress=True)
        check("lease_ativo", data={"gate_lease": {"child": target}})
        for state, expected in (("succeeded", "candidato"), ("running", "lease_ativo"),
                                ("queued", "sem_desligamento")):
            view = observe([parent, target], [binding(target, task="A")], tasks={"A": task("A", state=state)})
            self.assertEqual(view["rows"][-1]["verdict"], expected)
        done = binding(target, agent_done=True)
        self.assertEqual(observe([parent, target], [done])["rows"][-1]["verdict"], "candidato")
        lease = binding(target, lease_until=(NOW + dt.timedelta(hours=1)).isoformat())
        self.assertEqual(observe([target], [lease])["rows"][0]["verdict"], "lease_ativo")
        # A sessão permanece reservada mesmo depois da saída de quem obteve o lease.
        view = observe([target], [dict(lease, pid=40), binding(target)])
        self.assertEqual(view["rows"][0]["verdict"], "lease_ativo")
        self.assertEqual(observe([target], [dict(lease, lease_until=NOW.isoformat())])
                         ["rows"][0]["verdict"], "candidato")

    def test_raw_values_decide(self):
        target = process()
        def view(rate, **rules):
            return observe([target], [binding(target)], rates=(rate, rate), **rules)["rows"][0]
        below = view(79.999)  # exibido como 80.0, mas nunca alcançou o piso
        self.assertEqual((below["verdict"], below["cpu_samples"]), ("sem_pressao_ou_idade", [80.0, 80.0]))
        self.assertEqual(view(80)["verdict"], "candidato")
        tiny = view(0.00001, max_age_seconds=1)  # um tick por intervalo não é ociosidade
        self.assertEqual(tiny["idle_seconds"], 0)

    def test_final_handle_birth_divergence(self):
        # Handle e métodos nativos em memória: nenhum processo real é aberto.
        from app.lia.coord import windows_processes
        native = object.__new__(windows_processes.Windows)
        birth = 123456
        def times(handle, created, *others):
            created._obj.value = birth + 1
            return True
        native._open, native._close, native._end = Mock(return_value=7), Mock(), Mock(return_value=True)
        native._wait, native._times = Mock(side_effect=[258, 258, 0]), times
        native._command = Mock(return_value=("a" * 64, False))
        row = dict(pid=29, birth=birth, command_sha256="a" * 64, owner="coordenacao",
                   verdict="candidato", pinned=True)
        receipt = None
        with self.assertRaisesRegex(PermissionError, "identidade ou comando divergente"):
            receipt = native.terminate(row) or "encerrado"
        self.assertIsNone(receipt)
        native._end.assert_not_called()
        native._close.assert_called_once_with(7)

    def test_never_user_or_system(self):
        target = process()
        for row, links in ((target, []), (target, [binding(target, birth=1)]),
                           (target, [binding(target, command_sha256="0"*64)]),
                           (dict(target, image="editor.exe"), [binding(target)]),
                           (dict(target, system=True), [binding(target)]),
                           (dict(target, foreign=True), [binding(target)])):
            result = observe([row], links)["rows"][0]
            self.assertIn(result["owner"], ("usuario", "sistema"))
            self.assertEqual(result["verdict"], "protegido")
            self.assertIsNone(result["command_sha256"])
        valid = observe([target], [binding(target)])["rows"][0]
        for owner in ("usuario", "sistema"):
            self.assertEqual(processes.verdict(dict(valid, owner=owner), {}), "protegido")
        clue = telemetry.divergence({}, observe([target]))["outside_queue"][0]
        self.assertTrue(clue["unverified_activity"])
        self.assertEqual(clue["verdict"], "protegido")

    def test_tree_lease_and_pid_reuse(self):
        root = process(11, 9, 500, image="claude.exe")
        shell = process(21, 11, 200, image="pwsh.exe")
        worker = process()
        attempt = {"runner_pid": 11, "runner_birth": root["birth"]}
        tasks = {"A": task("A", state="running", attempt=attempt)}
        view = observe([root, shell, worker], [binding(root, role="agente")],
                       tasks=tasks, data={"plan_lease": {"task": "A"}})
        a, b, c = view["rows"]
        self.assertEqual([r["role"] for r in view["rows"]], ["agente", "shell", "worker"])
        self.assertEqual((a["children"], b["children"], c["ancestors"]), ([21], [29], [21, 11]))
        self.assertEqual((c["agent"], c["session"], c["task"]), ("a1", "run1", "A"))
        self.assertIn("plan_lease", c["leases"])
        self.assertTrue(c["stdin"])
        self.assertIsNone(telemetry.divergence(tasks, view))
        reused = dict(shell, birth=worker["birth"]+1)
        row = observe([root, reused, worker], tasks=tasks)["rows"][-1]
        self.assertEqual((row["ancestors"], row["owner"], row["parent_dead"]), ([], "usuario", True))

    def test_divergence_cursor_stable_and_current_consumers(self):
        target = process()
        view = observe([target], [binding(target)])
        alert = telemetry.divergence({}, view)
        self.assertEqual(alert["running"], [])
        entry = alert["outside_queue"][0]
        self.assertEqual((entry["pid"], entry["ppid"], entry["age_seconds"], entry["verdict"]),
                         (29, 21, 60, "candidato"))
        projection = dict(divergence=alert, dispatch={}, proposals={}, conflicts={}, waiting={})
        first, cursor = history.digest({}, {}, [], projection=projection)
        self.assertEqual(first["items"], [alert])
        entry.update(age_seconds=80, cpu_seconds=55, cpu_percent=96)
        self.assertFalse(history.digest({}, {}, cursor, projection=projection)[0]["items"])
        entry.update(verdict="lease_ativo")
        self.assertTrue(history.digest({}, {}, cursor, projection=projection)[0]["items"])
        self.assertEqual(processes.consumers(view["rows"])["coordenacao"]["ram_bytes"][0]["pid"], 29)
        self.assertNotIn("coordenacao", processes.consumers([]))
        self.assertEqual(telemetry.divergence({"A": task("A", state="running")},
                                             {"rows": []})["without_process"], ["A"])

    def test_child_contract_and_limits(self):
        for exe in ("python", "python3", "PYTHON.EXE", "python3.exe"):
            for flags in ([], ["-I", "-B"], ["-X", "utf8"]):
                self.assertEqual(policy.child_issue(dict(argv=[exe, *flags, "-"], timeout_seconds=10)),
                                 "gate_stdin")
        for value in (None, 0, False, -1, "1", 2**32):
            self.assertEqual(policy.child_issue(dict(timeout_seconds=value)), "gate_timeout_invalido")
        self.assertIsNone(policy.child_issue(dict(argv=["python", "script.py", "-"], timeout_seconds=5)))
        self.assertEqual(resources.decision(dict(HEALTHY, age_seconds=10), resources.Limits()), "segurar")
        self.assertEqual(resources.decision(dict(HEALTHY, consumers=None), resources.Limits()), "segurar")
        self.assertEqual(resources.decision(HEALTHY, resources.Limits(vram_mib=256)), "segurar")
        for invalid in (dict(allow_terminate=1), dict(max_age_seconds=-1),
                        dict(bindings=[binding(process(), lease_until="ontem")])):
            with self.assertRaises(ValueError):
                policy.process_rules(invalid)

    def test_runner_reports_running_until_block(self):
        from tools import gate_runner as gate
        options = SimpleNamespace(command=["fixture"], limits=resources.Limits(),
                                  venv=Path.cwd(), node=Path.cwd(), evidence=Path.cwd())
        states = []
        with (patch.object(gate, "save", side_effect=lambda _, report: states.append(report["status"])),
              patch.object(gate.shutil, "which", return_value="git.exe"),
              patch.object(gate, "exclusive", side_effect=gate.Blocked("mutex ocupado")),
              patch.object(gate.engine_process, "start", side_effect=AssertionError)):
            report = gate.run(options, {})
            self.assertEqual(states, ["RUNNING"])
            self.assertEqual(report["status"], "BLOCKED")
            if os.name == "nt":
                self.assertEqual(report["reason"], "mutex ocupado")
            with self.assertRaisesRegex(gate.Blocked, "gate_stdin"):
                gate.supervise(["python3", "-"], {}, 5, {})
            with self.assertRaisesRegex(gate.Blocked, "gate_timeout_invalido"):
                gate.supervise(["python", "script.py"], {}, None, {})

    @unittest.skipUnless(os.name == "nt", "sensores Windows")
    def test_current_read_bypasses_both_caches(self):
        from app.lia import windows_graphics_pressure as gpu
        graphics = gpu.GraphicsSample(vram_available_bytes=2048 * 1024**2)
        with (patch.object(resources.host, "_cpu_percent", 99),
              patch.object(resources.host, "cpu_times", side_effect=[(0, 500, 1000), (.55, 580, 1100)]),
              patch.object(gpu, "sample", return_value=graphics) as query,
              patch.object(processes, "observe", return_value=observe([process()]))):
            # Simula a data atual da leitura, mantendo o relógio determinístico das fixtures.
            processes.observe.return_value["observed_at"] = dt.datetime.now(dt.UTC).isoformat()
            current = resources.sample(Path.cwd())
            query.assert_called_once_with(fresh=True)
        self.assertEqual((current["cpu_percent"], current["vram_mib"]), (20, 2048))
        self.assertLess(current["age_seconds"], 2)
        self.assertTrue(current["consumers"]["python"]["cpu_percent"])
        stale = dict(current, observed_at=(dt.datetime.now(dt.UTC)-dt.timedelta(minutes=1)).isoformat())
        self.assertEqual(resources.decision(stale, resources.Limits()), "segurar")

    @unittest.skipUnless(os.name == "nt", "Job e handles Windows")
    def test_controlled_windows(self):
        from app.lia import engine_process
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        guard = engine_process.owner_guard
        if guard.root is None:
            self.enterContext(patch.object(guard, "_state", None))
            guard.arm(folder / "projects", (), {}, "")
        native = processes.Windows()
        children = []
        for program in ("import time; time.sleep(15)", "import time; time.sleep(15)",
                        "import time\nend=time.monotonic()+15\nwhile time.monotonic()<end: pass"):
            child = engine_process.start([str(Path(sys.base_prefix) / "python.exe"), "-I", "-B", "-c", program],
                                         folder, engine_process.minimal_env())
            self.addCleanup(child.close)
            children.append(child)
        user, leased, loop = children
        first = native.snapshot()
        def pin(child, **extra):
            row = first[child.pid]
            self.assertEqual(row["ppid"], os.getpid())
            self.assertGreater(row["birth"], 0)
            return binding(row, command_sha256=native.command(row)[0], **extra)

        class Controlled:
            command = native.command
            def snapshot(self):
                host = native.snapshot()
                return {p.pid: dict(host[p.pid], ppid=0xfffffffe) for p in children}

        later = (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)).isoformat()
        config = {"processes": {"bindings": [pin(loop), pin(leased, session="run2", lease_until=later)],
                                "cpu_percent": 1}}
        # A leitura de módulos durante o boot é progresso observável.
        deadline = time.monotonic() + 5
        while native.snapshot()[loop.pid]["cpu_ticks"] < processes.TICKS // 5:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        view = processes.observe(source=Controlled(), config=config)
        rows = {item["pid"]: item for item in view["rows"]}
        self.assertNotIn("time.monotonic", json.dumps(view))
        self.assertEqual(rows[user.pid]["verdict"], "protegido")
        self.assertEqual(rows[leased.pid]["verdict"], "lease_ativo")
        target = rows[loop.pid]
        self.assertGreater(target["cpu_seconds"], 0)
        self.assertGreater(target["ram_bytes"], 0)
        self.assertEqual(target["verdict"], "candidato")
        with self.assertRaises(PermissionError):
            native.terminate(dict(target, command_sha256="0"*64))
        self.assertTrue(loop.is_running())
        native.terminate(target)
        self.assertFalse(loop.is_running())
        self.assertTrue(user.is_running() and leased.is_running())


if __name__ == "__main__":
    unittest.main()
