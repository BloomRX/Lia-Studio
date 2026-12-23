"""C3b sintética e C3c com raízes temporárias na bancada C0."""
import sys
from pathlib import Path

if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha

    command = [sys.executable, "tests/p05/test_kernel.py", *sys.argv[1:]]
    raise SystemExit(0 if verify_alpha.check("C3b", command) else 1)

from p05 import sandbox

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from functools import cached_property
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
import random
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import call, patch
import uuid

from app.lia import animation_authoring, kernel, lifecycle_registry, planning, resource_admission, runtime_owner, skills, storage
from p05 import c3c, c3c_delete, c4, fakes, lockdep, recovery

PID, TOKEN = "alpha", "a.0"
ARCHIVE = (PID, "archive", TOKEN, "request")
SEED = 20261219
LIMIT = 4
PROBES = ("agent", "queued_memory", "queued_persisted", "chain",
          "godot", "editor", "unreal", "parser")


def held():
    return tuple(lock.name for lock in getattr(lockdep._local, "held", ()))


class Store:
    """Mesmo formato do attach e dos recibos da C3a. Nenhum índice em disco."""

    def __init__(self, events):
        self.stage_lock = storage.OwnedRLock()
        self.events = events
        self.projects = {PID: dict(lineage="a", epoch=0, state="open"),
                         "beta": dict(lineage="b", epoch=0, state="open")}
        self.replay = {}

    def attach(self):
        return dict(projects=self.projects, replay=self.replay)

    def commit(self, pid, action, token, request_id):
        if not self.stage_lock.held_by_me() or held() != ("storage.stage_lock",):
            raise AssertionError("commit exige só L1")
        project = self.projects[pid]
        state = {"archive": "archived", "reopen": "open", "delete": "deleted", "accept-index": "open"}[action]
        if action == "accept-index":
            project["lineage"] = "reconciled"
        project.update(state=state, epoch=project["epoch"] + 1)
        new = f"{project['lineage']}.{project['epoch']}"
        record = dict(pid=pid, action=action, request_id=request_id, from_token=token,
                      to_token=new, result=dict(pid=pid, state=state, token=new))
        self.replay[pid] = [*self.replay.get(pid, []), record][-64:]
        self.events("commit")
        return record


class Activity:
    def __init__(self):
        self.active = set()
        self.jobs = set()
        self.probes = []
        self.signalled = []

    def busy(self, pid):
        self.probes.append(held())
        return bool(self.active)

    def drafts(self, pid):
        return frozenset(self.jobs)

    def cancel_drafts(self, pid, jobs):
        if held() != ("storage.stage_lock",):
            raise AssertionError("pedido de cancelamento fora de L1")
        self.jobs.difference_update(jobs)
        return [lambda: self.signalled.append((jobs, held()))]


def fixture(events=None):
    events = events or fakes.Hooks()
    k = kernel.Kernel(Store(events), Activity(), hook=events)
    k.attach()
    return k


def response(operation, *args, **kwargs):
    try:
        return 200, operation(*args, **kwargs)
    except kernel.KernelError as error:
        return error.status, error.payload


def sender(k, events):
    with k.lease(PID, "chat", lambda: events("cancel"), TOKEN) as lease:
        events("pre_probe")
        with lease.transmit():
            events("in_transmit")
            events("received")


def drain_or_done(pool, k, **options):
    # O controle pode chegar à espera ou, num mutante, confirmar imediatamente.
    # Ambos desbloqueiam o ensaio. Um watchdog nunca conta como mutante morto.
    ready = threading.Event()
    wait = k.G.wait
    observed = []

    def waiting(timeout):
        observed.append((k.stage_lock.held_by_me(), timeout))
        ready.set()
        return wait(timeout)

    k.G.wait = waiting
    future = pool.submit(response, k.transition, *ARCHIVE, **options)
    future.add_done_callback(lambda _: ready.set())
    if not ready.wait(LIMIT):
        raise TimeoutError("a transição não chegou à drenagem")
    return future, observed


def get(k):
    with k.request(), k.stage_lock:
        return k.current(PID)


class SharedRoot(unittest.TestCase):
    def setUp(self):
        self.base = sandbox.ROOT / "projects" / uuid.uuid4().hex
        self.base.mkdir()  # Herdar a ACL da bancada também no Windows.
        self.root = self.base / "root"

    def test_concurrent_open(self):
        ready = threading.Barrier(4, timeout=LIMIT)

        def open_store(i):
            ready.wait()
            return storage.Storage(self.root if i % 2 else self.root / ".." / "root")

        with ThreadPoolExecutor(4) as pool:
            first, *others = pool.map(open_store, range(4))
        for other in others:
            self.assertIs(first.stage_lock, other.stage_lock)
            self.assertIs(first.kernel, other.kernel)
            self.assertIs(first.kernel.stage_lock, other.stage_lock)

    def test_first_read_after_archive(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Shared")["id"]
        b.archive_project(pid)
        self.assertEqual(a.kernel.current(pid)["state"], "archived")

    def test_first_read_after_delete(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Removed")["id"]
        b.delete_project(pid, confirm=True)
        self.assertEqual(a.kernel.current(pid)["state"], "deleted")

    def test_confirmed_changes(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Shared")["id"]
        original = a.kernel.current(pid)
        self.assertEqual(original["state"], "open")
        self.assertEqual(b.kernel.current(pid), original)
        # Antes do primeiro registro durável não há decisão para retomar.
        with patch.object(b.kernel.registry, "_write_json", side_effect=OSError), self.assertRaises(OSError):
            b.archive_project(pid)
        self.assertEqual(a.kernel.current(pid), original)
        self.assertFalse(a.get_entry(pid)["archived"])
        a.kernel.attach()
        b.archive_project(pid)
        archived = a.kernel.current(pid)
        self.assertEqual(archived["state"], "archived")
        self.assertNotEqual(original["token"], archived["token"])
        self.assertEqual(b.kernel.current(pid), archived)
        self.assertTrue(a.get_entry(pid)["archived"])
        b.reopen_project(pid)
        reopened = a.kernel.current(pid)
        self.assertEqual(reopened["state"], "open")
        self.assertNotIn(reopened["token"], (original["token"], archived["token"]))
        self.assertEqual(b.kernel.current(pid), reopened)
        self.assertFalse(a.get_entry(pid)["archived"])

    def test_deleted_writer(self):
        a = storage.Storage(self.root)
        pid = a.create_project("Removed")["id"]
        folder = a.project_path(pid)
        b = storage.Storage(self.root)
        original = a.kernel.current(pid)
        self.assertEqual(original["state"], "open")
        a.write_doc(pid, "GDD.md", "ok")
        a.write_structured(pid, "modules.json", [{"id": "before"}], touch=False)
        with patch.object(b, "_write_index", side_effect=OSError), self.assertRaises(OSError):
            b.delete_project(pid, confirm=True)
        self.assertEqual(a.kernel.current(pid), original)
        self.assertEqual(a.read_doc(pid, "GDD.md"), "ok")
        self.assertEqual(a.read_structured(pid, "modules.json"), [{"id": "before"}])
        b.delete_project(pid, confirm=True)
        self.assertEqual(a.kernel.current(pid)["state"], "deleted")
        self.assertIsNone(a.get_entry(pid))
        self.assertFalse(folder.exists())
        with self.assertRaisesRegex(storage.StorageError, "projeto não encontrado"):
            a.write_doc(pid, "GDD.md", "late")
        with self.assertRaisesRegex(storage.StorageError, "projeto não encontrado"):
            a.write_structured(pid, "modules.json", [], touch=False)
        self.assertFalse(folder.exists())

    def test_archive_during_module_write(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Plan")["id"]
        events = []
        ready = threading.Event()
        k = a.kernel
        registry = k.registry
        with a.stage_lock, k.recovery():
            data = k.reconcile(b, initialize=True)
            project = data["projects"][pid]
            token = lifecycle_registry.token(project)
            with k.G:
                k.accepting = True
        # Só as sondas ainda são sintéticas. O adaptador e P1–P4 são reais.
        intermediate = []

        def observe_phase(phase):
            events.append(phase)
            if phase in ("P2", "P3", "P4"):
                intermediate.append((phase, b.get_entry(pid)["archived"], k.current(pid)))

        registry.hook = observe_phase
        k.activity = Activity()
        k.hook = lambda name: ready.set() if name == "after_drain_before_commit" else None

        def commit(*args):
            events.append("commit")
            return b.commit(*args)

        def observe(path, committed):
            if not committed:
                return
            events.append(path.name)
            if path.name == "modules.json":
                self.assertTrue(a.stage_lock.held_by_me())
                changes.append(pool.submit(k.transition, pid, "archive", token, "archive-plan"))
                self.assertTrue(ready.wait(LIMIT))
                self.assertEqual(k.current(pid), {"state": "closing", "token": token})
                events.append("closing")

        changes = []
        a.set_write_hook(observe)
        with patch.object(k.storage, "commit", commit), ThreadPoolExecutor(1) as pool:
            try:
                module = planning.create_module(a, pid, {"name": "Mapa"})
            except storage.ProjectTransitionError as exc:
                self.fail(f"closing interrompeu a escrita: {exc.code}")
            final = changes[0].result(LIMIT)["current"]
        # Sob L1, a revalidação já mudou o portão para committing. Só o
        # retorno do registro publica archived e avança o token no kernel.
        committing = {"state": "committing", "token": token}
        self.assertEqual(intermediate, [(phase, True, committing) for phase in ("P2", "P3", "P4")],
                         "projecao publicou o portao antes do fim do commit")
        self.assertEqual(final, {"state": "archived", "token": f"{project['lineage']}.{project['epoch'] + 1}"})
        self.assertEqual([e for e in events if e not in (storage.INDEX_FILE, storage.INDEX_FILE + ".bak")],
                         ["modules.json", "closing", "modules.json.bak", "MODULE_INDEX.md",
                          "JOURNAL.md", "commit", "P1", "P2", "P3", "P4"])
        self.assertEqual(events[events.index("commit") - 1], storage.INDEX_FILE)
        self.assertEqual(a.read_structured(pid, "modules.json"), [module])
        self.assertEqual(a.read_doc(pid, "MODULE_INDEX.md"), planning.render_module_index([module]))
        self.assertIn("Mapa", a.read_doc(pid, "JOURNAL.md"))
        self.assertTrue(a.get_entry(pid)["archived"])
        self.assertIn("Definir tarefas", a.get_entry(pid)["next_step"])

    def test_projection_is_internal(self):
        store = storage.Storage(self.root)
        pid = store.create_project("P2")["id"]
        with store.stage_lock:
            store.kernel.publish(pid, "diverged")
        projection = storage._IndexProjection(store)
        seen = []
        probe = SimpleNamespace(transition=lambda index, *args: seen.append(index))
        with store.stage_lock:
            store._commit_projection(probe, pid, "archive", "test.0", "test")
        self.assertIsInstance(seen[0], storage._IndexProjection, "P2 recebeu a fachada publica")
        fields = dict(archived=True, status="arquivado")
        with store.stage_lock:
            with self.assertRaises(lifecycle_registry.RegistryError):
                projection.update_entry(pid, name="alterado")
            with self.assertRaises(storage.ProjectTransitionError):
                store.update_entry(pid, **fields)
            try:
                projection.update_entry(pid, **fields)
            except storage.ProjectTransitionError:
                self.fail("P2 passou pela autorização pública")
            self.assertTrue(store.get_entry(pid)["archived"])
            self.assertEqual(store.kernel.current(pid)["state"], "diverged", "P2 publicou o portão")
        with self.assertRaisesRegex(AssertionError, "sem L1"):
            projection.update_entry(pid, **fields)

    def test_archived_writes(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Archived")["id"]
        b.archive_project(pid)
        try:
            a.write_doc(pid, "GDD.md", "ok")
            a.write_history(pid, "modules.json", [])
        except storage.ProjectTransitionError:
            self.fail("archived recusou escrita")
        self.assertEqual(b.read_doc(pid, "GDD.md"), "ok")
        self.assertEqual(b.kernel.current(pid)["state"], "archived")

    def test_write_after_delete_without_prior_gate(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Removed")["id"]
        path = a.project_path(pid) / "GDD.md"
        index = a._index_path.read_bytes()
        b.delete_project(pid, confirm=True)
        with self.assertRaises(storage.ProjectTransitionError, msg="caminho recriou pasta excluída"):
            a._atomic_write(path, "late")
        # A ausência da entrada ou da pasta não pode mascarar a falta do veto.
        a._index_path.write_bytes(index)
        with self.assertRaises(storage.ProjectTransitionError, msg="primeira escrita após exclusão") as error:
            a.write_doc(pid, "GDD.md", "late")
        self.assertEqual(error.exception.code, "deleted")
        self.assertFalse(path.parent.exists())

    def test_nested_path_after_delete(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Nested")["id"]
        folder = a.project_path(pid)
        path = folder / "agent_diffs" / "nested" / "change.diff"
        with b.stage_lock:
            b.kernel.publish(pid, "diverged")
        with self.assertRaises(storage.ProjectTransitionError, msg="subpasta divergente aceita") as error:
            a._atomic_write(path, "late")
        self.assertEqual(error.exception.code, "diverged")
        self.assertFalse(path.parent.exists())
        with b.stage_lock:
            b.kernel.publish(pid, "open")
        b.delete_project(pid, confirm=True)
        with self.assertRaises(storage.ProjectTransitionError, msg="subpasta excluída aceita") as error:
            a._atomic_write(path, "late")
        self.assertEqual(error.exception.code, "deleted")
        self.assertFalse(folder.exists())

    def test_structured_veto_before_mkdir(self):
        a = storage.Storage(self.root)
        b = storage.Storage(self.root)
        pid = a.create_project("Structured")["id"]
        folder = a.project_path(pid)
        index = a._index_path.read_bytes()
        b.delete_project(pid, confirm=True)
        # O índice antigo ainda resolve o caminho. O veto no replace seria tardio.
        a._index_path.write_bytes(index)
        for write in (a.write_structured, a.write_history):
            with self.assertRaises(storage.ProjectTransitionError) as error:
                write(pid, "qa.json", [])
            self.assertEqual(error.exception.code, "deleted")
            self.assertFalse(folder.exists(), "escrita estruturada recriou a pasta antes do veto")

    def test_delete_before_file_replace(self):
        a = storage.Storage(self.root)
        pid = a.create_project("Removed")["id"]
        path = a.project_path(pid) / "GDD.md"
        a.write_doc(pid, "GDD.md", "original")
        b = storage.Storage(self.root)

        def remove(target, committed):
            if target == path and not committed:
                b.delete_project(pid, confirm=True)

        a.set_write_hook(remove)
        with self.assertRaises(storage.ProjectTransitionError, msg="autorização anterior reutilizada"):
            a._atomic_write(path, "late")
        self.assertFalse(path.parent.exists())

    def test_pending_delete_rollback(self):
        a = storage.Storage(self.root)
        pid = a.create_project("Pending")["id"]
        b = storage.Storage(self.root)
        a.write_doc(pid, "GDD.md", "original")

        def interrupt(index):
            with self.assertRaises(storage.ProjectTransitionError, msg="exclusão pendente ignorada"):
                a.update_entry(pid, name="late")
            raise OSError("rollback")

        with patch.object(b, "_write_index", interrupt), self.assertRaisesRegex(OSError, "rollback"):
            b.delete_project(pid, confirm=True)
        self.assertEqual(a.read_doc(pid, "GDD.md"), "original")
        a.write_doc(pid, "GDD.md", "ok")

    def test_write_guards(self):
        a = storage.Storage(self.root)
        entry = a.create_project("Guards")
        pid = entry["id"]
        b = storage.Storage(self.root)
        root = b._root_state
        with self.assertRaisesRegex(AssertionError, "sem L1"):
            a._authorize_write(pid)
        with patch.object(b.kernel, "recovery_required", True):
            with self.assertRaises(storage.ProjectTransitionError, msg="criação durante recuperação"):
                a.create_project("Late")
        with a.stage_lock:
            for target, name, value, code in (
                (root, "pending_deletes", {pid}, "recovery_required"),
                (root, "delete_blocked", {pid}, "delete_blocked"),
                (b.kernel, "recovery_required", True, "recovery_required"),
            ):
                with patch.object(target, name, value):
                    with self.assertRaises(storage.ProjectTransitionError, msg=f"faltou {name}") as error:
                        a._authorize_write(pid)
                    self.assertEqual(error.exception.code, code)
            a._authorize_write(pid)
            b.kernel.publish(pid, "diverged")
            with self.assertRaises(storage.ProjectTransitionError, msg="faltou diverged"):
                a._authorize_write(pid)
        path = a.project_path(pid) / "GDD.md"
        revision = storage.project_revision(entry)
        for write, args in (
            (a.bind_project_source, (pid, {"engine": "test"})),
            (a.save_general, (pid, "Changed", "", revision)),
            (a.update_entry, (pid,)),
            (a.record_stage_transition, (pid, "preparation", "mvp", "", "")),
            (a.preflight_structured_write, (pid, "qa.json")),
            (a.write_structured, (pid, "qa.json", [])),
            (a.write_history, (pid, "qa.json", [])),
            (a.write_doc, (pid, "GDD.md", "late")),
            (a.recover_json, ("qa.json", pid, True)),
            (a._atomic_write, (path, "late")),
            (a.delete_project, (pid, True)),
        ):
            with self.assertRaises(storage.ProjectTransitionError, msg=write) as error:
                write(*args)
            self.assertEqual(error.exception.code, "diverged")
        self.assertEqual(a.get_entry(pid), entry)
        self.assertEqual(a.read_structured(pid, "qa.json"), [])
        self.assertEqual(a.read_doc(pid, "GDD.md"), "")
        self.assertEqual(a.list_docs(pid), [])
        self.assertEqual(list(path.parent.iterdir()), [])

    def test_isolation(self):
        first = storage.Storage(self.root)
        pid = first.create_project("Separate")["id"]
        # create_project só grava o índice. Materializar o portão antes de
        # consultar qualquer outra raiz, inclusive a recriada no mesmo caminho.
        original = first.kernel.current(pid)
        self.assertEqual(original["state"], "open")
        other = storage.Storage(self.base / "other")
        self.assertIsNot(first.stage_lock, other.stage_lock)
        self.assertIsNot(first.kernel, other.kernel)
        with self.assertRaisesRegex(kernel.KernelError, "project_not_found", msg="portão vazou entre raízes"):
            other.kernel.current(pid)
        self.assertEqual(first.kernel.current(pid), original)
        self.root.rename(self.base / "previous")
        replacement = storage.Storage(self.root)
        self.assertIsNot(first.stage_lock, replacement.stage_lock)
        self.assertIsNot(first.kernel, replacement.kernel)
        # A guarda independente do registro também recusaria archive_project.
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            first._check_root()
        with self.assertRaisesRegex(kernel.KernelError, "project_not_found"):
            replacement.kernel.current(pid)
        fresh = replacement.create_project("New")["id"]
        current = replacement.kernel.current(fresh)
        self.assertEqual(current["state"], "open")
        before = {p.name: p.read_bytes() for p in self.root.glob("lia_index.json*")}
        self.assertIn(storage.INDEX_FILE, before)
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            first.archive_project(fresh)
        self.assertEqual({p.name: p.read_bytes() for p in self.root.glob("lia_index.json*")}, before)
        self.assertEqual(replacement.kernel.current(fresh), current)
        self.assertFalse(replacement.get_entry(fresh)["archived"])
        self.assertFalse(first.stage_lock.held_by_me())

    def test_stale_root_access(self):
        old = storage.Storage(self.root)
        old.kernel.attach()
        pid = old.create_project("Old")["id"]
        self.assertEqual(old.kernel.current(pid)["state"], "open")
        with old.stage_lock:
            self.root.rename(self.base / "previous")
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                old.create_project("Late")
            self.assertFalse(self.root.exists())
            self.assertTrue(old.stage_lock.held_by_me())
        fresh = storage.Storage(self.root)
        entry = fresh.create_project("New")
        fresh.write_structured_global("lia_settings.json", {"value": "new"})
        self.assertEqual(fresh.read_structured_global("lia_settings.json"), {"value": "new"})
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            old._atomic_write(self.root / "late.txt", "Late")
        self.assertFalse((self.root / "late.txt").exists())
        with (patch.object(storage.Storage, "_json_text", side_effect=AssertionError("leitura indevida")),
              patch.object(old, "_atomic_write", side_effect=AssertionError("escrita indevida"))):
            for operation, args in (
                (old.list_projects, ()), (old.kernel.current, (pid,)),
                (old.kernel.unclean_shutdown, ()),
                (old.read_structured_global, ("lia_settings.json",)),
                (old.write_structured_global, ("lia_settings.json", {})),
                (old.inspect_json_issues, ()), (old.inspect_storage_issues, ()),
                (old.recover_json, (storage.INDEX_FILE, None, True)),
                (old.save_general, (entry["id"], "Late", "", storage.project_revision(entry))),
                (old.create_project, ("Late",)),
            ):
                with self.subTest(operation=operation.__name__):
                    with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                        operation(*args)
                    self.assertFalse(old.stage_lock.held_by_me())
        self.assertEqual([p["name"] for p in fresh.list_projects()], ["New"])
        self.assertEqual(fresh.read_structured_global("lia_settings.json"), {"value": "new"})
        self.assertFalse((self.root / "lia_lifecycle.json").exists())

    def test_raw_root_is_private(self):
        store = storage.Storage(self.root)
        self.assertEqual(vars(store)["_projects_dir"], store.projects_dir)
        with self.assertRaises(AttributeError):
            store.projects_dir = self.base

        module = Path(storage.__file__).resolve()
        app = module.parents[1]
        for path in app.rglob("*"):
            if path == module or path.suffix.lower() not in {".py", ".pyw"}:
                continue
            # Inclui acessos por atributo e por nome literal (getattr, vars).
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if (isinstance(node, ast.Attribute) and node.attr == "_projects_dir" or
                        isinstance(node, ast.Constant) and node.value == "_projects_dir"):
                    self.fail(f"raiz privada em {path.relative_to(app)}:{node.lineno}")

    def test_stale_root_readers(self):
        old = storage.Storage(self.root)
        with old.stage_lock, patch.object(skills.hub_skills, "verified_catalog", return_value=[]):
            self.assertEqual(skills.list_skills(old), [])
            self.root.rename(self.base / "previous")
            fresh = storage.Storage(self.root)
            skill = skills.create_skill(fresh, "# Nova")
            # L1 já foi adquirida antes da troca. O próprio acesso deve falhar.
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                skills.list_skills(old)
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                skills.get_skill(skill["id"], old)
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                animation_authoring.list_all(old)
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                old.projects_dir

    def test_stale_root_routes(self):
        from app import server

        old = storage.Storage(self.root)
        self.root.rename(self.base / "previous")
        fresh = storage.Storage(self.root)
        skill = skills.create_skill(fresh, "# Nova")
        clip = dict(name="Nova", duration_ms=500, loop=False, tracks={},
                    source=dict(kind="own", reference="", license=""))
        project = animation_authoring.create(fresh, clip)
        local = ("127.0.0.1", 0)
        handler = SimpleNamespace(server=SimpleNamespace(server_address=local),
                                  client_address=local, command="GET", _body={})
        with patch.object(skills.hub_skills, "verified_catalog", return_value=[]):
            for handler.path in ("/api/skills", f"/api/skills/{skill['id']}", "/api/animation",
                                 f"/api/animation/projects/{project['id']}"):
                with self.subTest(path=handler.path):
                    with server.storage.bind(fresh):
                        self.assertEqual(server.Handler._dispatch_api(handler)[1], 200)
                    with server.storage.bind(old):
                        self.assertEqual(server.Handler._dispatch_api(handler),
                                         ({"error": "storage_root_changed"}, 400))

    def test_root_check_owns_lock(self):
        store = storage.Storage(self.root)
        store.create_project("Before")

        def denied(path):
            self.assertTrue(store.stage_lock.held_by_me())
            raise PermissionError

        with patch.object(storage, "_root_key", denied):
            # Isole a aquisição de L1. A leitura do índice também valida projects_dir.
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"), store.stage_lock:
                pass
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                store.list_projects()

        def probe():
            self.assertTrue(store.stage_lock.acquire(blocking=False))
            store.stage_lock.release()

        with ThreadPoolExecutor(1) as pool:
            pool.submit(probe).result(LIMIT)

    def test_estimates_follow_store(self):
        store = storage.Storage(self.root)
        path = self.root / resource_admission.ESTIMATES_FILE
        writes = []
        store.set_write_hook(lambda target, committed: writes.append((target, committed)))
        resource_admission.learn(store, "build", 4096 * resource_admission.MIB)
        self.assertEqual(writes, [(path, False), (path, True)])
        self.assertGreater(resource_admission._read_estimates(store)["build"],
                           resource_admission.STARTUP_MIB["build"])
        self.root.rename(self.base / "previous")
        replacement = storage.Storage(self.root)
        resource_admission.learn(replacement, "test", resource_admission.MIB)
        before = path.read_bytes()
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            resource_admission.learn(store, "build", resource_admission.MIB)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(writes, [(path, False), (path, True)])

    def test_swap_in_write_hook(self):
        store = storage.Storage(self.root)
        target = self.root / "current.txt"
        store._atomic_write(target, "old")

        def swap(path, committed):
            self.assertEqual((path, committed), (target, False))
            self.root.rename(self.base / "previous")
            storage.Storage(self.root)._atomic_write(target, "new")

        store.set_write_hook(swap)
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            store._atomic_write(target, "late")
        self.assertEqual(target.read_text(), "new")
        self.assertEqual((self.base / "previous" / target.name).read_text(), "old")

    def test_direct_shutdown_marker(self):
        old = runtime_owner.Lifecycle(storage.Storage(self.root))
        old.unclean_shutdown()
        self.assertTrue(old.store._read_json(old.path)["unclean_shutdown"])
        self.root.rename(self.base / "previous")
        fresh = storage.Storage(self.root)
        fresh._write_json(old.path, {"seq": 3, "projects": {}})
        before = old.path.read_bytes()
        with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
            old.unclean_shutdown()
        self.assertEqual(old.path.read_bytes(), before)

    def test_stale_registry(self):
        old = storage.Storage(self.root)
        pid = old.create_project("Before")["id"]
        registry = lifecycle_registry.LifecycleRegistry(self.root)
        with old.stage_lock:
            initial = registry.attach(old, claim_ns=time.time_ns())
        self.assertEqual(initial["projects"][pid]["state"], "open")
        self.assertTrue(registry.path.is_file() and registry.backup.is_file())
        reference = registry.reference.read_bytes()
        self.root.rename(self.base / "previous")
        fresh = storage.Storage(self.root)
        orphan = self.root / ".lia_lifecycle.json.abcdefgh.tmp"
        fresh._atomic_write(orphan, "new")
        with fresh.stage_lock, self.assertRaisesRegex(lifecycle_registry.RegistryError, "^storage_root_changed$"):
            registry.attach(fresh, claim_ns=orphan.stat().st_mtime_ns + 1)
        self.assertEqual(list(self.root.iterdir()), [orphan])
        self.assertEqual(registry.reference.read_bytes(), reference)

    def test_stale_shutdown_with_busy_lock(self):
        old = storage.Storage(self.root)
        old.kernel.attach()
        with ThreadPoolExecutor(1) as pool, old.stage_lock:
            pool.submit(old.kernel.unclean_shutdown).result(LIMIT)
            self.assertTrue(old._read_json(self.root / "lia_lifecycle.json")["unclean_shutdown"])
            self.root.rename(self.base / "previous")
            self.root.mkdir()
            marker = pool.submit(old.kernel.unclean_shutdown)
            with self.assertRaisesRegex(storage.StorageError, "^storage_root_changed$"):
                marker.result(LIMIT)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_root_mutants(self):
        source = Path(storage.__file__).read_text(encoding="utf-8")
        always_open = ('return data["replay"][pid][-1]',
                       'record = data["replay"][pid][-1]\n        record["result"]["state"] = "open"\n        return record')
        veto = 'gate.state in ("deleted", "diverged")'
        lookup = '            gate = self.kernel._gates.get(pid)'
        cases = (
            ("private", "_ROOT_STATES.get(key)", "None", "test_concurrent_open", "is not"),
            ("global", "with _LOCK_GUARD:", "key = 0\n        with _LOCK_GUARD:",
             "test_isolation", "identical"),
            ("shared_gates", "self.kernel = _StorageKernel(store, activity=None)",
             'self.kernel = _StorageKernel(store, activity=None)\n'
             '        self.kernel._gates = globals().setdefault("_shared_gates", {})',
             "test_isolation", "portão vazou entre raízes"),
            ("path", "info.st_dev, info.st_ino)", "0, 0)", "test_isolation", "identical"),
            ("stale", "OwnedRLock(self._check_root)", "OwnedRLock()",
             "test_root_check_owns_lock", "StorageError not raised"),
            ("raw_root", "self._check_root()\n        return self._projects_dir", "return self._projects_dir",
             "test_stale_root_readers", "StorageError not raised"),
            ("identity", "if _root_key(path) == key:", "if True:",
             "test_isolation", "StorageError not raised"),
            ("always_open_archive", "return self._commit_projection(k.registry, pid, action, token, request_id)",
             'record = self._commit_projection(k.registry, pid, action, token, request_id)\n'
             '            record["result"]["state"] = "open"\n            return record',
             "test_first_read_after_archive", "'open' != 'archived'"),
            ("always_open_delete", *always_open, "test_first_read_after_delete", "'open' != 'deleted'"),
            ("archive", 'outcome = k.commit_locked(self, pid, action, token, request_id)', 'outcome = None',
             "test_confirmed_changes", "'open' != 'archived'"),
            ("delete", 'if legacy and action == "delete":', 'if legacy and action == "delete":\n                self.kernel.publish(pid, "open")',
             "test_deleted_writer", "'open' != 'deleted'"),
            ("archived", veto, 'gate.state in ("deleted", "diverged", "archived")',
             "test_archived_writes", "archived recusou escrita"),
            ("closing", veto, 'gate.state in ("deleted", "diverged", "closing")',
             "test_archive_during_module_write", "closing interrompeu a escrita"),
            ("transition_id", veto, '(gate.transition_id is not None or ' + veto + ')',
             "test_archive_during_module_write", "closing interrompeu a escrita"),
            ("deleted", veto, 'gate.state == "diverged"',
             "test_write_after_delete_without_prior_gate", "caminho recriou pasta excluída"),
            ("first_write", *always_open,
             "test_write_after_delete_without_prior_gate", "caminho recriou pasta excluída"),
            ("cached_missing", lookup,
             '            gate = vars(self).setdefault("_cache", {}).setdefault(pid, self.kernel._gates.get(pid))',
             "test_write_guards", "faltou diverged"),
            ("cached_writer", lookup,
             '            gate = vars(self).setdefault("_cache", {}).setdefault(pid, self.kernel._gates.get(pid))',
             "test_delete_before_file_replace", "autorização anterior reutilizada"),
            ("diverged", veto, 'gate.state == "deleted"', "test_write_guards", "faltou diverged"),
            ("pending", " or pid in root.pending_deletes", "", "test_write_guards", "faltou pending_deletes"),
            ("blocked", "if pid in root.delete_blocked:", "if False:", "test_write_guards", "faltou delete_blocked"),
            ("recovery", "if self.kernel.recovery_required or", "if",
             "test_write_guards", "criação durante recuperação"),
            ("raw", "self._authorize_path(path)", "pass",
             "test_write_after_delete_without_prior_gate", "caminho recriou pasta excluída"),
            ("deleted_parent", "target.is_relative_to(folder)", "target.parent == folder",
             "test_nested_path_after_delete", "subpasta excluída aceita"),
            ("indexed_parent", "root / folder in parents", "target.parent == root / folder",
             "test_nested_path_after_delete", "subpasta divergente aceita"),
            ("late_structured", "self._authorize_write(project_id)\n            proj_dir = self.project_path(project_id)\n"
             "            proj_dir.mkdir", "proj_dir = self.project_path(project_id)\n            proj_dir.mkdir",
             "test_structured_veto_before_mkdir", "recriou a pasta antes do veto"),
            ("projection_store", "registry.transition(_IndexProjection(self),", "registry.transition(self,",
             "test_projection_is_internal", "P2 recebeu a fachada publica"),
            ("public_p2", "self._store._update_entry(project_id, fields)",
             "self._store.update_entry(project_id, **fields)", "test_projection_is_internal",
             "P2 passou pela autorização pública"),
        )
        check_storage_mutants(self, source, cases)


def check_storage_mutants(test, source, cases):
    for name, old, new, oracle, reason in cases:
        with test.subTest(mutant=name):
            test.assertEqual(source.count(old), 1)
            mutant = ModuleType("app.lia.storage_mutant")
            mutant.__package__ = storage.__package__
            exec(compile(source.replace(old, new), "<mutant>", "exec"), vars(mutant))
            with patch.object(sys.modules[__name__], "storage", mutant):
                result = type(test)(oracle).run()
            test.assertFalse(result.errors or result.skipped, result.errors)
            test.assertEqual(len(result.failures), 1)
            test.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


class DurableTransitions(c3c.DurableCases, unittest.TestCase):
    projects = sandbox.ROOT / "projects"

    def test_b11_process(self):
        from app.lia import engine_process, local_server
        from app.lia.env_contract import Profile, env_for

        for point in ("before_rename", "after_rename", "P1", "P2", "P3", "P4"):
            with self.subTest(point=point):
                root = self.projects / uuid.uuid4().hex
                root.mkdir()
                command = [*sandbox.bench.BOOT, "tests/p05/test_kernel.py", "--crash", point]
                env = env_for(Profile.OS_MIN, dict(os.environ, LIA_PROJECTS_DIR=str(root)))
                result = engine_process.run_command(command, cwd=sandbox.ROOT, env=env, timeout=30)
                self.assertEqual(result.returncode, 83, result.stderr)
                with local_server.claim(root, ("127.0.0.1", 0)):
                    store = storage.Storage(root)
                    entry, = store.list_projects()
                    self.assertEqual(entry["archived"], point in ("P2", "P3", "P4"))
                    self.assertEqual(bool(list(root.glob("*.tmp"))), point == "before_rename" or
                                     (point == "after_rename" and os.name != "nt"))
                    store.kernel.attach()
                    self.assertFalse(list(root.glob("*.tmp")))
                    pid = entry["id"]
                    archived = point.startswith("P")
                    self.assertIs(store.get_entry(pid)["archived"], archived)
                    current = store.kernel.current(pid)
                    self.assertEqual(current["state"], "archived" if archived else "open")
                    if archived:
                        receipt = store.kernel._replay["crash"]
                        self.assertEqual(receipt["to_token"], current["token"])
                        replay = store.archive_project(pid, token=receipt["from_token"], request_id="crash")
                        self.assertTrue(replay["replayed"])
                        self.assertEqual(replay["result"], receipt["result"])


class Quarantine(c3c_delete.DeleteCases, unittest.TestCase):
    projects = sandbox.ROOT / "projects"

    def test_b13_process(self):
        from app.lia import engine_process, local_server
        from app.lia.env_contract import Profile, env_for

        for point in ("T0", "T1", "T2", "T3", "T4", "T5"):
            with self.subTest(point=point):
                root = self.projects / uuid.uuid4().hex
                root.mkdir()
                command = [*sandbox.bench.BOOT, "tests/p05/test_kernel.py", "--crash", point]
                env = env_for(Profile.OS_MIN, dict(os.environ, LIA_PROJECTS_DIR=str(root)))
                result = engine_process.run_command(command, cwd=sandbox.ROOT, env=env, timeout=30)
                self.assertEqual(result.returncode, 83, result.stderr)
                with local_server.claim(root, ("127.0.0.1", 0)):
                    store = storage.Storage(root)
                    data = json.loads(store.kernel.registry.path.read_bytes())
                    pid, = data["tombstones"]
                    stone = data["tombstones"][pid]
                    original, staged = Path(stone["original"]), Path(stone["staged"])
                    before = point in ("T0", "T1")
                    self.assertEqual(bool(store.get_entry(pid)), before, "indice na queda")
                    self.assertEqual(original.exists(), point == "T0", "original na queda")
                    self.assertEqual(staged.exists(), point in ("T1", "T2", "T3"), "quarentena na queda")
                    self.assertEqual(stone["phase"], {"T3": "index_removed", "T4": "index_removed",
                                                      "T5": "done"}.get(point, "staged"), "registro na queda")
                    store.kernel.attach()
                    self.assertFalse(staged.exists(), "quarentena apos attach")
                    self.assertEqual(original.exists(), before, "original apos attach")
                    self.assertEqual(bool(store.get_entry(pid)), before, "indice apos attach")
                    current = store.kernel.current(pid)
                    self.assertEqual(current["state"], "open" if before else "deleted")
                    if before:
                        self.assertEqual(store.read_doc(pid, "GDD.md"), "B13")
                        self.assertEqual(current["token"], stone["from_token"])
                        self.assertNotIn("crash", store.kernel._replay)
                    else:
                        replay = store.delete_project(pid, True, token=stone["from_token"], request_id="crash")
                        self.assertTrue(replay["replayed"])
                        self.assertEqual(replay["current"], current)
                        self.assertTrue(current["token"].endswith(".1"), "epoca repetida")
                    registry = store.kernel.registry
                    paths = (registry.path, registry.backup, registry.reference, store._index_path)
                    snapshot = [p.read_bytes() for p in paths]
                    store.kernel.attach()
                    self.assertEqual([p.read_bytes() for p in paths], snapshot, "attach nao idempotente")
                    if before:
                        store.archive_project(pid)


class ProjectRevisions(unittest.TestCase):
    """C3c-1. Revisões de projetos descartáveis na bancada C0."""

    def setUp(self):
        self.store = storage.Storage(sandbox.ROOT / "projects" / uuid.uuid4().hex)
        self.root = self.store._root_state
        self.index = self.store._index_path
        self.backup = self.store._backup_path(self.index)
        self.entry = self.store.create_project("Inicial")
        self.pid = self.entry["id"]
        self.old = storage.project_revision(self.entry)

    def current(self):
        return storage.project_revision(self.store.get_entry(self.pid))

    def conflict(self, revision):
        before = self.index.read_bytes(), self.backup.read_bytes()
        with self.assertRaises(storage.FieldError, msg="revisão vencida aceita") as caught:
            self.store.save_general(self.pid, "Inicial", "", revision)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.payload["validation"]["field"], "revision")
        self.assertEqual((self.index.read_bytes(), self.backup.read_bytes()), before)

    def test_backup(self):
        original = self.index.read_bytes()
        other = storage.Storage(self.store.projects_dir)
        saved = other.save_general(self.pid, "Novo", "", self.old)
        self.assertNotEqual(storage.project_revision(saved), self.old, "entrada ignorada")
        self.assertEqual(self.backup.read_bytes(), original)
        # Sem GET entre o commit, a cópia externa e o PUT. Até um no-op é obsoleto.
        self.index.write_bytes(self.backup.read_bytes())
        self.conflict(self.old)
        self.assertNotEqual(self.current(), self.old)
        self.assertEqual(json.loads(original)["projects"], [self.entry])

    def test_restart(self):
        token = self.store.kernel.current(self.pid)["token"]
        self.store.update_entry(self.pid, name="Alterado")
        self.index.write_bytes(self.backup.read_bytes())
        # Simular novo processo sem herdar RootState, mesmo com linhagem
        # recuperada idêntica. A primeira leitura apenas estabelece o SHA.
        with patch.object(storage, "_ROOT_STATES", {}):
            self.store = storage.Storage(self.index.parent)
            initial = self.store._root_state.nonce
            self.store.list_projects()
            self.assertEqual(self.store._root_state.nonce, initial, "primeira leitura trocou nonce")
            self.store.kernel.attach()
            root = self.store._root_state
            nonce = root.nonce
            with self.store.stage_lock:
                root.initial_lineages[self.pid] = token.split(".")[0]
            self.conflict(self.old)
            self.assertEqual(root.nonce, nonce, "primeira leitura trocou nonce")
            self.assertEqual(self.store.kernel.current(self.pid)["token"], token)
            self.assertEqual(root.index_sha, sha256(self.index.read_bytes()).digest())

    def test_attach(self):
        other = storage.Storage(self.store.projects_dir)
        token = other.kernel.current(self.pid)["token"]
        self.assertEqual(self.current(), self.old, "materializar portão mudou revisão")
        seen = {self.old}
        for _ in range(2):
            other.kernel.attach()
            new = self.current()
            self.assertNotIn(new, seen, "attach reutilizou revisão")
            self.assertEqual(other.kernel.current(self.pid)["token"], token)
            self.assertEqual(storage.project_revision(self.entry), self.old)
            seen.add(new)
        self.conflict(self.old)

    def test_bytes(self):
        original = self.index.read_bytes()
        changed = original.replace(b" ", b"\t", 1)
        self.assertNotEqual(original, changed)
        self.assertEqual(json.loads(original), json.loads(changed))
        self.index.write_bytes(changed)
        entry, = self.store.list_projects()
        rev = storage.project_revision(entry)
        self.assertNotEqual(rev, self.old, "bytes externos ignorados")
        self.assertEqual(self.current(), rev, "releitura mudou revisão")
        self.index.write_bytes(original)
        self.assertNotIn(self.current(), {self.old, rev}, "retorno aos bytes antigos")
        self.assertEqual(self.backup.read_bytes(), original)

    def test_recover(self):
        original = self.index.read_bytes()
        self.assertEqual(self.backup.read_bytes(), original)
        self.index.write_bytes(b"{")
        with patch.object(storage.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.store.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertEqual(self.entry.revision_context[1], self.root.nonce, "troca antes do replace")
        self.store.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertEqual(self.index.read_bytes(), original)
        self.conflict(self.old)
        fresh = self.current()
        self.store.write_history(self.pid, "qa.json", [])
        self.assertEqual(self.current(), fresh, "gravação alheia mudou revisão")
        (self.store.project_path(self.pid) / "qa.json").unlink()
        self.store.recover_json("qa.json", self.pid, True)
        self.assertEqual(self.current(), fresh, "recuperação alheia mudou revisão")

    def test_commit(self):
        other = storage.Storage(self.store.projects_dir)
        b = other.create_project("Outro")
        self.assertEqual(self.root.index_sha, sha256(self.index.read_bytes()).digest(), "SHA após criação")
        observed = []

        def observe(path, committed):
            if committed and path == self.index:
                observed.append((self.root.index_sha, sha256(path.read_bytes()).digest(), self.current()))
                raise OSError("após troca")

        other.set_write_hook(observe)
        with self.assertRaisesRegex(OSError, "após troca"):
            other.save_general(b["id"], "Outro nome", "", storage.project_revision(b))
        digest = sha256(self.index.read_bytes()).digest()
        self.assertEqual(observed, [(digest, digest, self.old)], "SHA ausente no gancho")
        self.assertEqual(self.current(), self.old, "outra gravação mudou revisão")
        self.assertEqual(self.root.index_sha, digest)

    def test_replace(self):
        original = self.index.read_bytes()
        changed = original + b" "

        def race(path, committed):
            if path == self.index and not committed:
                path.write_bytes(changed)

        self.store.set_write_hook(race)
        with self.assertRaises(storage.FieldError, msg="substitui bytes sem comparar") as caught:
            self.store.save_general(self.pid, "Novo", "", self.old)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.index.read_bytes(), changed)
        self.assertEqual(self.root.index_sha, sha256(original).digest())
        self.conflict(self.old)

    def test_token(self):
        original = self.index.read_bytes()
        self.store.kernel.current(self.pid)
        # Isolar o token mesmo quando os bytes coincidem, independentemente de B10m.
        with patch.object(storage, "monotonic_updated", return_value=self.entry["updated"]):
            self.store.archive_project(self.pid)
            reopened = self.store.reopen_project(self.pid)
        self.assertEqual(self.index.read_bytes(), original)
        self.assertEqual(self.root.nonce, self.entry.revision_context[1], "commit mudou nonce")
        self.assertNotEqual(self.current(), self.old, "época ignorada")
        self.assertEqual(self.current(), storage.project_revision(reopened))
        self.conflict(self.old)

    def test_lineage(self):
        other = self.store.create_project("Outro")["id"]
        first = self.store.kernel.current(self.pid)["token"]
        second = self.store.kernel.current(other)["token"]
        self.assertNotEqual(first, second, "linhagem repetida entre projetos")
        with patch.object(storage, "_ROOT_STATES", {}):
            restarted = storage.Storage(self.index.parent)
            token = restarted.kernel.current(self.pid)["token"]
        self.assertNotEqual(token, first, "linhagem repetida entre reinicios")

    def test_limits(self):
        self.assertRegex(self.old, r"\A[0-9a-f]{64}\Z")
        raw = dict(self.entry)
        legacy = sha256(json.dumps({"description": "", **raw}, sort_keys=True).encode()).hexdigest()
        self.assertEqual(storage.project_revision(raw), legacy, "contrato legado")
        self.conflict(legacy)
        for bad in (None, "0" * 63, "0" * 65, "A" * 64):
            with self.assertRaisesRegex(storage.StorageError, "revisão do projeto inválida", msg="formato aceito"):
                self.store.save_general(self.pid, "Inicial", "", bad)
        for name, description in (("x" * 121, ""), ("x", "y" * 2001)):
            with self.assertRaises(storage.StorageError, msg="limite excedido"):
                self.store.save_general(self.pid, name, description, self.old)
        saved = self.store.save_general(self.pid, "x" * 120, "y" * 2000, self.old)
        self.assertEqual(storage.project_revision(saved), self.current(), "retorno sem contexto")
        linked = self.store.bind_project_source(self.pid, {"engine": "fixture"})
        self.assertEqual(storage.project_revision(linked), self.current(), "vínculo sem contexto")

    def test_guards(self):
        # Mesmo SHA para que a guarda de renew_nonce não mascare a de track_index.
        content = self.index.read_bytes().decode()
        with ThreadPoolExecutor(1) as pool, self.store.stage_lock:
            for name, args in (("renew_nonce", ()), ("track_index", (content,)), ("entry_view", (self.entry,))):
                with self.assertRaisesRegex(AssertionError, "sem L1", msg=name):
                    pool.submit(getattr(self.root, name), *args).result(LIMIT)

    def test_l1(self):
        lock = self.store.stage_lock
        release = storage.OwnedRLock.release
        events = []

        def observe(owned):
            release(owned)
            if owned is lock and not lock.held_by_me():
                events.append("solta")

        with patch.object(storage.OwnedRLock, "release", observe):
            for op in (self.current, self.store.list_projects,
                       lambda: self.store.save_general(self.pid, "Novo", "", self.old), self.store.kernel.attach):
                events.clear()
                op()
                self.assertEqual(events, ["solta"], "posse única de L1")

    def test_revision_mutants(self):
        source = Path(storage.__file__).read_text(encoding="utf-8")
        guards = [
            (method, f'if not self.stage_lock.held_by_me():\n            raise AssertionError("{message} sem L1")',
             "pass", "test_guards", method)
            for method, message in (("renew_nonce", "troca de nonce"), ("track_index", "observação do índice"),
                                    ("entry_view", "revisão"))
        ]
        cases = (
            *guards,
            ("attach_lock", "with self.stage_lock:\n            self._lifecycle =",
             "with nullcontext():\n            self._lifecycle =", "test_l1", "recuperação sem L1"),
            ("get_lock", "@_under_stage_lock\n    def get_entry", "def get_entry", "test_l1", "revisão sem L1"),
            ("list_lock", "@_under_stage_lock\n    def list_projects", "def list_projects", "test_l1", "revisão sem L1"),
            ("split", "            self.storage._root_state.renew_nonce()",
             "        with self.stage_lock:\n            self.storage._root_state.renew_nonce()",
             "test_l1", "posse única de L1"),
            ("save_lock", "index = self._read_index()\n            matches =",
             "index = self._read_index()\n        with self.stage_lock:\n            matches =",
             "test_l1", "posse única de L1"),
            ("attach", "self.storage._root_state.renew_nonce()", "pass", "test_attach", "attach reutilizou revisão"),
            ("initial", "self.index_sha is not None and ", "", "test_restart", "primeira leitura trocou nonce"),
            ("sha", "self.index_sha != digest", "False", "test_bytes", "bytes externos ignorados"),
            ("equal", "self.index_sha != digest", "True", "test_bytes", "releitura mudou revisão"),
            ("canonical", "track_index(index.original)", "track_index(json.dumps(index, ensure_ascii=False, indent=2))",
             "test_bytes", "bytes externos ignorados"),
            ("skip_read", "self._root_state.track_index(index.original)", "pass",
             "test_backup", "revisão vencida aceita"),
            ("skip_commit", "if name == INDEX_FILE:\n                self._atomic_write(path, content, expected=",
             "if False:\n                self._atomic_write(path, content, expected=", "test_commit", "SHA após criação"),
            ("other_commit", "if name == INDEX_FILE:\n                self._atomic_write(path, content, expected=",
             "if True:\n                self._atomic_write(path, content, expected=", "test_recover", "gravação alheia"),
            ("no_compare", "expected=index.original", "expected=None",
             "test_replace", "substitui bytes sem comparar"),
            ("commit_nonce", "not committed and ", "", "test_token", "commit mudou nonce"),
            ("skip_restore", "if restored or (", "if (", "test_recover", "revisão vencida aceita"),
            ("other_restore", "self._atomic_write(path, content)\n            if name == PREFERENCES_FILE",
             "self._atomic_write(path, content, on_replace=partial(self._root_state.track_index, restored=True))\n"
             "            if name == PREFERENCES_FILE",
             "test_recover", "recuperação alheia mudou revisão"),
            ("before_replace", "os.replace(tmp, path)", "if on_replace: on_replace(content)\n            os.replace(tmp, path)",
             "test_recover", "troca antes do replace"),
            ("skip_callback", "if on_replace is not None:", "if False:", "test_commit", "SHA após criação"),
            ("late_callback", "on_replace(content)\n            if hook is not None:\n                hook(path, True)",
             "hook(path, True)\n                on_replace(content)\n            elif hook is not None:\n                hook(path, True)",
             "test_commit", "SHA ausente no gancho"),
            ("lineage", "_Gate(state, lineages[pid], 0)", "_Gate(state, uuid.uuid4().hex, 0)",
             "test_attach", "materializar portão mudou revisão"),
            ("lineage_const", "defaultdict(lambda: uuid.uuid4().hex)", 'defaultdict(lambda: "0" * 32)',
             "test_lineage", "linhagem repetida entre projetos"),
            ("token", "gate.token if gate", 'f"{gate.lineage}.0" if gate', "test_token", "época ignorada"),
            ("nonce", "(token, self.nonce)", "(token, None)", "test_attach", "attach reutilizou revisão"),
            ("entry", "(data, *context)", "tuple(context)", "test_backup", "entrada ignorada"),
            ("legacy", "if context else data", "if context else {}", "test_limits", "contrato legado"),
            ("stale", "if revision != project_revision(self._root_state.entry_view(entry)):",
             "if False:", "test_backup", "revisão vencida aceita"),
            ("short", "len(revision) != 64", "len(revision) > 64", "test_limits", "formato aceito"),
            ("long", "len(revision) != 64", "len(revision) < 64", "test_limits", "formato aceito"),
            ("alphabet", 'c not in "0123456789abcdef"', 'c not in "0123456789abcdefA"',
             "test_limits", "formato aceito"),
            ("name", "len(name.strip()) <= 120", "len(name.strip()) <= 121", "test_limits", "limite excedido"),
            ("description", "len(value) > 2000", "len(value) > 2001", "test_limits", "limite excedido"),
            ("save", 'return self._root_state.entry_view({"project_type": "game", **entry})',
             "return entry", "test_limits", "retorno sem contexto"),
            ("bind", "                    return self._root_state.entry_view(entry)",
             "                    return entry", "test_limits", "vínculo sem contexto"),
        )
        check_storage_mutants(self, source, cases)


class ProjectHTTP:
    """A mesma fronteira HTTP para o servidor real e os mutantes."""

    def setUp(self):
        from app import server

        self.server = getattr(self, "server", server)
        self.store = getattr(self, "stores", storage).Storage(sandbox.ROOT / "projects" / uuid.uuid4().hex)
        self.pid = self.store.create_project("HTTP")["id"]
        self.enterContext(self.server.storage.bind(self.store))
        self.http = self.enterContext(server.ThreadingHTTPServer(("127.0.0.1", 0), self.server.Handler))
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join, LIMIT)
        self.addCleanup(self.http.shutdown)

    def request(self, method, suffix, body=None, *, pid=None):
        return self.api_request(method, f"/api/projects/{pid or self.pid}{suffix}", body)

    def api_request(self, method, path, body, *, headers=None):
        conn = HTTPConnection(*self.http.server_address, timeout=LIMIT)
        try:
            conn.request(method, path, json.dumps(body) if body else None, headers or {})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()


class ProjectAdmissions(c4.AdmissionCases, ProjectHTTP, unittest.TestCase):
    pass


class LifecycleRecovery(recovery.RecoveryCases, ProjectHTTP, unittest.TestCase):
    pass


class AdmissionMutants(c4.CorpusCases, unittest.TestCase):
    case = ProjectAdmissions


class ServerTransitions(ProjectHTTP, unittest.TestCase):
    def test_window_routes_require_authenticated_window(self):
        # Inventário nominal do acréscimo ao pin de rotas. O bearer válido
        # atravessa a guarda externa, mas não substitui a sessão da janela.
        server = self.server
        owner = server.local_server.enroll_owner(self.store.projects_dir)
        session = self.http.desktop_session = server.DesktopSession(self.store.projects_dir)
        self.addCleanup(session.close)
        with (server.local_server.claim(self.store.projects_dir, self.http.server_address),
              patch.object(server.resource_admission, "configure")):
            server.configure_local_runtime(self.http, "127.0.0.1")
        window = {"Cookie": session.cookie_name + "=" + session.issue(123),
                  "Origin": f"http://127.0.0.1:{self.http.server_port}"}
        chat = f"/api/projects/{self.pid}/conversation"
        create = "/api/setup/accounts/create"
        routes = (
            ("GET", "/api/setup", server.agent_accounts, "discoverable"),
            ("POST", create, server.agent_accounts, "create"),
            ("POST", "/api/setup/accounts/adopt", server.agent_accounts, "adopt"),
            ("POST", "/api/consents", session, "request"),
            ("GET", "/api/consents/" + "a" * 32, session, "status"),
            ("POST", "/api/conversation/projects", server.conversation_projects, "project"),
            ("GET", chat, server.conversation_tasks, "history"),
            ("POST", chat, server.conversation_tasks, "transition"),
        )
        self.enterContext(patch.object(server.agent_runtime, "discover_clis", return_value={}))
        self.enterContext(patch.object(server.agent_accounts, "list_accounts", return_value={"accounts": []}))
        for method, path, target, operation in routes:
            with self.subTest(method=method, path=path), patch.object(target, operation, return_value={}) as handler:
                self.assertFalse(server.headless.coordinator_route(method, path.strip("/").split("/")))
                self.assertEqual(self.api_request(method, path, None)[0], 403)
                browser = {"Origin": window["Origin"], "Sec-Fetch-Site": "same-origin"}
                self.assertEqual(self.api_request(method, path, None, headers=browser)[0], 403)
                status, denied = self.api_request(method, path, None, headers={"Authorization": "Bearer " + owner})
                self.assertEqual(status, 403)
                self.assertEqual(denied["validation"]["field"], "Authorization")
                foreign = dict(window, Origin="https://fixture.invalid")
                self.assertEqual(self.api_request(method, path, None, headers=foreign)[0], 403)
                if method == "POST":
                    self.assertEqual(self.api_request(method, path, None, headers={"Cookie": window["Cookie"]})[0], 403)
                handler.assert_not_called()
                self.assertEqual(self.api_request(method, path, None, headers=window)[0], 200)
                handler.assert_called_once()

        # Exercitar a criação real na bancada. Só o diálogo nativo é simulado.
        from app.lia import windows_consent

        def post(body, path=create):
            return self.api_request("POST", path, body, headers=window)

        account = {"agent": "codex", "name": "Teste"}
        exe = sandbox.ROOT / "bin" / "codex.exe"
        exe.touch(exist_ok=True)
        with (patch.object(server.agent_runtime, "discover_clis", return_value={"codex": str(exe)}),
              patch.object(windows_consent, "confirm_in_window", return_value=None) as native):
            for invalid in ([account], {"agent": "codex"}, dict(account, confirm=True), dict(account, consent_id="?")):
                self.assertEqual(post(invalid)[0], 400)
            self.assertEqual(post(dict(account, consent_id="a" * 32))[0], 403)
            status, preview = post(account)
            self.assertEqual(status, 200, "criação sem confirmação")
            self.assertEqual((preview["state"], preview["action"]), ("preview", "create_account"))
            self.assertFalse(server.agent_accounts._load(self.store)["accounts"])
            native.assert_not_called()
            status, ticket = post({k: preview[k] for k in ("action", "subject_digest")}, "/api/consents")
            self.assertEqual(status, 200)
            prompt = session._prompt
            if prompt:
                prompt.join(LIMIT)
            native.assert_called_once()
            self.assertEqual(session.status(ticket["id"])["state"], "approved")
            approved = dict(account, consent_id=ticket["id"])
            self.assertEqual(post(dict(approved, name="Outra"))[0], 403)
            status, created = post(approved)
            self.assertEqual(status, 201)
            self.assertEqual(post(approved)[0], 403)
            self.assertEqual(set(server.agent_accounts._load(self.store)["accounts"]), {created["id"]})

    def test_delegation(self):
        with patch.object(self.store, "transition", wraps=self.store.transition) as transition:
            for action, archived in (("archive", True), ("reopen", False)):
                result = self.request("POST", "/" + action)
                self.assertEqual(result, (200, self.store.get_entry(self.pid)))
                self.assertIs(result[1]["archived"], archived)
            self.assertEqual(self.request("DELETE", ""), (400, {
                "error": "exclusão requer confirmação explícita (confirm=true)"}))
            self.assertIsNotNone(self.store.get_entry(self.pid))
            self.assertEqual(self.request("DELETE", "?confirm=TRUE"), (200, {"deleted": True}))
            self.assertIsNone(self.store.get_entry(self.pid))
            self.assertEqual(transition.call_args_list, [
                call(self.pid, "archive"), call(self.pid, "reopen"),
                call(self.pid, "delete", confirm=False), call(self.pid, "delete", confirm=True),
            ], "delegacao incompleta")

    def test_revision_restore(self):
        index = self.store._index_path
        backup = self.store._backup_path(index)
        original = index.read_bytes()
        status, data = self.request("GET", "")
        self.assertEqual(status, 200)
        entry = data["entry"]
        raw, = json.loads(original)["projects"]
        self.assertEqual(entry, dict(raw, description="", origin=None, revision=entry["revision"]))
        body = dict(name="Novo", description="Rascunho", revision=entry["revision"])
        self.assertEqual(self.request("PUT", "/general", body)[0], 200)
        self.assertEqual(backup.read_bytes(), original)
        index.write_bytes(b"{")
        self.store.recover_json(storage.INDEX_FILE, confirm=True)
        status, error = self.request("PUT", "/general", body)
        self.assertEqual(status, 409)
        self.assertEqual(error["validation"]["field"], "revision")
        self.assertIn("current", error, "409 sem versao atual")
        current = error["current"]
        self.assertNotEqual(current["revision"], entry["revision"])
        self.assertEqual(current, dict(entry, revision=current["revision"]))
        self.assertEqual(self.request("GET", "")[1]["entry"], current)
        self.assertEqual((index.read_bytes(), backup.read_bytes()), (original, original))
        status, saved = self.request("PUT", "/general", dict(body, revision=current["revision"]))
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", "")[1]["entry"], saved)

    def test_engine_precedence(self):
        original = self.store.get_entry(self.pid)
        for engine in (self.server.godot_runs, self.server.editor_runs, self.server.unreal_adapter):
            with self.subTest(engine=engine.__name__), patch.object(
                    engine, "has_active",
                    side_effect=lambda store, pid: pid == self.pid and store.stage_lock.held_by_me()):
                for method, suffix, verb in (("POST", "/archive", "arquivar"),
                                             ("DELETE", "", "excluir"), ("DELETE", "?confirm=true", "excluir")):
                    self.assertEqual(self.request(method, suffix),
                                     (400, {"error": f"encerre a engine antes de {verb} este projeto"}))
                self.assertEqual(self.store.get_entry(self.pid), original)

    def test_unknown_action(self):
        # "archiv", "delet" e "" sao substrings de uma tupla sem virgula ("archive" "delete").
        for action in ("purge", "archiv", "delet", ""):
            with self.subTest(action=action), self.assertRaises(storage.StorageError) as caught:
                self.store.transition(self.pid, action, confirm=True)
            self.assertEqual(str(caught.exception), "ação de projeto inválida")
            self.assertIsNotNone(self.store.get_entry(self.pid))
        self.assertIsNotNone(self.store.get_entry(self.pid))
        self.assertTrue(self.store.project_path(self.pid).is_dir())

    def test_b13o_contains_project(self):
        parent = self.store.project_path(self.pid)
        nested = parent / "child"
        child = self.store.create_project("child")
        self.store.project_path(child["id"]).rename(nested)
        idx = self.store._read_index()
        idx["projects"][-1].update(folder=str(nested), location=str(nested))
        self.store._write_index(idx)
        before = self.store._index_path.read_bytes()
        status, body = self.request("DELETE", "?confirm=true")
        self.assertEqual((status, body["code"]), (409, "contains_project"), "exclusao de ancestral")
        self.assertTrue(nested.is_dir())
        self.assertEqual(self.store._index_path.read_bytes(), before)

    def test_probe_and_write_share_lock(self):
        lock = self.store.stage_lock
        release = storage.OwnedRLock.release
        events = []

        def observe_release(owned):
            release(owned)
            if owned is lock and not owned.held_by_me():
                events.append("solta")

        def probe(store, pid):
            events.append("sonda" if lock.held_by_me() else "sonda sem L1")
            return False

        for action, name in (("archive", "archive_project"), ("delete", "delete_project")):
            write = getattr(self.store, name)

            def observe_write(*args, **kwargs):
                events.append("gravação" if lock.held_by_me() else "gravação sem L1")
                result = write(*args, **kwargs)
                events.append("fim")
                return result

            with self.subTest(action=action), ExitStack() as stack:
                for engine in (self.server.godot_runs, self.server.editor_runs, self.server.unreal_adapter):
                    stack.enter_context(patch.object(engine, "has_active", side_effect=probe))
                stack.enter_context(patch.object(self.store, name, side_effect=observe_write))
                stack.enter_context(patch.object(storage.OwnedRLock, "release", observe_release))
                events.clear()
                self.store.transition(self.pid, action, confirm=True)
                self.assertEqual(events, ["sonda"] * 3 + ["gravação", "fim", "solta"],
                                 "sonda e gravação fora da mesma posse de L1")

    def test_archived(self):
        module = planning.create_module(self.store, self.pid, {"name": "M"})
        task = planning.create_task(self.store, self.pid, module["id"], {"name": "T"})
        self.store.archive_project(self.pid)
        status, preview = self.request("POST", "/handoff/preview", {"module_id": module["id"], "task_id": task["id"]})
        self.assertEqual(status, 200, "preview arquivado bloqueado")
        self.assertFalse(preview["saved"])
        self.assertIn("Arquivado: sim", preview["content"])
        self.assertFalse((self.store.project_path(self.pid) / "HANDOFF.md").exists())
        route = "/agent-runs/abcdef012345/confirm-interruption"
        with patch.object(self.server.agent_runtime, "confirm_interruption", return_value={}) as confirm:
            for body in ({}, {"confirm": True}):
                status, error = self.request("POST", route, body)
                self.assertEqual((status, error.get("code")), (409, "project_archived"),
                                 "interrupcao sem guarda")
            confirm.assert_not_called()
        message = "reabra o projeto arquivado antes de registrar interrupções"
        self.assertEqual(self.server.agent_runtime.ARCHIVED_INTERRUPTION, message)
        with self.assertRaisesRegex(storage.StorageError, message):
            self.server.agent_runtime.confirm_interruption(self.store, self.pid, "abcdef012345", {"confirm": True})
        self.store.reopen_project(self.pid)
        self.assertEqual(self.request("POST", route), (400, {"error": "confirme o registro da interrupção"}))

    def test_mapping(self):
        generic = "não foi possível concluir a operação do projeto"
        for code, status, message in (
            ("project_busy", 409, "encerre a atividade do projeto antes de continuar"),
            ("restore_deferred", 409, "a restauração do índice com registro de projetos está adiada"),
            ("invalid_action", 400, generic), ("project_not_found", 404, generic),
            ("lifecycle_stale", 409, generic), ("precondition_required", 428, generic),
            ("commit_unknown", 500, generic), ("shutting_down", 503, generic),
        ):
            error = kernel.KernelError(code, status, current={"token": "interno"})
            with patch.object(self.store, "transition", side_effect=error):
                self.assertEqual(self.request("POST", "/archive"), (status, {"code": code, "error": message}),
                                 f"KernelError {code}")
        for code in ("deleted", "diverged", "delete_blocked", "recovery_required"):
            error = storage.ProjectTransitionError(code, self.pid)
            message = f"projeto não encontrado: {self.pid}" if code == "deleted" else code
            if code == "recovery_required":
                message = storage.RECOVERY_ACTION
            with patch.object(self.store, "transition", side_effect=error):
                self.assertEqual(self.request("POST", "/reopen"), (409, {"code": code, "error": message}),
                                 f"ProjectTransitionError {code}")


class ServerContract(unittest.TestCase):
    def test_routes_72cda21(self):
        from app import server

        # Base 72cda21 mais POST /api/storage/accept-index. Preservar ordem e aninhamento.
        expected = {
            # 143 + recusa de engine em projeto genérico + conversation (ramo, GET e POST).
            "api_projects": (147, "efc3d12a50cc392ffec6da505e8d3da8d892bea804fc2d8683a5eb092985a6f1"),
            # 61 + 5 rotas globais + POST /api/setup/accounts/create (6568d79).
            # test_window_routes_require_authenticated_window cobre os 8 pares
            # método/rota e exige confirmação de uso único para criar a conta.
            "_dispatch_api": (67, "b65db743d54e93129e94d0235d14da429981a73f7f825f25140ccb66111eb8ee"),
            # Origem agora é conferida também em GET. A API desktop ganhou a guarda de sessão.
            "_route_admitted": (7, "8b5b47221429dcccadd4ffc2d10eeac4f95b024a43faf6d34b90cb1782d7ce58"),
        }
        tree = ast.parse(Path(server.__file__).read_bytes())
        actual = {}
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or fn.name not in expected:
                continue
            conditions = sorted((n for n in ast.walk(fn) if isinstance(n, ast.If)), key=lambda n: n.lineno)
            rows = [f"{node.col_offset} {ast.unparse(node.test)}" for node in conditions
                    if any(isinstance(n, ast.Name) and n.id in {"method", "parts", "sub"}
                           or isinstance(n, ast.Attribute) and n.attr == "command" for n in ast.walk(node.test))]
            actual[fn.name] = len(rows), sha256("\n".join(rows).encode()).hexdigest()
        self.assertEqual(actual, expected)

    def test_server_mutants(self):
        from app import server

        source = Path(server.__file__).read_text(encoding="utf-8")
        cases = (
            ('if exc.status == 409 and current:', 'if False:', "revision_restore", "409 sem versao atual"),
            ('storage.transition(pid, "archive")', 'storage.archive_project(pid)', "delegation", "delegacao"),
            ('storage.transition(pid, "reopen")', 'storage.reopen_project(pid)', "delegation", "delegacao"),
            ('storage.transition(pid, "delete",', 'storage.delete_project(pid,', "delegation", "delegacao"),
            ('return handoff.preview(', 'return {}, 409  # ', "archived", "preview arquivado"),
            ('if method == "GET" or (method == "DELETE" and not sub):',
             'if sub[-1:] == ["confirm-interruption"] or method == "GET" or (method == "DELETE" and not sub):',
             "archived", "interrupcao sem guarda"),
            ('"project_busy": "encerre', '"busy": "encerre', "mapping", "KernelError project_busy"),
            ('"restore_deferred":', '"restore":', "mapping", "KernelError restore_deferred"),
            ('"não foi possível concluir a operação do projeto"', 'str(e)', "mapping", "KernelError invalid_action"),
            ('"error": message, "code": e.code}, e.status', '"error": message, **e.payload}, e.status',
             "mapping", "KernelError project_busy"),
            ('"error": message, "code": e.code}, e.status', '"error": message, "code": e.code}, 409',
             "mapping", "KernelError invalid_action"),
            ('except ProjectTransitionError as e:', 'except KernelError as e:', "mapping", "ProjectTransitionError deleted"),
            ('"error": str(e), "code": e.code', '"error": e.code, "code": e.code', "mapping", "ProjectTransitionError deleted"),
        )
        for old, new, oracle, reason in cases:
            with self.subTest(mutant=new):
                self.assertEqual(source.count(old), 1)
                mutant = ModuleType("app.server_mutant")
                mutant.__file__ = server.__file__
                mutant.__package__ = server.__package__
                exec(compile(source.replace(old, new), "<server-mutant>", "exec"), vars(mutant))
                case = ServerTransitions("test_" + oracle)
                case.server = mutant
                result = case.run()
                self.assertFalse(result.errors or result.skipped, result.errors)
                self.assertEqual(len(result.failures), 1)
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


class Races(unittest.TestCase):
    def test_b3u_transmitting(self):
        events = fakes.Hooks()
        k = fixture(events)
        arrived, release = events.pause("in_transmit")
        with ThreadPoolExecutor(2) as pool:
            effect = pool.submit(response, sender, k, events)
            # Se um mutante esperar, o envio termina nessa espera e o contexto
            # sai antes da revalidação. Não depender de uma janela de 50 ms.
            events.actions["after_drain_before_commit"] = lambda: effect.result(LIMIT)
            try:
                self.assertTrue(arrived.wait(LIMIT))
                change, waits = drain_or_done(pool, k)
            finally:
                release.set()
            self.assertEqual(effect.result(LIMIT)[0], 200)
            self.assertEqual(change.result(LIMIT), (409, {"code": "inflight"}),
                             "arquivamento sem consentimento durante envio")
        self.assertFalse(waits, "sem consentimento não há drenagem do lease")
        self.assertEqual([name for _, name in events.events],
                         ["pre_probe", "between_check_and_send", "in_transmit", "received"])
        self.assertEqual(k.current(PID), {"state": "open", "token": TOKEN})
        self.assertEqual((k.seq, k.storage.replay), (0, {}))
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)

    def test_b3u_exit_during_probe(self):
        for consent in (False, True):
            with self.subTest(consent=consent), ExitStack() as context:
                k = fixture()
                signals = []
                lease = context.enter_context(k.lease(PID, "preview", lambda: signals.append(held())))
                context.enter_context(lease.transmit())

                def finish(pid):
                    if not lease.revoked:
                        self.assertFalse(held())
                        self.assertEqual(k.current(pid)["state"], "closing")
                        context.close()
                    return False

                with patch.object(k.activity, "busy", finish):
                    outcome = response(k.transition, *ARCHIVE, consent)
                self.assertFalse(signals, "callback de lease já encerrado")
                if consent:
                    self.assertEqual(outcome[0], 200)
                else:
                    self.assertEqual(outcome, (409, {"code": "inflight"}))
                    self.assertEqual((k.seq, k.storage.replay), (0, {}))
                    self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)

    def race(self, pool, point):
        events = fakes.Hooks()
        k = fixture(events)
        late = point == "after_drain_before_commit"
        arrived, release = events.pause("pre_probe" if late else point)
        drained, commit = events.pause(point) if late else (None, None)
        effect = pool.submit(response, sender, k, events)
        try:
            self.assertTrue(arrived.wait(LIMIT))
            if point == "pre_probe":
                status, _ = response(k.transition, *ARCHIVE, True)
                release.set()
            elif late:
                change = pool.submit(response, k.transition, *ARCHIVE, True)
                self.assertTrue(drained.wait(LIMIT))
                release.set()
                effect.result(LIMIT)
                commit.set()
                status, _ = change.result(LIMIT)
            else:
                change, _ = drain_or_done(pool, k, cancel_inflight=True)
                release.set()
                status, _ = change.result(LIMIT)
            sent, result = effect.result(LIMIT)
        finally:
            release.set()
            if late:
                commit.set()
        marks = [n for n, name in events.events if name == "received"]
        commits = [n for n, name in events.events if name == "commit"]
        self.assertEqual((status, len(commits)), (200, 1))
        self.assertFalse(any(n > commits[0] for n in marks), "recebimento após o commit")
        if sent == 409:
            self.assertEqual(marks, [], "recusa com recebimento")
            self.assertEqual(result, {"code": "refused", "transmitted": False})
        refused = point == "pre_probe" or late
        self.assertEqual((sent, len(marks)), (409, 0) if refused else (200, 1))
        self.assertEqual(k.current(PID)["state"], "archived")

    def test_b4u(self):
        points = ["pre_probe", "between_check_and_send", "in_transmit", "after_drain_before_commit"] * 75
        random.Random(SEED).shuffle(points)
        with ThreadPoolExecutor(2) as pool:
            for index, point in enumerate(points):
                with self.subTest(iteration=index, point=point):
                    self.race(pool, point)

    def test_b4u_pre_probe(self):
        with ThreadPoolExecutor(2) as pool:
            self.race(pool, "pre_probe")

    def test_b4u_between_check_and_send(self):
        with ThreadPoolExecutor(2) as pool:
            self.race(pool, "between_check_and_send")

    def stuck(self, seconds, deadline):
        events = fakes.Hooks()
        k = fixture(events)
        arrived, release = threading.Event(), threading.Event()

        def block():
            arrived.set()
            release.wait(seconds)

        events.actions["in_transmit"] = block
        with ThreadPoolExecutor(2) as pool:
            effect = pool.submit(response, sender, k, events)
            try:
                self.assertTrue(arrived.wait(LIMIT))
                start = time.monotonic()
                change, waits = drain_or_done(pool, k, deadline_total=deadline, cancel_inflight=True)
                before = time.monotonic()
                snapshot = get(k)
                latency = time.monotonic() - before
                status, result = change.result(deadline + .5)
                elapsed = time.monotonic() - start
                state = k.current(PID)
                self.assertFalse(effect.done())
                if seconds == 10:
                    print(f"B5u | GET {latency * 1000:.2f} ms | transição {elapsed:.3f} s | {status} {result}")
                    effect.result(seconds + 1)
            finally:
                release.set()
            self.assertEqual(effect.result(LIMIT)[0], 200)
        names = [name for _, name in events.events]
        if "commit" in names:
            self.assertLess(names.index("received"), names.index("commit"), "commit durante o envio")
        self.assertLess(latency, .2, "GET bloqueado pela transição")
        self.assertEqual(snapshot["state"], "closing")
        self.assertTrue(waits)
        for owned, delay in waits:
            self.assertFalse(owned, "drenagem sob L1")
            self.assertGreater(delay, 0)
            self.assertLessEqual(delay, deadline)
        self.assertGreaterEqual(elapsed, deadline - .02)
        self.assertLessEqual(elapsed, deadline + .5)
        self.assertEqual((status, result), (409, {"code": "effect_in_progress", "uncertain": True}))
        self.assertEqual(state, {"state": "open", "token": TOKEN})
        self.assertEqual(names.count("cancel"), 1)
        self.assertNotIn("commit", names)
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)
        self.assertEqual(k.current(PID)["state"], "archived")

    def test_b5u(self):
        self.stuck(10, 5)

    def test_b5u_same_tick(self):
        # No mesmo tick, (8192 + .45) - 8192 excede .45. Só o relógio
        # do kernel é controlado. A espera da Condition e o GET são reais.
        with fakes.Clock(start=8192).inject(kernel):
            self.stuck(2, .45)

    def test_b17u_active(self):
        for probe in PROBES:
            with self.subTest(probe=probe):
                k = fixture()
                k.activity.active.add(probe)
                with k.lease(PID, "chat", lambda: self.fail("cancelamento com sonda ativa")):
                    self.assertEqual(response(k.transition, *ARCHIVE, True),
                                     (409, {"code": "project_busy"}))
                self.assertEqual(k.current(PID)["state"], "open")
                self.assertFalse(k.storage.replay)

    def test_b17u_after_drain(self):
        with ThreadPoolExecutor(1) as pool:
            for probe in PROBES:
                events = fakes.Hooks()
                k = fixture(events)
                arrived, release = events.pause("after_drain_before_commit")
                change = pool.submit(response, k.transition, *ARCHIVE)
                try:
                    self.assertTrue(arrived.wait(LIMIT))
                    k.activity.active.add(probe)
                finally:
                    release.set()
                self.assertEqual(change.result(LIMIT), (409, {"code": "project_busy"}),
                                 f"sonda tardia ignorada ({probe})")
                self.assertEqual(k.activity.probes, [(), ("storage.stage_lock",)])
                self.assertEqual(k.current(PID)["state"], "open")
                self.assertFalse(k.storage.replay)

    def test_b17u_draft(self):
        k = fixture()
        k.activity.jobs.add("draft")
        signals = []
        with k.lease(PID, "draft-job", lambda: signals.append(held())) as lease:
            self.assertEqual(response(k.transition, *ARCHIVE), (409, {"code": "inflight"}))
            self.assertEqual(response(k.transition, *ARCHIVE, "false"), (409, {"code": "inflight"}))
            self.assertFalse(k.activity.signalled or signals or lease.revoked)
            self.assertEqual(response(k.transition, *ARCHIVE, True)[0], 200)
            self.assertTrue(lease.revoked)
        self.assertEqual(signals, [()], "lease sem sinal de cancelamento")
        self.assertEqual(k.activity.signalled, [({"draft"}, ())])



class Invariants(unittest.TestCase):
    def setUp(self):
        self.k = fixture()

    @cached_property
    def root(self):
        root = sandbox.ROOT / "projects" / uuid.uuid4().hex
        root.mkdir()  # Herdar a ACL da raiz descartável da C0 no Windows.
        return root

    @contextmanager
    def refuses(self, code, status=409):
        with self.assertRaises(kernel.KernelError, msg=f"faltou {code}") as failure:
            yield
        self.assertEqual((failure.exception.status, failure.exception.code), (status, code))

    def test_owned_rlock(self):
        first = storage.Storage(self.root)
        second = storage.Storage(self.root)
        lock = first.stage_lock
        self.assertIs(lock, second.stage_lock)
        self.assertFalse(lock.held_by_me())

        def contend():
            self.assertFalse(lock.held_by_me())
            self.assertFalse(lock.acquire(blocking=False))
            self.assertFalse(lock.acquire(timeout=.01))
            with self.assertRaises(RuntimeError):
                lock.release()
            self.assertFalse(lock.held_by_me())

        with ThreadPoolExecutor(1) as pool, lock:
            with lock:
                self.assertTrue(lock.held_by_me())
            self.assertTrue(lock.held_by_me())
            pool.submit(contend).result(LIMIT)
            self.assertTrue(lock.held_by_me())
        self.assertFalse(lock.held_by_me())

    def test_write_hook(self):
        first = storage.Storage(self.root)
        other = storage.Storage(self.root / "other")
        target = self.root / "background.txt"
        seen = []

        def on_write(path, committed):
            if path.name == "veto":
                raise storage.StorageError("recusado")
            seen.append((path, committed))
            self.k.on_write(path, committed)

        first.set_write_hook(on_write)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(first._atomic_write, target, "inicial").result(LIMIT)
        self.assertEqual(seen, [(target, False), (target, True)])
        self.assertEqual(self.k.seq, 1)
        with self.assertRaises(storage.StorageError):
            first._atomic_write(self.root / "absent" / "veto", "")
        self.assertFalse((self.root / "absent").exists())
        with patch.object(storage.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            first._atomic_write(target, "falha")
        self.assertEqual(target.read_text(), "inicial")
        self.assertEqual(seen[-1], (target, False))
        other._atomic_write(other.projects_dir / "isolado", "ok")
        storage.Storage._atomic_write(self.root / "static", "ok")
        self.assertEqual(self.k.seq, 1)

    def test_reentrant(self):
        k = self.k
        with k.lease(PID, "preview", lambda: None) as lease, k.stage_lock, k.stage_lock:
            with self.refuses("transition_under_stage_lock", 500):
                k.transition(*ARCHIVE)
            with self.assertRaisesRegex(AssertionError, "transmissão sob L1"):
                with lease.transmit():
                    pass
            self.assertFalse(lease.transmitting)
        self.assertEqual(k.current(PID)["state"], "open")

    def test_cleanup_and_shutdown(self):
        k = self.k
        with self.assertRaises(OSError), k.request(), k.admit(PID, "mutation", TOKEN):
            self.assertEqual(k.global_inflight, 1)
            self.assertFalse(held())
            raise OSError
        self.assertEqual((k.global_inflight, k.seq), (0, 1))
        with k.lease(PID, "chat", lambda: None) as lease:
            with self.assertRaises(OSError), lease.transmit():
                self.assertTrue(lease.transmitting)
                self.assertFalse(held())
                raise OSError
            self.assertFalse(lease.transmitting, "envio ficou marcado")
            self.assertEqual(response(k.transition, *ARCHIVE), (409, {"code": "inflight"}))
        with self.refuses("refused"), lease.transmit():
            pass
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)
        signals = []
        with k.lease("beta", "chat", lambda: signals.append(held())) as active:
            k.close_admissions()
            k.cancel_leases()
            with self.refuses("shutting_down", 503), active.transmit():
                pass
        self.assertEqual(signals, [()])
        for cm in (k.request(), k.admit("beta", "mutation"), k.lease("beta", "preview", lambda: None)):
            with self.refuses("shutting_down", 503), cm:
                pass
        with self.refuses("shutting_down", 503):
            k.transition(*ARCHIVE)

    def test_reopen_revokes_old_lease(self):
        k = self.k
        with k.lease(PID, "chat", lambda: None) as lease:
            k.transition(*ARCHIVE, True)
            with self.refuses("project_archived"), k.admit(PID, "mutation"):
                pass
            k.transition(PID, "reopen", "a.1", "second")
            with self.refuses("refused"), lease.transmit():
                pass
        with self.refuses("lifecycle_stale"), k.admit(PID, "mutation", TOKEN):
            pass
        k.transition(PID, "delete", "a.2", "delete")
        with self.refuses("deleted"), k.lease(PID, "preview", lambda: None):
            pass
        with self.refuses("deleted"):
            k.transition(PID, "reopen", "a.3", "new")

    def test_replay(self):
        k = self.k
        for token, rid in ((None, "x"), (TOKEN, "")):
            with self.refuses("precondition_required", 428):
                k.transition(PID, "archive", token, rid)
        first = k.transition(*ARCHIVE)
        k.transition(PID, "reopen", "a.1", "second")
        self.assertEqual(k.seq, 2)
        restarted = kernel.Kernel(k.storage, Activity())
        restarted.attach()
        for instance in (k, restarted):
            result = instance.transition(*ARCHIVE)
            self.assertTrue(result["replayed"])
            self.assertEqual(result["result"], first["result"])
            self.assertEqual(result["current"], {"state": "open", "token": "a.2"})
            for pid, action, token in ((PID, "delete", TOKEN), (PID, "archive", "a.2"),
                                       ("beta", "archive", TOKEN)):
                with self.refuses("idempotency_conflict"):
                    instance.transition(pid, action, token, "request")
            with self.refuses("lifecycle_stale"):
                instance.transition(PID, "archive", TOKEN, "new")

    def test_accept_index_only_from_diverged(self):
        store = Store(fakes.Hooks())
        store.projects[PID]["state"] = "diverged"
        k = kernel.Kernel(store, Activity())
        k.attach()
        with self.refuses("diverged"):
            k.transition(*ARCHIVE)
        outcome = k.transition(PID, "accept-index", TOKEN, "sync")
        self.assertEqual(outcome["current"], {"state": "open", "token": "reconciled.1"})
        with self.refuses("lifecycle_stale"):
            k.transition(*ARCHIVE)

    @contextmanager
    def detached_worker(self, *, cooperative=True):
        k = self.k
        started, finish = threading.Event(), threading.Event()
        signals = []

        def cancel():
            signals.append(held())
            if cooperative:
                finish.set()

        def send(lease):
            with lease.transmit():
                started.set()
                if not finish.wait(LIMIT):
                    raise TimeoutError("worker sem liberação")

        with ThreadPoolExecutor(1) as pool:
            with k.lease(PID, "draft-job", cancel) as lease:
                worker = pool.submit(send, lease)
                self.assertTrue(started.wait(LIMIT))
            try:
                self.assertTrue(lease.revoked)
                self.assertTrue(lease.transmitting)
                yield lease, signals
            finally:
                finish.set()
                worker.result(LIMIT)
        self.assertFalse(lease.transmitting)

    def test_cancel_after_lease_exit(self):
        k = self.k
        with ThreadPoolExecutor(1) as pool, self.detached_worker() as (lease, signals):
            # O sinal deve ter ocorrido antes da primeira espera ou do retorno.
            # Em caso de falha, a saída da fixture libera o worker antes do join.
            change, _ = drain_or_done(pool, k, cancel_inflight=True)
            self.assertEqual(signals, [()], "cancelamento perdido após saída do contexto")
            status, result = change.result(LIMIT)
            self.assertEqual(status, 200)
            self.assertEqual(result["current"], {"state": "archived", "token": "a.1"})
            self.assertFalse(lease.transmitting)
        self.assertEqual(k.seq, 1)

    def test_delete_with_mixed_leases(self):
        k = self.k
        active, other = [], []
        delete = (PID, "delete", TOKEN, "delete")
        with (k.lease("beta", "chat", lambda: other.append(held())) as beta,
              k.lease(PID, "preview", lambda: active.append(held())) as preview,
              self.detached_worker() as (_, worker)):
            self.assertEqual(response(k.transition, *delete, "true"), (409, {"code": "inflight"}))
            self.assertFalse(active or worker or other or preview.revoked)
            self.assertEqual(response(k.transition, *delete, True)[0], 200)
            self.assertEqual((active, worker, other), ([()], [()], []))
            self.assertTrue(preview.revoked)
            with beta.transmit():
                self.assertFalse(held())

    def test_lease_exit_does_not_unmark_a_worker(self):
        k = self.k
        with self.detached_worker(cooperative=False) as (lease, signals):
            self.assertEqual(response(k.transition, *ARCHIVE, False, .02),
                             (409, {"code": "inflight"}))
            self.assertFalse(signals)
            self.assertEqual(response(k.transition, *ARCHIVE, True, .02),
                             (409, {"code": "effect_in_progress", "uncertain": True}))
            self.assertEqual(signals, [()])
            self.assertEqual(k.current(PID), {"state": "open", "token": TOKEN})
            self.assertEqual((k.seq, k.storage.replay), (0, {}))
        with self.refuses("refused"), lease.transmit():
            pass
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)

    def test_shutdown_after_lease_exit(self):
        k = self.k
        with self.detached_worker() as (_, signals):
            k.close_admissions()
            k.cancel_leases()
            self.assertEqual(signals, [()])
        k.cancel_leases()
        self.assertEqual(signals, [()], "callback retido após o fim do envio")

    def test_error_after_lease_exit(self):
        k = self.k
        with self.assertRaisesRegex(OSError, "envio interrompido"), ExitStack() as context:
            lease = context.enter_context(k.lease(PID, "chat", lambda: self.fail("callback retido")))
            with lease.transmit():
                context.close()
                raise OSError("envio interrompido")
        self.assertFalse(lease.transmitting)
        k.cancel_leases()
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)

    def test_replay_limit(self):
        k = self.k
        for n in range(65):
            k.transition(PID, "archive" if n % 2 == 0 else "reopen", f"a.{n}", str(n))
        with self.refuses("lifecycle_stale"):
            k.transition(PID, "archive", TOKEN, "0")
        self.assertTrue(k.transition(PID, "reopen", "a.1", "1")["replayed"])

    def test_admitted_effect_and_competing_transition(self):
        k = self.k
        with ThreadPoolExecutor(1) as pool:
            with k.admit(PID, "mutation"):
                transition, waits = drain_or_done(pool, k)
                self.assertEqual(get(k)["state"], "closing")
                with self.refuses("transition_in_progress"), k.admit(PID, "late"):
                    pass
                with self.refuses("transition_in_progress"), k.lease(PID, "chat", lambda: None):
                    pass
                with self.refuses("transition_in_progress"):
                    k.transition(PID, "archive", TOKEN, "second")
                with self.refuses("idempotency_conflict"):
                    k.transition("beta", "archive", "b.0", "request")
                with k.admit("beta", "unrelated"):
                    pass
                self.assertTrue(waits)
                self.assertFalse(transition.done())
            self.assertEqual(transition.result(LIMIT)[0], 200)
        self.assertEqual(k.seq, 3)

    def test_timeout_keeps_previous_state(self):
        k = self.k
        with k.admit(PID, "mutation"):
            self.assertEqual(response(k.transition, *ARCHIVE, deadline_total=.01),
                             (409, {"code": "effect_in_progress", "uncertain": False}),
                             "commit com operação admitida")
        k.transition(*ARCHIVE)
        k.activity.active.add("chain")
        with self.refuses("project_busy"):
            k.transition(PID, "reopen", "a.1", "second")
        self.assertEqual(k.current(PID), {"state": "archived", "token": "a.1"})

    def test_l1_deadline(self):
        k = self.k
        with ThreadPoolExecutor(1) as pool, k.stage_lock:
            for jobs in (set(), {"draft"}):
                k.activity.jobs = jobs
                change = pool.submit(response, k.transition, *ARCHIVE, True, .04)
                self.assertEqual(change.result(1), (409, {"code": "transition_timeout"}))
                self.assertEqual(k.current(PID)["state"], "open")
                self.assertFalse(k.activity.signalled)

    def test_one_budget(self):
        k = self.k
        timer = fakes.Clock()
        k.activity.jobs.add("draft")
        acquire = k.stage_lock.acquire
        spent = []

        def timed(*, timeout):
            self.assertFalse(held())
            spent.append(timeout)
            return acquire(timeout=timeout)

        def barrier(point):
            self.assertFalse(held())
            if point == "after_drain_before_commit":
                timer.advance(2)

        k.hook = barrier
        with (timer.inject(kernel), patch.object(k.stage_lock, "acquire", timed),
              k.lease(PID, "preview", lambda: timer.advance(1))):
            k.transition(*ARCHIVE, True)
        self.assertEqual(spent, [4, 2], "prazo total reiniciado")

    def test_commit_unknown(self):
        k = self.k
        with (patch.object(k.storage, "commit", side_effect=OSError),
              self.assertRaises(kernel.KernelError) as error):
            k.transition(*ARCHIVE)
        self.assertEqual(error.exception.status, 500)
        self.assertEqual(error.exception.headers, {"X-Lia-Outcome": "unknown"})
        self.assertEqual(k.current(PID)["state"], "diverged", "falha de E/S reabriu o projeto")
        with self.refuses("diverged"), k.admit(PID, "mutation"):
            pass

    def test_commit_preflight_refusal(self):
        k = self.k

        def refuse(*args):
            self.assertTrue(k.stage_lock.held_by_me())
            self.assertEqual(k.current(PID)["state"], "committing")
            with self.refuses("transition_in_progress"), k.admit(PID, "late"):
                pass
            raise kernel.KernelError("contains_project")

        with patch.object(k.storage, "commit", refuse), self.refuses("contains_project"):
            k.transition(PID, "delete", TOKEN, "request")
        self.assertEqual(k.current(PID), {"state": "open", "token": TOKEN})
        self.assertFalse(k.stage_lock.held_by_me())
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)

    def test_abort_on_callback_error(self):
        k = self.k

        def cancel():
            self.assertFalse(held())
            raise RuntimeError("cancelamento")

        with k.lease(PID, "chat", cancel), self.assertRaisesRegex(RuntimeError, "cancelamento"):
            k.transition(*ARCHIVE, True)
        self.assertEqual(k.current(PID)["state"], "open")
        self.assertEqual(response(k.transition, *ARCHIVE)[0], 200)


# Corpus fechado C3b v2. Exigir o oráculo indicado, nunca erro de execução,
# travamento ou falha de compilação. O módulo mutado só existe em memória.
CORPUS = (
    ("M1", 'gate.state != "open" or self.revoked or self.transmitting', "self.transmitting",
     "Races.test_b4u_pre_probe", "recebimento após o commit"),
    ("M2", '            self.transmitting = True\n        try:\n            kernel.hook("between_check_and_send")',
     '        try:\n            kernel.hook("between_check_and_send")\n            self.transmitting = True',
     "Races.test_b4u_between_check_and_send", "recebimento após o commit"),
    ("M3", "self.inflight == 0 and not self.transmitting()", "self.inflight == 0",
     "Races.test_b5u_same_tick", "commit durante o envio"),
    ("M4", "with self.G:\n            uncertain = gate.transmitting()",
     "with self.stage_lock, self.G:\n            uncertain = gate.transmitting()",
     "Races.test_b5u_same_tick", "GET bloqueado pela transição"),
    ("M5", "if self.activity.busy(pid) or self.activity.drafts(pid) - cancelled:", "if False:",
     "Races.test_b17u_after_drain", "sonda tardia ignorada"),
    ("M20", '(record["pid"], record["action"], record["from_token"]) != identity',
     'record["pid"] != pid', "Invariants.test_replay", "faltou idempotency_conflict"),
    ("REVOKED", " or self.revoked or self.transmitting", " or self.transmitting",
     "Invariants.test_reopen_revokes_old_lease", "faltou refused"),
    ("FINALLY", "self.transmitting = False\n                if self.revoked:", "if self.revoked:",
     "Invariants.test_cleanup_and_shutdown", "envio ficou marcado"),
    ("L1", "if kernel.stage_lock.held_by_me():", "if False:",
     "Invariants.test_reentrant", "AssertionError not raised"),
    ("BUDGET", "remaining = deadline - clock()\n        if remaining", "remaining = 5\n        if remaining",
     "Invariants.test_one_budget", "prazo total reiniciado"),
    ("DIVERGED", 'gate.state = "diverged"', 'gate.state = "open"',
     "Invariants.test_commit_unknown", "falha de E/S reabriu o projeto"),
    ("INFLIGHT", "self.inflight == 0 and not self.transmitting()", "not self.transmitting()",
     "Invariants.test_timeout_keeps_previous_state", "commit com operação admitida"),
    ("CANCEL", "lease.cancel()\n        if jobs:", "pass\n        if jobs:",
     "Races.test_b17u_draft", "lease sem sinal de cancelamento"),
    ("B3", "had_leases = bool(gate.leases)",
     "had_leases = any(not lease.transmitting for lease in gate.leases)",
     "Races.test_b3u_transmitting", "arquivamento sem consentimento durante envio"),
    ("CANCEL_EXIT", "leases = tuple(gate.leases)",
     "leases = tuple(lease for lease in gate.leases if not lease.revoked)",
     "Invariants.test_cancel_after_lease_exit", "cancelamento perdido após saída do contexto"),
)


class Mutants(unittest.TestCase):
    def run_case(self, name, module):
        suite = sys.modules[__name__]
        result = unittest.TestResult()
        with patch.object(suite, "kernel", module):
            unittest.defaultTestLoader.loadTestsFromName(name, suite).run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertFalse(result.errors or result.skipped or result.unexpectedSuccesses or result.expectedFailures,
                         f"execução inválida de {name}: {result.errors}")
        return result.failures

    def test_closed_corpus(self):
        expected = {"M1", "M2", "M3", "M4", "M5", "M20", "REVOKED", "FINALLY",
                    "L1", "BUDGET", "DIVERGED", "INFLIGHT", "CANCEL", "B3", "CANCEL_EXIT"}
        self.assertEqual(len(CORPUS), len(expected))
        self.assertEqual({row[0] for row in CORPUS}, expected)
        raw = Path(kernel.__file__).read_bytes()
        source = raw.decode("utf-8").replace("\r\n", "\n")
        print("C3b v2 | SHA-256", sha256(raw).hexdigest())
        for oracle in sorted({row[3] for row in CORPUS}):
            self.assertFalse(self.run_case(oracle, kernel), f"controle positivo falhou em {oracle}")
        for name, old, new, oracle, message in CORPUS:
            with self.subTest(mutant=name):
                self.assertEqual(source.count(old), 1, "alvo ausente ou ambíguo")
                self.assertNotEqual(old, new)
                mutant = ModuleType("app.lia.kernel_mutant")
                with patch.dict(sys.modules, {mutant.__name__: mutant}):
                    exec(compile(source.replace(old, new), "<kernel-mutant>", "exec"), vars(mutant))
                    failures = self.run_case(oracle, mutant)
                self.assertEqual(len(failures), 1, f"{name} sobreviveu ou falhou mais de uma vez")
                self.assertIn(message, failures[0][1].split("AssertionError: ")[-1])
                print(f"{name} MORTO | {oracle} | {message}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--crash"]:
        from app.lia import local_server
        root = Path(os.environ["LIA_PROJECTS_DIR"])
        with local_server.claim(root, ("127.0.0.1", 0)):
            store = storage.Storage(root)
            store.kernel.attach()
            pid = store.create_project("B11")["id"]
            hooks = fakes.Hooks()
            hooks.crash(sys.argv[2], code=83)
            store.kernel.registry.hook = hooks
            if sys.argv[2].startswith("T"):
                store.write_doc(pid, "GDD.md", "B13")
                store.delete_project(pid, True, token=store.kernel.current(pid)["token"], request_id="crash")
                raise AssertionError("ponto de queda T nao atingido")
            store.archive_project(pid, token=store.kernel.current(pid)["token"], request_id="crash")
            raise AssertionError("ponto de queda nao atingido")
    unittest.main()
