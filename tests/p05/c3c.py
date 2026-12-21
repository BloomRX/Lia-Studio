"""Provas de integração da C3c-4. test_kernel fornece a raiz descartável da C0."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
import uuid

from app.lia import kernel, lifecycle_registry as reg, runtime_owner, storage


class DurableCases:
    def setUp(self):
        self.store = storage.Storage(self.projects / uuid.uuid4().hex)
        self.pid = self.store.create_project("A")["id"]
        self.k = self.store.kernel
        self.index = self.store._index_path
        self.bak = self.store._backup_path(self.index)
        self.reg = self.k.registry
        self.source = self.k.current(self.pid)["token"]

    def restart(self):
        with patch.object(storage, "_ROOT_STATES", {}):
            fresh = storage.Storage(self.index.parent)
            fresh.kernel.attach()
        return fresh

    def snapshot(self):
        return tuple(p.read_bytes() for p in (self.index, self.bak, self.reg.path,
                                               self.reg.backup, self.reg.reference))

    def confirmed(self, store, state):
        data = json.loads(self.reg.path.read_bytes())
        reference = json.loads(self.reg.reference.read_bytes())
        self.assertEqual(reference["sha256"], sha256(self.reg.path.read_bytes()).hexdigest(), "hash P4")
        self.assertEqual(reference["seq"], data["seq"], "seq P4")
        self.assertEqual(reference["projects"], data["projects"], "projetos P4")
        project = data["projects"][self.pid]
        self.assertNotIn("transition", project, "pendencia sobreviveu")
        self.assertEqual(project["state"], state, "estado persistido")
        current = store.kernel.current(self.pid)
        self.assertEqual(current, dict(state=state, token=reg.token(project)), "portao desatualizado")
        if state != "diverged":
            entry = store.get_entry(self.pid)
            self.assertEqual(reg._state(entry), state, "projecao P2")
            self.assertEqual(entry.revision_context[0], current["token"], "token da revisao")
        return current["token"]

    def test_phases(self):
        other = storage.Storage(self.store.projects_dir)
        seen = []
        def phase(point):
            self.assertTrue(other.stage_lock.held_by_me(), "fase sem L1")
            self.assertTrue(self.k.G.acquire(False), "E/S sob G")
            self.k.G.release()
            if point.startswith("P"):
                seen.append((point, other.get_entry(self.pid)["archived"], self.k.current(self.pid)))

        self.reg.hook = phase
        projected = []
        other.set_write_hook(lambda path, committed: projected.append(path) if committed else None)
        for action, target in (("archive", "archived"), ("reopen", "open")):
            seen.clear()
            token = self.k.current(self.pid)["token"]
            previous = self.index.read_bytes()
            try:
                result = getattr(other, action + "_project")(self.pid)
            except kernel.KernelError as error:
                self.fail(f"ordem P1-P4: {error.code}")
            self.assertEqual(result, other.get_entry(self.pid), "resposta legada")
            committing = dict(state="committing", token=token)
            archived = target == "archived"
            self.assertEqual(seen, [("P1", not archived, committing), ("P2", archived, committing),
                                    ("P3", archived, committing), ("P4", archived, committing)], "ordem P1-P4")
            self.assertEqual(self.bak.read_bytes(), previous, "backup P2")
            self.assertIn(self.index, projected, "instancia escritora trocada")
            projected.clear()
            expected = self.confirmed(other, target)
            self.assertEqual(expected, self.source.split(".")[0] + (".1" if archived else ".2"), "linhagem inicial")
            before = self.snapshot()
            self.assertEqual(getattr(other, action + "_project")(self.pid), result)
            self.assertEqual(self.snapshot(), before, "repeticao legada regravou")
        self.assertEqual(self.k.seq, 2, "publicacao duplicada")

    def test_b11_pending(self):
        for point in ("P1", "P2", "P3", "P4"):
            def fail(phase):
                if phase == point:
                    raise kernel.KernelError("fixture")

            self.reg.hook = fail
            with self.assertRaises(kernel.KernelError) as error:
                self.store.archive_project(self.pid, token=self.source, request_id="b11")
            self.assertEqual((error.exception.code, error.exception.status), ("commit_unknown", 500), "erro apos P1")
            self.assertTrue(self.k.recovery_required, "raiz liberada apos falha")
            self.assertEqual(self.k.current(self.pid)["state"], "diverged", "falha reabriu portao")
            self.assertFalse(self.k._pending, "reserva vazou")
            self.assertEqual(self.store.get_entry(self.pid)["archived"], point != "P1")
            with self.assertRaisesRegex(storage.ProjectTransitionError, "recovery_required", msg="escrita incerta"):
                self.store.create_project("B")
            with patch.object(self.k, "commit_locked", return_value=None):
                with self.assertRaisesRegex(storage.ProjectTransitionError, "recovery_required", msg="transicao incerta"):
                    self.store.accept_index(self.pid, self.source, "late")
            fresh = self.restart()
            token = self.confirmed(fresh, "archived")
            self.assertEqual(token, self.source.split(".")[0] + ".1", "epoca duplicada")
            before = self.snapshot()
            fresh.kernel.attach()
            self.assertIn("b11", fresh.kernel._replay, "replay nao restaurado")
            result = fresh.archive_project(self.pid, token=self.source, request_id="b11")
            self.assertTrue(result["replayed"], "replay repetiu P1")
            self.assertEqual(result["result"]["token"], token)
            self.assertEqual(self.snapshot(), before, "retomada nao idempotente")
            if point != "P4":
                self.setUp()

    def test_b11_rename(self):
        for point in ("before_rename", "after_rename"):
            def fail(phase):
                if phase == point:
                    raise OSError(point)

            self.reg.hook = fail
            with self.assertRaisesRegex(OSError, point):
                self.store.archive_project(self.pid)
            self.assertEqual(self.reg.path.exists(), point == "after_rename", "rename exclusivo")
            orphan = self.reg.path.with_name(".lia_lifecycle.json.abcdefgh.tmp")
            orphan.touch()
            os.utime(orphan, ns=(1_000_000_000, 1_000_000_000))
            self.k.attach()
            self.assertFalse(orphan.exists(), "orfao nao limpo")
            self.assertFalse(self.k.recovery_required, "raiz retida")
            self.assertEqual(self.k.current(self.pid)["state"], "open")
            self.assertEqual(self.reg.backup.exists(), point == "after_rename", "backup inicial")
            self.assertEqual(self.reg.reference.exists(), point == "after_rename", "referencia inicial")

    def test_p2_failure(self):
        old = self.index.read_bytes()
        other = storage.Storage(self.index.parent)
        with patch.object(other, "_write_index", side_effect=OSError):
            with self.assertRaisesRegex(kernel.KernelError, "commit_unknown", msg="P2 ignorou escritor"):
                other.archive_project(self.pid)
        self.assertEqual(self.index.read_bytes(), old, "indice parcial")
        self.assertTrue(self.k.recovery_required, "P2 incerto")
        self.assertIn("transition", json.loads(self.reg.path.read_bytes())["projects"][self.pid])
        self.k.attach()
        self.assertEqual(self.confirmed(self.store, "archived"), self.source.split(".")[0] + ".1")

    def test_b12_backup(self):
        self.store.archive_project(self.pid)
        gate = self.k._gates[self.pid]
        token = gate.token
        old = self.bak.read_bytes()
        self.assertFalse(json.loads(old)["projects"][0]["archived"])
        self.index.write_bytes(b"{")
        other = storage.Storage(self.store.projects_dir)
        seen = []
        release = storage.OwnedRLock.release
        def observe(lock):
            release(lock)
            if lock is self.k.stage_lock and not lock.held_by_me():
                seen.append("release")

        def projected(path, committed):
            if committed and path == self.index:
                seen.append(json.loads(path.read_bytes())["projects"][0]["archived"])

        other.set_write_hook(projected)
        with patch.object(storage.OwnedRLock, "release", observe):
            result = other.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertEqual(seen, [False, True, "release"], "restauracao e P2 fora da mesma L1")
        self.assertEqual((self.index.parent / result["preserved"]).read_bytes(), b"{")
        self.assertEqual(self.bak.read_bytes(), old)
        self.assertIs(self.k._gates[self.pid], gate, "portao substituido")
        self.assertEqual(self.confirmed(self.store, "archived"), token, "restauracao alterou token")
        self.assertEqual(self.confirmed(self.restart(), "archived"), token)

    def test_b12_pair(self):
        other = self.store.create_project("B")["id"]
        self.store.archive_project(self.pid)
        self.store.reopen_project(self.pid)
        saved = self.snapshot()
        self.store.archive_project(self.pid)
        previous = self.k.current(self.pid)["token"]
        old_b = self.k.current(other)["token"]
        for path, value in zip((self.index, self.bak, self.reg.path, self.reg.backup), saved):
            path.write_bytes(value)
        seen = []
        self.reg.mark_uncertain = seen.append
        self.k.attach()
        self.assertEqual(seen, sorted([self.pid, other]), "incerteza nao sinalizada")
        current = self.confirmed(self.store, "archived")
        self.assertNotEqual(current.split(".")[0], previous.split(".")[0], "linhagem antiga")
        self.assertNotEqual(self.k.current(other)["token"], old_b, "segunda linhagem antiga")
        self.assertFalse(self.k._replay, "recibos regressivos")
        self.assertFalse(self.k._gates[self.pid].requests, "fila regressiva")

    def test_b12_writer(self):
        self.store.archive_project(self.pid)
        # Escritor legado de 80e9b54. Só altera os campos no índice, sem registro.
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": False, "status": "ativo"})
        before = self.index.read_bytes()
        self.k.attach()
        token = self.confirmed(self.store, "diverged")
        self.assertFalse(self.store.get_entry(self.pid)["archived"], "escritor antigo encoberto")
        with self.assertRaises(storage.ProjectTransitionError, msg="efeito divergente") as exc:
            self.store.write_doc(self.pid, "GDD.md", "x")
        self.assertEqual((exc.exception.status, exc.exception.code), (409, "diverged"))
        for given, rid, code in ((None, "x", "precondition_required"), (token, "", "precondition_required"),
                                 (self.source, "x", "lifecycle_stale")):
            try:
                with self.assertRaisesRegex(kernel.KernelError, code, msg="CAS ignorado"):
                    self.store.accept_index(self.pid, given, rid)
            except storage.ProjectTransitionError:
                self.fail("aceite recusado antes do CAS")
        try:
            outcome = self.store.transition(self.pid, "accept-index", token=token, request_id="accept")
        except (kernel.KernelError, storage.StorageError):
            self.fail("aceite recusado")
        self.assertFalse(outcome["replayed"])
        current = self.confirmed(self.store, "open")
        self.assertNotEqual(current.split(".")[0], token.split(".")[0], "aceite sem nova linhagem")
        self.assertEqual(self.index.read_bytes(), before, "aceite regravou indice")
        try:
            self.k.check_preparation(self.pid)
        except runtime_owner.StorageError:
            self.fail("preparacao reteve divergencia")
        fresh = self.restart()
        result = fresh.accept_index(self.pid, token, "accept")
        self.assertTrue(result["replayed"])
        self.assertEqual(result["result"], outcome["result"])
        with self.assertRaisesRegex(kernel.KernelError, "idempotency_conflict"):
            fresh.accept_index(self.pid, current, "accept")
        with self.assertRaisesRegex(kernel.KernelError, "project_open"):
            fresh.accept_index(self.pid, current, "again")
        fresh.write_doc(self.pid, "GDD.md", "ok")

    def test_accept_guards(self):
        self.store.archive_project(self.pid)
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": False})
        self.k.attach()
        token = self.k.current(self.pid)["token"]
        with patch.object(self.k, "commit_locked", return_value=None):
            with self.assertRaisesRegex(storage.ProjectTransitionError, "diverged", msg="indice inconsistente"):
                self.store.accept_index(self.pid, token, "x")
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": True})
        for name in ("pending_deletes", "delete_blocked"):
            with patch.object(self.store._root_state, name, {self.pid}):
                with self.assertRaisesRegex(storage.ProjectTransitionError, "delete_blocked", msg=name):
                    self.store.accept_index(self.pid, token, "x")
        self.store.accept_index(self.pid, token, "x")
        self.confirmed(self.store, "archived")
        self.index.write_bytes(b'{"projects":[]}')
        self.k.attach()
        with patch.object(self.k, "commit_locked", return_value=None):
            with self.assertRaisesRegex(storage.ProjectTransitionError, "diverged", msg="ausente aceito"):
                self.store.accept_index(self.pid, self.k.current(self.pid)["token"], "y")

    def test_new_project(self):
        self.store.archive_project(self.pid)
        second = self.store.create_project("B")["id"]
        self.assertIn(second, self.k._gates, "portao novo ausente")
        self.store.delete_project(second, confirm=True)
        generate = uuid.uuid4
        choices = iter([self.pid, second, "abcdef012345"])
        def choose():
            return SimpleNamespace(hex=next(choices, generate().hex))

        with patch.object(storage.uuid, "uuid4", choose):
            third = self.store.create_project("C")["id"]
        self.assertEqual(third, "abcdef012345", "PID reservado reutilizado")
        fresh = self.restart()
        self.assertEqual(fresh.kernel.current(third), self.k.current(third), "registro do novo projeto")
        self.assertEqual(fresh.kernel.current(third)["state"], "open")
        fresh.archive_project(third)

    def test_entry_guards(self):
        for fields in ({"archived": True}, {"status": "ativo"}, {"status": "ativo", "archived": True}):
            with self.assertRaisesRegex(storage.StorageError, "ciclo de vida", msg="atalho pelo indice"):
                self.store.update_entry(self.pid, **fields)
        for state in ("archived", "open"):
            try:
                entry = self.store.update_entry(self.pid, **reg._PROJECTIONS[state])
            except storage.StorageError:
                self.fail("direcao da transicao")
            self.assertTrue(self.reg.path.exists(), "atalho sem P1")
            self.assertEqual(reg._state(entry), state, "direcao da transicao")
            self.confirmed(self.store, state)

    def test_preconditions(self):
        for token, request in ((None, None), ("", "x"), ("a.0", ""), (1, "x"), ("a.0", ["x"])):
            try:
                self.store.transition(self.pid, "accept-index", token=token, request_id=request)
            except kernel.KernelError as error:
                self.assertEqual((error.code, error.status), ("precondition_required", 428), "CAS incompleto")
            else:
                self.fail("CAS incompleto")
            self.assertFalse(self.reg.path.exists(), "CAS incompleto gravou")
        for token, request in ((None, "x"), (self.source, None)):
            with self.assertRaisesRegex(kernel.KernelError, "precondition_required", msg="CAS parcial"):
                self.store.archive_project(self.pid, token=token, request_id=request)
        self.assertFalse(self.reg.path.exists(), "CAS parcial gravou")

    def test_local_lock(self):
        with patch.object(self.k, "commit_locked", wraps=self.k.commit_locked) as commit:
            try:
                self.store.archive_project(self.pid)
            except AssertionError as exc:
                self.fail(f"transicao sem posse: {exc}")
            self.assertEqual(commit.call_count, 1, "faltou commit")
            try:
                self.store.archive_project(self.pid)
            except kernel.KernelError:
                self.fail("repeticao reabriu commit")
            self.assertEqual(commit.call_count, 1, "repeticao reabriu commit")

    def test_pid_reserved(self):
        second = self.store.create_project("B")["id"]
        self.store.delete_project(self.pid, confirm=True)
        # Simular uma entrada recém-chegada, sem portão correspondente.
        del self.k._gates[second]
        candidates = iter([second, self.pid, "abcdef012345"])
        generate = uuid.uuid4
        def choose():
            return SimpleNamespace(hex=next(candidates, generate().hex))

        # A segunda barreira (register) não deve mascarar uma escolha indevida.
        with patch.object(storage.uuid, "uuid4", choose), patch.object(self.reg, "register"):
            created = self.store.create_project("C")
        self.assertEqual(created["id"], "abcdef012345", "identidade ocupada")

    def test_terminal_gate(self):
        second = self.store.create_project("B")["id"]
        self.store.archive_project(self.pid)
        previous = self.snapshot()
        self.store.delete_project(second, confirm=True)
        before = self.k.current(second)
        # Mesmo restaurando todas as testemunhas pré-T5, a memória não reabre o PID.
        for path, content in zip((self.reg.path, self.reg.backup, self.reg.reference), previous[2:]):
            path.write_bytes(content)
        self.index.write_bytes(b"{")
        self.store.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertEqual(self.k.current(second), before, "restaurou portao terminal")
        with self.assertRaisesRegex(storage.ProjectTransitionError, "projeto"):
            self.store.write_doc(second, "GDD.md", "late")

    def test_lock_guards(self):
        k = self.k
        args = (self.pid, "archive", self.source, "x")
        checks = [(k.recovery().__enter__, ()), (k.reconcile, (self.store,)),
                  (k.commit_locked, (self.store, *args)), (self.store.commit, args),
                  (self.store._commit_projection, (self.reg, *args))]
        def rejected(operation, params):
            try:
                operation(*params)
            except Exception as exc:
                return exc

        with ThreadPoolExecutor(1) as pool, self.store.stage_lock:
            for operation, params in checks:
                error = pool.submit(rejected, operation, params).result(4)
                self.assertIsInstance(error, AssertionError, "posse alheia")
                self.assertIn("sem L1", str(error))
            with self.assertRaisesRegex(AssertionError, "sem L1", msg="sem reserva"):
                k.reconcile(self.store)
            with k.recovery():
                k.reconcile(self.store, initialize=True)
            for state, pending in (("open", args[:3]), ("committing", ("x", "archive", self.source))):
                with patch.object(k._gates[self.pid], "state", state), patch.dict(k._pending, x=pending):
                    with patch.object(self.store, "_commit_projection", return_value=None):
                        with self.assertRaisesRegex(kernel.KernelError, "transition_in_progress", msg="commit sem dono"):
                            self.store.commit(*args)
            with patch.dict(k._pending, other=args[:3]):
                with self.assertRaisesRegex(kernel.KernelError, "transition_in_progress", msg="pendencia ignorada"):
                    k.commit_locked(self.store, *args)
            with patch.object(self.store, "commit", side_effect=kernel.KernelError("refused")):
                with self.assertRaisesRegex(kernel.KernelError, "refused"):
                    k.commit_locked(self.store, *args)
            self.assertEqual(k.current(self.pid)["state"], "open", "recusa reteve portao")
            self.assertFalse(k._pending)

    def test_recovery_guards(self):
        second = self.store.create_project("B")["id"]
        self.store.archive_project(self.pid)
        self.index.write_bytes(b"{")
        original = self.snapshot()
        k = self.k
        recover = lambda: self.store.recover_json(storage.INDEX_FILE, confirm=True)
        for state in ("closing", "committing"):
            with patch.object(k._gates[second], "state", state):
                with self.assertRaisesRegex(kernel.KernelError, "transition_in_progress", msg=state) as exc:
                    recover()
                self.assertEqual(exc.exception.status, 409)
        self.assertEqual(self.snapshot(), original, "gravou durante transicao")
        self.assertFalse(list(self.index.parent.glob("*.corrupt-*")), "preservou antes do veto")
        with k.stage_lock, k.recovery():
            with self.assertRaisesRegex(kernel.KernelError, "transition_in_progress", msg="reserva dupla"):
                recover()
            with self.assertRaisesRegex(kernel.KernelError, "transition_in_progress", msg="transicao durante reserva"):
                k.commit_locked(self.store, second, "archive", k.current(second)["token"], "during")
        observed = []
        check = k.check_quiescent
        def watch():
            observed.append((k.stage_lock.held_by_me(), k.G._is_owned()))
            check()

        with patch.object(k, "check_quiescent", watch):
            recover()
        self.assertEqual(observed, [(False, True), (True, True)], "guarda fora de G ou L1")
        self.assertFalse(k.recovering, "reserva vazou")

    def test_recovery_failure(self):
        self.assertFalse(self.k.recovering, "reserva retida")
        self.store.archive_project(self.pid)
        self.index.write_bytes(b"{")
        def fail(path, committed):
            if path == self.index and committed:
                raise OSError("depois")

        self.store.set_write_hook(fail)
        with self.assertRaisesRegex(OSError, "depois"):
            self.store.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertTrue(self.k.recovery_required, "falha apos replace")
        self.assertFalse(self.k.recovering, "reserva retida")
        self.store.set_write_hook(None)
        self.reg.reference.write_bytes(b"{")
        with self.assertRaisesRegex(storage.StorageError, "corrompida"):
            self.k.attach()
        self.assertTrue(self.k.recovery_required)

    def test_replay_limit(self):
        token = self.source
        for i in range(65):
            change = self.store.reopen_project if i % 2 else self.store.archive_project
            token = change(self.pid, token=token, request_id=str(i))["current"]["token"]
            if i >= 63:
                expected = [str(n) for n in range(i - 63, i + 1)]
                replay = json.loads(self.reg.path.read_bytes())["replay"][self.pid]
                self.assertEqual([r["request_id"] for r in replay], expected, "limite no disco")
                self.assertEqual(list(self.k._replay), expected, "limite em memoria")
        fresh = self.restart()
        self.assertEqual(list(fresh.kernel._gates[self.pid].requests), expected, "limite no attach")
        with self.assertRaisesRegex(kernel.KernelError, "lifecycle_stale"):
            fresh.archive_project(self.pid, token=self.source, request_id="0")

    def test_register_guards(self):
        with self.store.stage_lock:
            with self.assertRaisesRegex(storage.RegistryError, "necessária", msg="registro sem base"):
                self.reg.register(self.pid, "x")
            self.store.archive_project(self.pid)
            with self.assertRaisesRegex(storage.RegistryError, "reservada", msg="registro duplicado"):
                self.reg.register(self.pid, "x")
            with patch.object(self.reg, "register", side_effect=OSError), self.assertRaises(OSError):
                self.store.create_project("B")
            self.assertTrue(self.k.recovery_required, "criacao incerta")
            self.k.attach()
            second, = [p["id"] for p in self.store.list_projects() if p["id"] != self.pid]
            self.assertEqual(self.k.current(second)["state"], "diverged", "descoberta aceita")

    def test_legacy(self):
        self.k.attach()
        self.assertFalse(self.reg.path.exists(), "materializou raiz sem transicao")
        marker = runtime_owner.Lifecycle._initial_timeout()
        self.reg.path.write_text(json.dumps(marker), encoding="utf-8")
        self.k.attach()
        self.assertFalse(self.k.registered, "marcador inicial autoritativo")
        self.assertFalse(self.reg.backup.exists(), "criou backup do aviso")
        self.store.archive_project(self.pid)
        self.confirmed(self.store, "archived")

    def test_legacy_envelope(self):
        self.store._write_json(self.reg.path, {"projects": {self.pid: {"state": "diverged"}}})
        before = self.reg.path.read_bytes()
        self.k.attach()
        self.assertEqual(self.reg.path.read_bytes(), before, "envelope C1 alterado")
        self.assertEqual(getattr(self.k._lifecycle, "projects", None), {self.pid: {"state": "diverged"}},
                         "envelope C1 ignorado")
        with self.assertRaisesRegex(storage.StorageError, "diverged"):
            self.k.check_preparation(self.pid)

    def test_corrupt_registry(self):
        self.reg.path.write_bytes(b"{")
        self.k.attach()
        self.assertEqual(self.k.current(self.pid)["state"], "diverged", "corrupcao ignorada")
        self.assertTrue(self.reg.reference.is_file())

    def test_marker_evidence(self):
        self.store.archive_project(self.pid)
        self.reg.path.write_text(json.dumps(runtime_owner.Lifecycle._initial_timeout()), encoding="utf-8")
        self.reg.backup.unlink()
        self.k.attach()
        self.assertTrue(self.k.registered, "referencia ignorada")
        self.confirmed(self.store, "archived")
        self.reg.path.write_text(json.dumps(runtime_owner.Lifecycle._initial_timeout()), encoding="utf-8")
        self.reg.reference.unlink()
        self.k.attach()
        self.assertTrue(self.k.registered, "backup ignorado")
        self.assertEqual(self.k.current(self.pid)["state"], "diverged", "marcador sem autoridade")

    def test_reconcile_l1(self):
        with patch.object(self.k, "recovering", True):
            with self.assertRaisesRegex(AssertionError, "sem L1", msg="reconciliacao sem posse"):
                self.k.reconcile(self.store)

    def test_stale_writer(self):
        self.store.archive_project(self.pid)
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": False, "status": "ativo"})
        with patch.object(storage, "_ROOT_STATES", {}):
            fresh = storage.Storage(self.index.parent)
            with self.assertRaisesRegex(storage.ProjectTransitionError, "diverged", msg="primeira escrita livre"):
                fresh.write_doc(self.pid, "GDD.md", "x")
        self.assertFalse((self.store.project_path(self.pid) / "GDD.md").exists())

    def test_mutants(self):
        """Cada mutante precisa falhar na asserção prevista. Erro não conta."""
        sources = {module: Path(module.__file__).read_text(encoding="utf-8") for module in (storage, reg, kernel)}
        for module, old, new, case, reason in MUTANTS:
            with self.subTest(module=module.__name__, target=old, oracle=case), ExitStack() as stack:
                source = sources[module]
                self.assertEqual(source.count(old), 1, "alvo ambiguo")
                variant = ModuleType(module.__name__ + "_mutant")
                variant.__package__ = module.__package__
                stack.enter_context(patch.dict(sys.modules, {variant.__name__: variant}))
                exec(compile(source.replace(old, new), "<mutant>", "exec"), vars(variant))
                if module is storage:
                    stack.enter_context(patch.object(sys.modules[__name__], "storage", variant))
                elif module is reg:
                    stack.enter_context(patch.multiple(storage, LifecycleRegistry=variant.LifecycleRegistry,
                                                       RegistryError=variant.RegistryError))
                else:
                    stack.enter_context(patch.object(kernel.Kernel, "_commit", variant.Kernel._commit))
                result = type(self)("test_" + case).run()
                self.assertFalse(result.errors or result.skipped, result.errors)
                self.assertEqual(len(result.failures), 1, "mutante vivo")
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


MUTANTS = (
    *((storage, f'if not self.stage_lock.held_by_me():\n            raise AssertionError("{label} sem L1")',
       "pass", "lock_guards", "posse alheia")
      for label in ("recuperação", "transição", "persistência", "commit")),
    (storage, "not self.stage_lock.held_by_me() or not self.recovering", "not self.recovering",
     "reconcile_l1", "reconciliacao sem posse"),
    (storage, " or not self.recovering:", ":", "lock_guards", "sem reserva"),
    (storage, 'g.state in ("closing", "committing")', 'g.state == "committing"', "recovery_guards", "closing"),
    (storage, 'g.state in ("closing", "committing")', 'g.state == "closing"', "recovery_guards", "committing"),
    (storage, 'self.recovering or any(', 'any(', "recovery_guards", "reserva dupla"),
    (storage, "if self.recovering:", "if False:", "recovery_guards", "transicao durante reserva"),
    (storage, "with self.kernel.G:\n                self.kernel.check_quiescent()", "pass",
     "recovery_guards", "guarda fora"),
    (storage, "self.check_quiescent()\n            self.recovering = True", "self.recovering = True",
     "recovery_guards", "guarda fora"),
    (storage, "self.recovering = False", "pass", "recovery_failure", "reserva retida"),
    (storage, 'k._gate(pid).state != "committing" or ', "", "lock_guards", "commit sem dono"),
    (storage, " or k._pending.get(request_id) != (pid, action, token)", "", "lock_guards", "commit sem dono"),
    (storage, "if self._pending:", "if False:", "lock_guards", "pendencia ignorada"),
    (storage, 'if gate.state == "committing":', 'if False:', "lock_guards", "recusa reteve portao"),
    (storage, "del self._pending[request_id]", "pass", "b11_pending", "reserva vazou"),
    (storage, 'gate.state = "committing"', 'gate.state = "open"', "phases", "ordem P1-P4"),
    (storage, "except Exception as exc:\n            k.recovery_required = True", "except Exception as exc:\n            pass",
     "b11_pending", "raiz liberada"),
    (storage, 'raise StorageError("falha ao persistir a transição") from exc', 'raise', "b11_pending", "erro apos P1"),
    (storage, "if k.recovery_required:", "if False:", "b11_pending", "transicao incerta"),
    (storage, 'with self.stage_lock:\n            k = self.kernel', 'with nullcontext():\n            k = self.kernel',
     "local_lock", "transicao sem posse"),
    (storage, 'if current["state"] == target:', "if True:", "local_lock", "faltou commit"),
    (storage, 'if current["state"] == target:', "if False:", "local_lock", "repeticao reabriu commit"),
    (storage, 'if action == "accept-index":\n            return self.accept_index', "if False:\n            return self.accept_index",
     "b12_writer", "aceite recusado"),
    (storage, 'if action != "accept-index":', 'if True:', "b12_writer", "aceite recusado"),
    (storage, "if self.registered:\n                self._lifecycle.projects", "if False:\n                self._lifecycle.projects",
     "b12_writer", "preparacao reteve divergencia"),
    (storage, "self._lifecycle.attach()", "pass", "legacy_envelope", "envelope C1 ignorado"),
    (storage, 'legacy = action != "accept-index" and token is None and request_id is None',
     'legacy = token is None and request_id is None', "preconditions", "CAS incompleto"),
    (storage, "not legacy and not all(", "False and not all(", "preconditions", "CAS incompleto gravou"),
    (storage, "isinstance(v, str) and v for v in (token, request_id)", "v for v in (token, request_id)",
     "preconditions", "CAS incompleto"),
    (storage, "isinstance(v, str) and v for v in (token, request_id)", "isinstance(v, str) for v in (token, request_id)",
     "preconditions", "CAS incompleto gravou"),
    (storage, "self._remember(gate, record)", "pass", "b11_pending", "replay nao restaurado"),
    (storage, "self._replay.clear()", "pass", "b12_pair", "recibos regressivos"),
    (storage, "gate.requests.clear()", "pass", "b12_pair", "fila regressiva"),
    (storage, "self.kernel.reconcile(self, restored=True)", "pass", "b12_backup", "restauracao e P2"),
    (storage, "self.kernel.recovery_required = True\n        self.index_sha", "pass\n        self.index_sha",
     "recovery_failure", "falha apos replace"),
    (storage, "if self.kernel.registered is None:", "if False:", "stale_writer", "primeira escrita livre"),
    (storage, "if self.kernel.registered:\n                    self.kernel.recovery_required = True",
     "if False:\n                    self.kernel.recovery_required = True", "new_project", "portao novo ausente"),
    (storage, "self.kernel.recovery_required = True\n                    self.kernel.registry.register",
     "self.kernel.registry.register", "register_guards", "criacao incerta"),
    (storage, 'self.kernel._gates.keys() | {p["id"] for p in idx["projects"]}', 'set(self.kernel._gates)',
     "pid_reserved", "identidade ocupada"),
    (storage, 'self.kernel._gates.keys() | {p["id"] for p in idx["projects"]}', '{p["id"] for p in idx["projects"]}',
     "pid_reserved", "identidade ocupada"),
    (storage, 'elif gate.state != "deleted":', "else:", "terminal_gate", "restaurou portao terminal"),
    (storage, 'if "archived" in fields or "status" in fields:', 'if "status" in fields:', "entry_guards", "atalho pelo indice"),
    (storage, 'if "archived" in fields or "status" in fields:', 'if "archived" in fields:', "entry_guards", "atalho pelo indice"),
    (storage, 'if fields == _PROJECTIONS["archived"]:', 'if False:', "entry_guards", "direcao da transicao"),
    (storage, 'if fields == _PROJECTIONS["open"]:', 'if False:', "entry_guards", "direcao da transicao"),
    (storage, "if pid in self._root_state.pending_deletes or ", "if ", "accept_guards", "pending_deletes"),
    (storage, " or pid in self._root_state.delete_blocked:", ":", "accept_guards", "delete_blocked"),
    (storage, "if entry is None or _state(entry) not in _PROJECTIONS:", "if entry is None:",
     "accept_guards", "indice inconsistente"),
    (storage, "if entry is None or _state(entry) not in _PROJECTIONS:", "if entry is not None and _state(entry) not in _PROJECTIONS:",
     "accept_guards", "ausente aceito"),
    (storage, "elif gate.state != \"deleted\":", "elif False:", "b12_writer", "portao desatualizado"),
    (storage, "if gate is None:\n                        gate =", "if True:\n                        gate =",
     "b12_backup", "portao substituido"),
    (storage, "claim_ns=root.claim_ns", "claim_ns=0", "b11_rename", "orfao nao limpo"),
    (storage, "initial_timeout=Lifecycle._initial_timeout()", "initial_timeout=None", "legacy", "marcador inicial"),
    (reg, "if action == \"create\" and initial_lineages", "if False and initial_lineages",
     "phases", "ordem P1-P4"),
    (reg, "if restored:", "if False:", "b12_backup", "restauracao e P2"),
    (reg, "if restored:", "if True:", "b12_writer", "estado persistido"),
    (reg, "states[pid] = state\n            registry = self._reconcile", "pass\n            registry = self._reconcile",
     "b12_backup", "estado persistido"),
    (reg, "self._finish(index, pid, registry, facts)", "return registry.data", "b11_pending", "hash P4"),
    (reg, "if plan.action == \"create\" and not initialize:", "if False:", "legacy", "materializou raiz"),
    (reg, 'if isinstance(legacy, dict) and set(legacy) == {"schema_version", "data"}:', "if False:",
     "legacy_envelope", "envelope C1 alterado"),
    (reg, "and backup.version is None and reference.version is None):",
     "and backup.version is None):", "marker_evidence", "referencia ignorada"),
    (reg, "and backup.version is None and reference.version is None):",
     "and reference.version is None):", "marker_evidence", "backup ignorado"),
    (reg, 'if pid in data["projects"] or pid in facts.terminal:', "if False:", "register_guards", "registro duplicado"),
    (reg, "replay][-64:]", "replay][-63:]", "replay_limit", "limite no disco"),
    (kernel, "self.storage if store is None else store", "self.storage", "phases", "instancia escritora trocada"),
)

