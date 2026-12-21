"""C4. HTTP em loopback e projetos descartáveis da bancada C0."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
import threading
from types import ModuleType
from unittest.mock import patch

from app.lia import draft_jobs, kernel, planning, runtime_policy, storage


class AdmissionCases:
    def snapshot(self):
        root = self.store.projects_dir
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def conflict(self, result, code, reason):
        status, body = result
        self.assertEqual((status, body.get("code")), (409, code), reason)
        self.assertEqual(set(body), {"code", "error"}, "diagnostico interno exposto")

    def test_archived_routes(self):
        self.store.archive_project(self.pid)
        before = self.snapshot()
        # Até corpos inválidos são recusados antes de entrar nos adaptadores.
        with patch.object(self.server, "api_projects", return_value={}) as called:
            for method, paths in (
                ("PUT", ("", "/general", "/docs/GDD.md", "/modules/m/tasks/t", "/agent-runtime")),
                ("POST", ("/stage", "/handoff", "/handoff/preview/save", "/forge-brief",
                          "/engine-inspection/other", "/tasks/m/t/draft", "/tasks/m/t/draft-jobs",
                          "/agent-runs", "/delegate", "/godot/runs", "/unreal/run", "/validation-sessions")),
                ("DELETE", ("/assets/resource-catalog/links/id",)),
            ):
                for path in paths:
                    self.conflict(self.request(method, path), "project_archived", "rota liberada " + path)
            called.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.request("POST", "/reopen")[0], 200)
        self.assertEqual(self.request("PUT", "/docs/GDD.md", {"content": "ok"})[0], 200)
        self.assertEqual(self.store.read_doc(self.pid, "GDD.md"), "ok")

    def test_project_recovery(self):
        self.store.write_structured(self.pid, "qa.json", [])
        self.store.archive_project(self.pid)
        path = self.store.project_path(self.pid) / "qa.json"
        path.write_bytes(b"{")
        before = self.snapshot()
        body = dict(project_id=self.pid, name="qa.json", confirm=True)
        result = self.api_request("POST", "/api/storage/recover", body)
        self.conflict(result, "project_archived", "recuperacao sem guarda")
        self.assertEqual(self.snapshot(), before)
        self.store.reopen_project(self.pid)
        self.assertEqual(self.api_request("POST", "/api/storage/recover", body)[0], 200)

    def test_reads(self):
        mod = planning.create_module(self.store, self.pid, {"name": "M"})
        task = planning.create_task(self.store, self.pid, mod["id"], {"name": "T"})
        body = dict(module_id=mod["id"], task_id=task["id"])
        self.store.archive_project(self.pid)
        before = self.snapshot()
        for method, path, data, expected in (
            ("GET", "", None, 200), ("GET", "/modules", None, 200),
            ("POST", "/handoff/preview", body, 200),
            ("POST", "/forge-brief/preview", dict(body, asset_kind="concept", request="Sol"), 200),
            ("POST", "/export", {}, 400), ("POST", "/engine-inspection", {}, 400),
            ("POST", "/engine-inspection/external", {}, 400),
        ):
            status, answer = self.request(method, path, data)
            self.assertEqual(status, expected, "leitura bloqueada " + path)
            if path.endswith("/preview"):
                self.assertFalse(answer["saved"])
        self.assertEqual(self.snapshot(), before, "leitura gravou")

    def test_closing(self):
        k = self.store.kernel
        other = self.store.create_project("B")["id"]
        arrived, resume, draining = threading.Event(), threading.Event(), threading.Event()
        actual = self.store.write_doc
        wait = k.G.wait

        def writer(pid, doc, text):
            arrived.set()
            if not resume.wait(8):
                raise TimeoutError("escrita nao liberada")
            actual(pid, doc, text)

        def observe(timeout):
            draining.set()
            return wait(timeout)

        with (patch.object(self.store, "write_doc", side_effect=writer), patch.object(k.G, "wait", observe),
              ThreadPoolExecutor(2) as pool):
            first = pool.submit(self.request, "PUT", "/docs/GDD.md", {"content": "antes"})
            try:
                self.assertTrue(arrived.wait(3))
                change = pool.submit(self.request, "POST", "/archive")
                change.add_done_callback(lambda _: draining.set())
                self.assertTrue(draining.wait(3))
                self.assertEqual(k.current(self.pid)["state"], "closing", "nao drenou")
                self.conflict(self.request("PUT", "", {"name": "tarde"}), "transition_in_progress", "nova escrita")
                self.conflict(self.request("POST", "/tasks/m/t/draft"), "transition_in_progress", "novo lease")
                self.assertEqual(self.request("GET", "/modules")[0], 200, "GET durante drenagem")
                self.assertEqual(self.request("PUT", "", {"name": "Outro"}, pid=other)[0], 200)
                self.assertFalse(change.done())
            finally:
                resume.set()
            self.assertEqual(first.result(4)[0], 200, "escritor admitido vetado")
            self.assertEqual(change.result(4)[0], 200, "commit apos drenagem")
        self.assertEqual(self.store.read_doc(self.pid, "GDD.md"), "antes")
        self.assertEqual(k.current(self.pid)["state"], "archived")

    def test_leases(self):
        k = self.store.kernel
        k.attach()
        other = type(self.store)(self.store.projects_dir)
        self.assertIs(other.kernel, k)
        before = self.snapshot()
        signals = []
        with other.kernel.lease(self.pid, "preview", lambda: signals.append(True)) as lease:
            with patch.object(self.server.godot_runs, "has_active", return_value=False) as probe:
                self.conflict(self.request("POST", "/archive"), "inflight", "lease sem envio")
                self.assertFalse(probe.called, "lease sem envio ignorado antes da sonda")
            with lease.transmit():
                self.conflict(self.request("DELETE", "?confirm=true"), "inflight", "lease transmitindo")
            self.assertFalse(lease.revoked or signals)
            self.assertEqual(self.snapshot(), before, "recusa gravou")
        self.assertEqual(self.request("POST", "/archive")[0], 200)
        self.assertEqual(self.request("DELETE", "?confirm=true")[0], 200)

    def test_first_lease(self):
        k = self.store.kernel
        other = self.store.create_project("Outro")["id"]
        token = k.current(self.pid)["token"]
        with k.lease(self.pid, "preview", lambda: self.fail("cancelamento implicito")):
            before = self.snapshot()
            with self.assertRaisesRegex(kernel.KernelError, "inflight", msg="lease ignorado no kernel"):
                k.transition(self.pid, "archive", token, "first")
            with self.assertRaisesRegex(kernel.KernelError, "inflight", msg="primeiro lease ignorado"):
                self.store.delete_project(self.pid, True)
            self.assertEqual(self.snapshot(), before, "materializou registro na recusa")
            self.assertEqual(self.request("POST", "/archive", pid=other)[0], 200)
            self.conflict(self.request("POST", "/archive"), "inflight", "lease perdido no registro")
        result = k.transition(self.pid, "archive", token, "first")
        self.assertEqual(result["current"]["state"], "archived")
        self.assertTrue(k.transition(self.pid, "archive", token, "first")["replayed"])

    def test_abort_closing(self):
        k = self.store.kernel
        with k.admit(self.pid, "mutation"):
            with patch.object(k, "_drain", side_effect=kernel.KernelError("effect_in_progress")):
                self.conflict(self.request("POST", "/archive"), "effect_in_progress", "drenagem ignorada")
            self.assertEqual(k.current(self.pid)["state"], "open", "closing retido")
            self.assertEqual(self.request("PUT", "", {"name": "ativo"})[0], 200)
        self.assertEqual(self.request("POST", "/archive")[0], 200)

    def test_locked_commit(self):
        self.store.archive_project(self.pid)
        self.store.reopen_project(self.pid)
        k = self.store.kernel
        original = self.snapshot()
        for admission in (k.admit(self.pid, "mutation"), k.lease(self.pid, "preview", lambda: None)):
            with admission:
                with self.assertRaisesRegex(kernel.KernelError, "inflight", msg="atalho de commit"):
                    self.store.archive_project(self.pid)
                self.assertEqual(self.snapshot(), original)

    def test_release(self):
        k = self.store.kernel
        with patch.object(self.store, "write_doc", side_effect=storage.StorageError("erro")):
            self.assertEqual(self.request("PUT", "/docs/GDD.md")[0], 400)
        self.assertEqual(self.request("POST", "/tasks/m/t/draft")[0], 400)
        self.assertEqual(self.request("POST", "/tasks/m/t/draft-jobs")[0], 400)
        with k.G:
            gate = k._gates[self.pid]
            self.assertFalse(gate.inflight or gate.leases, "admissao retida")
        k.close_admissions()
        self.assertEqual(self.request("PUT", "", {"name": "x"})[0], 503)
        k.attach()
        self.assertEqual(self.request("PUT", "", {"name": "x"})[0], 200, "attach nao reabriu")

    def test_draft(self):
        def preview(*args, **kwargs):
            self.assertFalse(self.store.stage_lock.held_by_me())
            return {"cancel": kwargs["cancel"] is not None,
                    "code": self.request("POST", "/archive")[1].get("code")}

        with patch.object(self.server.code_drafts, "preview", side_effect=preview):
            body = dict(path="one.py", model="fake", confirm_send=True)
            result = self.request("POST", "/tasks/m/t/draft", body)
        self.assertEqual(result, (200, {"cancel": True, "code": "inflight"}), "previa sem lease")
        self.assertEqual(self.request("POST", "/archive")[0], 200, "lease retido")

    def test_draft_job(self):
        mid = planning.create_module(self.store, self.pid, {"name": "M"})["id"]
        tid = planning.create_task(self.store, self.pid, mid, {
            "name": "T", "objective": "Teste", "files": ["one.py"]})["id"]
        (self.store.project_path(self.pid) / "one.py").write_bytes(b"x = 1")
        for cap in ("project.python.read", "model.local.infer"):
            rev = runtime_policy.snapshot(self.store, self.pid)["revision"]
            runtime_policy.change_task(self.store, self.pid, mid, tid, cap, "allow", rev, True)
        entered, release = threading.Event(), threading.Event()
        workers = []

        def hold(*args, **kwargs):
            workers.append(threading.current_thread())
            entered.set()
            release.wait(8)
            raise storage.StorageError("fixture")

        path = f"/tasks/{mid}/{tid}/draft-jobs"
        body = dict(path="one.py", model="fake", confirm_send=True)
        with patch.object(self.server.code_drafts, "preview", side_effect=hold):
            try:
                status, job = self.request("POST", path, body)
                self.assertEqual(status, 202)
                self.assertTrue(entered.wait(3))
                self.conflict(self.request("POST", "/archive"), "inflight", "job perdeu lease")
            finally:
                release.set()
                for worker in workers:
                    worker.join(4)
                    self.assertFalse(worker.is_alive())
        self.assertEqual(draft_jobs.get_job(self.store, self.pid, job["id"])["state"], "failed")
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            with self.assertRaises(storage.StorageError):
                draft_jobs.start(self.store, self.pid, mid, tid, "one.py", "fake", None, True)
        self.assertEqual(self.request("POST", "/archive")[0], 200, "falha reteve lease")


class CorpusCases:
    def test_closed_corpus(self):
        from app import server

        expected = {"MUTATION", "DELETE", "GET", "FORGE", "RECOVER", "DRAIN", "LEASE", "LOCKED", "FIRST", "ABORT",
                    "PREVIEW", "TRANSFER", "REATTACH"}
        self.assertEqual(len(CORPUS), len(expected))
        self.assertEqual({row[0] for row in CORPUS}, expected)
        for oracle in sorted({row[4] for row in CORPUS}):
            control = self.case("test_" + oracle).run()
            self.assertTrue(control.wasSuccessful() and not control.skipped and not control.expectedFailures,
                            f"controle positivo falhou: {oracle} {control.failures} {control.errors}")
        for name, target, old, new, oracle, reason in CORPUS:
            with self.subTest(mutant=name):
                module = server if target == "server" else target
                source = Path(module.__file__).read_text(encoding="utf-8")
                self.assertEqual(source.count(old), 1, "alvo ambiguo")
                self.assertNotEqual(old, new)
                mutant = ModuleType(module.__name__ + "_mutant")
                mutant.__package__ = module.__package__
                mutant.__file__ = module.__file__
                with ExitStack() as stack:
                    stack.enter_context(patch.dict(sys.modules, {mutant.__name__: mutant}))
                    exec(compile(source.replace(old, new), f"<c4-{name}>", "exec"), vars(mutant))
                    case = self.case("test_" + oracle)
                    if module is storage:
                        case.stores = mutant
                    elif module is draft_jobs:
                        stack.enter_context(patch.object(server, "draft_jobs", mutant))
                    else:
                        case.server = mutant
                    result = case.run()
                self.assertEqual(result.testsRun, 1)
                self.assertFalse(result.errors or result.skipped or result.expectedFailures
                                 or result.unexpectedSuccesses, result.errors)
                self.assertEqual(len(result.failures), 1, "mutante sobreviveu")
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


CORPUS = (
    ("MUTATION", "server", 'return storage.kernel.admit(pid, "mutation")', "return nullcontext()",
     "archived_routes", "rota liberada"),
    ("DELETE", "server", '(method == "DELETE" and not sub)', 'method == "DELETE"',
     "archived_routes", "rota liberada"),
    ("GET", "server", 'if method == "GET" or (method == "DELETE" and not sub):',
     'if method == "DELETE" and not sub:', "reads", "leitura bloqueada"),
    ("FORGE", "server", '("forge-brief", "preview"),', "", "reads", "leitura bloqueada"),
    ("RECOVER", "server", 'storage.kernel.admit(pid, "recover")', "nullcontext()",
     "project_recovery", "recuperacao sem guarda"),
    ("DRAIN", storage, 'drain = gate and gate.state == "open" and gate.inflight', "drain = False",
     "closing", "nao drenou"),
    ("LEASE", storage, "if gate and gate.leases:", "if False:", "leases", "lease sem envio"),
    ("LOCKED", storage, "if gate.leases or gate.inflight:", "if gate.inflight:",
     "locked_commit", "atalho de commit"),
    ("FIRST", storage, "if gate and (gate.inflight or gate.leases):", "if gate and gate.inflight:",
     "first_lease", "materializou registro na recusa"),
    ("ABORT", storage, "finally:\n            restore()", "finally:\n            pass",
     "abort_closing", "closing retido"),
    ("PREVIEW", "server", "return draft_jobs.reservation(storage, pid, kind)", "return nullcontext()",
     "draft", "previa sem lease"),
    ("TRANSFER", draft_jobs, "worker_scope = scope.pop_all()", "worker_scope = ExitStack()",
     "draft_job", "job perdeu lease"),
    ("REATTACH", storage, "self.accepting = True", "pass", "release", "attach nao reabriu"),
)
