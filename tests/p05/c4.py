"""C4. HTTP em loopback e projetos descartáveis da bancada C0."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
import threading
from types import ModuleType
from unittest.mock import patch

from app.lia import draft_jobs, headless, kernel, planning, runtime_policy, storage


class AdmissionCases:
    def snapshot(self):
        root = self.store.projects_dir
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def conflict(self, result, code, reason):
        status, body = result
        self.assertEqual((status, body.get("code")), (409, code), reason)
        self.assertEqual(set(body), {"code", "error"}, "diagnostico interno exposto")

    def editor_source(self):
        # find_link deve localizar o projeto pelo editor, sem source no índice.
        path = self.store.projects_dir.with_name(self.pid) / "Fixture.uproject"
        path.parent.mkdir()
        path.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        self.store.write_structured(self.pid, "editor_config.json", {
            "unreal": {"executable": "fixture.exe", "project_path": str(path)}})
        return {"path": str(path)}

    def link(self, body):
        return self.api_request("POST", "/api/headless/projects", body)

    def test_source_archived(self):
        body = self.editor_source()
        self.store.archive_project(self.pid)
        before = self.snapshot()
        self.conflict(self.link(body), "project_archived", "vinculo em arquivado")
        self.assertEqual(self.snapshot(), before, "indice alterado na recusa")
        self.assertNotIn("source", self.store.get_entry(self.pid))
        self.store.reopen_project(self.pid)
        self.assertEqual(self.link(body), (200, dict(project_id=self.pid, created=False, archived=False)))
        self.assertEqual(self.store.get_entry(self.pid)["source"], dict(engine="unreal", descriptor=body["path"]))
        # Uma origem já vinculada continua sendo apenas consulta.
        self.store.archive_project(self.pid)
        before = self.snapshot()
        self.assertEqual(self.link(body), (200, dict(project_id=self.pid, created=False, archived=True)))
        self.assertEqual(self.snapshot(), before, "consulta revinculou origem")

    def test_source_closing(self):
        body = self.editor_source()
        k = self.store.kernel
        before = self.snapshot()

        def drain(gate, deadline):
            self.assertEqual(k.current(self.pid)["state"], "closing")
            self.conflict(self.link(body), "transition_in_progress", "vinculo durante closing")
            raise kernel.KernelError("effect_in_progress")

        with k.admit(self.pid, "mutation"), patch.object(k, "_drain", drain):
            with self.assertRaisesRegex(kernel.KernelError, "effect_in_progress"):
                self.store.transition(self.pid, "archive")
        self.assertEqual(self.snapshot(), before, "closing alterou indice")
        self.assertEqual(self.link(body)[0], 200, "vinculo continuou bloqueado")

    def test_source_lease(self):
        body = self.editor_source()
        k = self.store.kernel
        before = self.snapshot()
        with k.lease(self.pid, "preview", lambda: self.fail("lease cancelado")) as lease:
            self.conflict(self.link(body), "inflight", "vinculo ignorou lease")
            with lease.transmit():
                self.conflict(self.link(body), "inflight", "vinculo durante envio")
            self.assertFalse(lease.revoked)
        self.assertEqual(self.snapshot(), before, "lease nao protegeu indice")
        writes = []

        def observe(path, committed):
            if path.name == storage.INDEX_FILE:
                with k.G:
                    writes.append((committed, k._gate(self.pid).inflight))

        self.store.set_write_hook(observe)
        try:
            self.assertEqual(self.link(body)[0], 200)
        finally:
            self.store.set_write_hook(None)
        self.assertEqual(writes, [(False, 1), (True, 1)], "vinculo fora da admissao")
        self.assertEqual(self.request("POST", "/archive")[0], 200, "vinculo reteve admissao")

    def test_example(self):
        # Arquivamento entre a criação e a primeira escrita do exemplo.
        entry = self.store.get_entry(self.pid)
        self.store.archive_project(self.pid)
        before = self.snapshot()
        with patch.object(self.store, "create_project", return_value=entry):
            self.conflict(self.api_request("POST", "/api/example", {}), "project_archived", "exemplo sem guarda")
        self.assertEqual(self.snapshot(), before)

    def test_policy(self):
        body = self.editor_source()
        self.assertEqual(self.link(body)[0], 200)
        policy = self.server.headless
        workspace = Path(body["path"]).parent
        fake = workspace / "codex.exe"
        fake.touch(mode=0o700)
        accounts = [("a" * 32, {"agent": "codex", "name": "fixture"})]
        data = dict(body, accounts=["fixture"], write_roots=["Source"], engine_actions=[])
        before = self.snapshot()
        with (patch.object(policy.project_source, "repository", return_value=str(workspace)),
              patch.object(policy, "_owner_generation", return_value=None),
              patch.object(policy.agent_accounts, "policy_accounts", return_value=accounts),
              patch.object(policy.runtime, "discover_clis", return_value={"codex": str(fake)})):
            self.store.kernel.close_admissions()
            preview = policy.development_policy(self.store, data)
            self.assertEqual(preview["state"], "preview")
            apply = dict(data, confirm=True, revision=preview["revision"])
            with self.assertRaisesRegex(kernel.KernelError, "shutting_down", msg="politica sem admissao"):
                policy.development_policy(self.store, apply)
            # Na criação, o ID só fica disponível depois de link.
            with (patch.object(policy.project_source, "find_link", return_value=None),
                  patch.object(self.store, "create_project", return_value=self.store.get_entry(self.pid))):
                new = policy.development_policy(self.store, data)
                with self.assertRaisesRegex(kernel.KernelError, "shutting_down", msg="nova politica sem admissao"):
                    policy.development_policy(self.store, dict(apply, revision=new["revision"]))
            self.assertEqual(self.snapshot(), before, "politica gravou sem admissao")
            self.store.kernel.attach()
            self.store.archive_project(self.pid)
            with self.assertRaisesRegex(kernel.KernelError, "project_archived"):
                policy.development_policy(self.store, apply)
            self.store.reopen_project(self.pid)
            self.assertEqual(policy.development_policy(self.store, apply)["project_id"], self.pid)

    def test_authorize(self):
        k = self.store.kernel
        k.attach()
        error = getattr(self, "stores", storage).ProjectTransitionError
        with patch.object(self.store._root_state, "delete_blocked", {self.pid}):
            for admission in (k.admit(self.pid, "mutation"), k.lease(self.pid, "preview", lambda: None)):
                with self.assertRaisesRegex(error, "delete_blocked", msg="admissao sem autorizacao"):
                    with admission:
                        pass

    def test_deadline(self):
        k = self.store.kernel
        token = k.current(self.pid)["token"]
        before = self.snapshot()
        with patch.object(self.store, "transition", wraps=self.store.transition) as transition:
            for budget in (0, -1):
                with self.assertRaisesRegex(kernel.KernelError, "transition_timeout", msg="prazo ignorado"):
                    k.transition(self.pid, "archive", token, "expired", deadline_total=budget)
                self.assertFalse(transition.called, "prazo esgotado delegado")
        self.assertEqual(self.snapshot(), before)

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

    def draft_task(self):
        mid = planning.create_module(self.store, self.pid, {"name": "M"})["id"]
        tid = planning.create_task(self.store, self.pid, mid, {
            "name": "T", "objective": "Teste", "files": ["one.py"]})["id"]
        (self.store.project_path(self.pid) / "one.py").write_bytes(b"x = 1")
        for cap in ("project.python.read", "model.local.infer"):
            rev = runtime_policy.snapshot(self.store, self.pid)["revision"]
            runtime_policy.change_task(self.store, self.pid, mid, tid, cap, "allow", rev, True)
        return mid, tid

    def test_draft_basexc(self):
        mid, tid = self.draft_task()
        jobs = self.server.draft_jobs
        interruption = BaseException("fixture")
        with patch.object(threading.Thread, "start", side_effect=interruption):
            with self.assertRaises(BaseException) as raised:
                jobs.start(self.store, self.pid, mid, tid, "one.py", "fake", None, True)
        self.assertIs(raised.exception, interruption, "interrupcao convertida")
        record, = jobs.list_jobs(self.store, self.pid)
        self.assertEqual(record["state"], "failed", "interrupcao deixou job ativo")
        self.assertNotIn(jobs._key(self.store, self.pid, record["id"]), jobs._active, "handle retido")
        self.assertEqual(self.request("POST", "/archive")[0], 200, "interrupcao reteve lease")

    def test_draft_job(self):
        mid, tid = self.draft_task()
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
                    "PREVIEW", "TRANSFER", "REATTACH", "SOURCE", "SOURCE_CLOSING", "SOURCE_LEASE", "SOURCE_WRITE", "EXAMPLE",
                    "POLICY", "POLICY_CREATED", "AUTHORIZE_REMOVED", "DEADLINE", "DRAFT_BASEXC", "DRAFT_RERAISE"}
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
                    elif module in (draft_jobs, headless):
                        stack.enter_context(patch.object(server, module.__name__.split(".")[-1], mutant))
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
    ("SOURCE", storage, 'self.kernel.admit(project_id, "mutation")', "nullcontext()",
     "source_archived", "vinculo em arquivado"),
    ("SOURCE_CLOSING", storage, 'with self.kernel.admit(project_id, "mutation"), self.stage_lock:',
     'with self.stage_lock:\n            if self.get_entry(project_id)["archived"]:\n                raise KernelError("project_archived")',
     "source_closing", "vinculo durante closing"),
    ("SOURCE_LEASE", storage, "if self.kernel._gate(project_id).leases:", "if False:",
     "source_lease", "vinculo ignorou lease"),
    ("SOURCE_WRITE", storage, 'with self.kernel.admit(project_id, "mutation"), self.stage_lock:',
     'with self.kernel.admit(project_id, "mutation"):\n            pass\n        with self.stage_lock:',
     "source_lease", "vinculo fora da admissao"),
    ("EXAMPLE", "server", 'with storage.kernel.admit(pid, "mutation"):', "with nullcontext():",
     "example", "exemplo sem guarda"),
    ("POLICY", headless, "if apply and existing:", "if False:", "policy", "politica sem admissao"),
    ("POLICY_CREATED", headless,
     'pid = linked["project_id"]\n            admission.enter_context(storage.kernel.admit(pid, "mutation"))',
     'pid = linked["project_id"]', "policy", "nova politica sem admissao"),
    ("AUTHORIZE_REMOVED", storage, "self.storage._authorize_write(pid)\n            self.current(pid)",
     "self.current(pid)", "authorize", "admissao sem autorizacao"),
    ("DEADLINE", storage, "if deadline_total <= 0:", "if deadline_total < 0:",
     "deadline", "prazo esgotado delegado"),
    ("DRAFT_BASEXC", draft_jobs, "except BaseException as exc:", "except Exception as exc:",
     "draft_basexc", "interrupcao deixou job ativo"),
    ("DRAFT_RERAISE", draft_jobs, "if not isinstance(exc, RuntimeError):", "if False:",
     "draft_basexc", "interrupcao convertida"),
)
