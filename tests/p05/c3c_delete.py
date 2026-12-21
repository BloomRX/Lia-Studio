"""C3c-5. Pastas e índices sintéticos na bancada C0 de test_kernel."""
from contextlib import ExitStack
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
import uuid

from app.lia import kernel, lifecycle_registry as reg, project_folders, storage


class Crash(BaseException):
    """Interrupção sem o tratamento normal de erros de E/S."""


class DeleteCases:
    def setUp(self):
        self.base = self.projects / uuid.uuid4().hex
        self.store = storage.Storage(self.base / "root")
        self.pid = self.store.create_project("A", str(self.base / "external"))["id"]
        self.folder = self.store.project_path(self.pid)
        self.index = self.store._index_path
        self.registry = self.store.kernel.registry
        self.store.write_doc(self.pid, "GDD.md", "preservar")

    def restart(self):
        with patch.object(storage, "_ROOT_STATES", {}):
            other = storage.Storage(self.index.parent)
            other.kernel.attach()
        return other

    def data(self):
        return json.loads(self.registry.path.read_bytes())

    def interrupt(self, point):
        def stop(phase):
            if phase == point:
                raise Crash

        self.registry.hook = stop
        with self.assertRaises(Crash, msg="queda ausente"):
            self.store.delete_project(self.pid, True)
        self.registry.hook = lambda phase: None
        return Path(self.data()["tombstones"][self.pid]["staged"])

    def test_b10m(self):
        first = self.store.get_entry(self.pid)
        revisions = {storage.project_revision(first)}
        stamp = datetime.fromisoformat(first["updated"])
        for time in (stamp, stamp, stamp - timedelta(days=1)):
            with patch.object(storage, "_now", return_value=time.isoformat()):
                entry = self.store.update_entry(self.pid)
            stamp += timedelta(seconds=1)
            self.assertEqual(entry["updated"], stamp.isoformat(), "relogio regressivo")
            revisions.add(storage.project_revision(entry))
        self.assertEqual(len(revisions), 4, "revisao repetida")
        with patch.object(storage, "_now", return_value=first["updated"]):
            saved = self.store.save_general(self.pid, "B", "", storage.project_revision(entry))
            self.assertEqual(saved["updated"], (stamp + timedelta(seconds=1)).isoformat(), "geral regrediu")
            self.store.record_stage_transition(self.pid, "preparation", "mvp", "teste", "teste")
            latest = self.store.get_entry(self.pid)
            self.assertEqual(latest["updated"], (stamp + timedelta(seconds=2)).isoformat(), "etapa regrediu")
            archived = self.store.archive_project(self.pid)
            self.assertEqual(archived["updated"], (stamp + timedelta(seconds=3)).isoformat(), "P2 regrediu")

    def test_phases(self):
        token = self.store.kernel.current(self.pid)["token"]
        identity = self.folder.stat()
        seen = []
        def observe(point):
            if not point.startswith("T"):
                return
            self.assertTrue(self.store.stage_lock.held_by_me(), "T sem L1")
            self.assertFalse(self.store.kernel.G._is_owned(), "T sob G")
            data = self.data()
            stone = data["tombstones"][self.pid]
            staged = Path(stone["staged"])
            self.assertEqual(staged.parent, self.folder.parent, "quarentena fora do pai")
            self.assertEqual((stone["dev"], stone["ino"]), (identity.st_dev, identity.st_ino), "identidade T0")
            self.assertIn(self.pid, self.store._root_state.pending_deletes, "pendencia liberada")
            seen.append((point, stone["phase"], self.folder.exists(), staged.exists(),
                         bool(self.store.get_entry(self.pid)), self.pid in data["deleted"]))

        self.registry.hook = observe
        result = self.store.delete_project(self.pid, True, token=token, request_id="request")
        self.assertEqual(seen, [
            ("T0", "staged", True, False, True, False), ("T1", "staged", False, True, True, False),
            ("T2", "staged", False, True, False, False), ("T3", "index_removed", False, True, False, False),
            ("T4", "index_removed", False, False, False, False), ("T5", "done", False, False, False, True),
        ], "ordem T0-T5")
        self.assertFalse(result["replayed"])
        self.assertFalse(self.store._root_state.pending_deletes, "pendencia vazou")
        reference = json.loads(self.registry.reference.read_bytes())
        self.assertEqual(reference["sha256"], sha256(self.registry.path.read_bytes()).hexdigest(), "hash T5")
        self.assertEqual(reference["deleted"], self.data()["deleted"], "fato T5")
        self.assertNotIn("tombstones", reference)
        fresh = self.restart()
        self.assertIn("request", fresh.kernel._replay, "recibo T5")
        self.assertTrue(fresh.delete_project(self.pid, True, token=token, request_id="request")["replayed"])
        with self.assertRaisesRegex(kernel.KernelError, "idempotency_conflict"):
            fresh.delete_project(self.pid, True, token="outro", request_id="request")

    def test_rollback(self):
        staged = self.interrupt("T1")
        fresh = self.restart()
        self.assertFalse(staged.exists(), "T1 sem desfazer")
        self.assertTrue((self.folder / "GDD.md").exists(), "T1 perdeu original")
        self.assertNotIn(self.pid, self.data()["tombstones"], "T1 sem descarte")
        backup = json.loads(self.registry.backup.read_bytes())
        self.assertNotIn(self.pid, backup["tombstones"], "backup revive staged")
        fresh.kernel.attach()
        fresh.delete_project(self.pid, True)

    def test_after_replace(self):
        def fail(path, committed):
            if path == self.index and committed:
                raise OSError("apos T2")

        self.store.set_write_hook(fail)
        with self.assertRaisesRegex(kernel.KernelError, "commit_unknown", msg="T2 sem incerteza"):
            self.store.delete_project(self.pid, True)
        self.assertTrue(self.store.kernel.recovery_required, "T2 liberou raiz")
        self.assertFalse(self.folder.exists(), "T2 desfeito")
        self.assertIsNone(self.store.get_entry(self.pid))
        fresh = self.restart()
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted", "T2 sem retomada")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "done")

    def test_partial_remove(self):
        staged = self.interrupt("T3")
        (staged / "GDD.md").unlink()
        (staged / "resto").touch()
        fresh = self.restart()
        self.assertFalse(staged.exists(), "T4 parcial")
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted", "T4 sem T5")
        self.assertTrue(fresh.kernel.current(self.pid)["token"].endswith(".1"), "epoca duplicada")

    def delete_readonly(self, relative):
        target = self.folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fixture")
        target.chmod(stat.S_IREAD)
        try:
            self.assertFalse(target.stat().st_mode & stat.S_IWRITE, "fixture gravavel")
            self.assertTrue(self.store.delete_project(self.pid, confirm=True))
            stone = self.data()["tombstones"][self.pid]
            self.assertEqual(stone["phase"], "done", "T5 ausente")
            self.assertFalse(self.folder.exists() or Path(stone["staged"]).exists(), "sobrou pasta")
            self.assertIsNone(self.store.get_entry(self.pid))
            self.assertEqual(self.restart().kernel.current(self.pid)["state"], "deleted")
        finally:
            # A limpeza da bancada também usa rmtree sem callback no Windows.
            staged = self.folder.parent.glob(f".{self.folder.name}.pending-delete-*")
            for folder in (self.folder, *staged):
                leftover = folder / relative
                if leftover.is_file():
                    leftover.chmod(stat.S_IWRITE)

    def test_readonly_file(self):
        self.delete_readonly("arquivo.bin")

    def test_readonly_nested(self):
        self.delete_readonly(".git/objects/ab/cdef")

    def test_readonly_retry(self):
        # Exercitar o callback do Windows inclusive onde unlink aceita arquivos RO.
        (self.folder / "sub").mkdir()
        (self.folder / "sub" / "obj").touch()
        staged = self.interrupt("T3")
        target = staged / "sub" / "obj"
        remove, lstat = storage.shutil.rmtree, Path.lstat
        readonly = stat.FILE_ATTRIBUTE_READONLY
        attrs = {target: (readonly, 1), self.index: (readonly, 1)}
        info = staged.stat()
        identity = SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino)

        def observed(path):
            if path == staged:
                return identity
            info = lstat(path)
            if path not in attrs:
                return info
            flags, links = attrs[path]
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=flags, st_nlink=links)

        def check(folder, onerror=None):
            self.assertIsNotNone(onerror, "T4 sem callback")
            error = (PermissionError, PermissionError("negado"), None)
            with (patch.object(Path, "lstat", observed), patch.object(storage.os, "chmod") as chmod,
                  patch.object(storage.os, "unlink") as unlink):
                onerror(unlink, str(target), error)
                self.assertEqual(chmod.call_count, 1, "faltou chmod")
                self.assertEqual(chmod.call_args.args, (str(target), stat.S_IWRITE), "chmod incorreto")
                self.assertEqual(unlink.call_count, 1, "faltou repetir unlink")
                self.assertEqual(unlink.call_args.args, (str(target),), "unlink incorreto")
                chmod.reset_mock()
                unlink.reset_mock()
                with self.assertRaises(PermissionError, msg="operacao indevida"):
                    onerror(lambda name: None, str(target), error)
                with self.assertRaises(OSError, msg="erro sem relacao com permissao"):
                    onerror(unlink, str(target), (OSError, OSError("E/S"), None))
                with self.assertRaises(PermissionError, msg="arquivo externo"):
                    onerror(unlink, str(self.index), error)
                for flags, links, reason in ((0, 1, "gravavel"), (readonly, 2, "hardlink"),
                                             (readonly | stat.FILE_ATTRIBUTE_REPARSE_POINT, 1, "reparse")):
                    attrs[target] = (flags, links)
                    with self.assertRaises(PermissionError, msg=reason):
                        onerror(unlink, str(target), error)
                attrs[target] = (readonly, 1)
                attrs[target.parent] = (stat.FILE_ATTRIBUTE_REPARSE_POINT, 1)
                with self.assertRaises(PermissionError, msg="pai reparse"):
                    onerror(unlink, str(target), error)
                del attrs[target.parent]
                escaped = staged / ".." / staged.name / "sub" / "obj"
                attrs[escaped] = (readonly, 1)
                with self.assertRaises(PermissionError, msg="fora da quarentena"):
                    onerror(unlink, str(escaped), error)
                identity.st_dev += 1
                with self.assertRaises(PermissionError, msg="volume trocado"):
                    onerror(unlink, str(target), error)
                identity.st_dev -= 1
                identity.st_ino += 1
                with self.assertRaises(PermissionError, msg="pasta trocada"):
                    onerror(unlink, str(target), error)
                self.assertFalse(chmod.called or unlink.called, "alterou alvo recusado")
            remove(folder)

        with patch.object(storage.shutil, "rmtree", check):
            self.restart()
        self.assertFalse(staged.exists(), "callback nao exercitado")

    def test_delete_pending(self):
        other = self.store.create_project("B")["id"]
        with ExitStack() as locked:
            if sys.platform == "win32":
                def hold(point):
                    # Abrir antes de T1 impediria a própria renomeação.
                    if point == "T3":
                        staged = Path(self.data()["tombstones"][self.pid]["staged"])
                        locked.enter_context((staged / "GDD.md").open("rb"))

                locked.enter_context(patch.object(self.registry, "hook", hold))
            else:
                locked.enter_context(patch.object(storage.shutil, "rmtree", side_effect=PermissionError("negado")))
            fresh = self.check_pending(other)
        fresh.kernel.attach()
        stone = self.data()["tombstones"][self.pid]
        self.assertFalse(Path(stone["staged"]).exists(), "nao retomou T4")
        self.assertNotIn(self.pid, fresh._root_state.delete_blocked)
        self.assertEqual(stone["phase"], "done")
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted")
        self.assertIn(stone["request_id"], fresh.kernel._replay, "sem recibo T5")

    def check_pending(self, other):
        try:
            with self.assertRaisesRegex(storage.StorageError, "quarentena", msg="sem diagnostico"):
                self.store.delete_project(self.pid, confirm=True)
        except kernel.KernelError:
            self.fail("sem diagnostico")
        stone = self.data()["tombstones"][self.pid]
        staged = Path(stone["staged"])
        self.assertEqual(stone["phase"], "index_removed", "perdeu retomada")
        self.assertTrue(self.store.kernel.recovery_required, "raiz liberada antes do attach")
        try:
            with self.assertLogs(storage.__name__, level="WARNING") as warnings:
                self.store.kernel.attach()
                fresh = self.restart()
        except (OSError, storage.StorageError):
            self.fail("T4 derrubou attach")
        self.assertEqual(len(warnings.records), 2, "aviso de pendencia ausente")
        self.assertNotIn(str(staged), str(warnings.output), "caminho no aviso")
        self.assertFalse(fresh.kernel.recovery_required, "raiz indisponivel")
        self.assertIsNone(fresh.get_entry(self.pid))
        self.assertNotIn(self.pid, self.data()["deleted"], "T5 prematuro")
        self.assertEqual(self.data()["tombstones"][self.pid], stone, "pendencia alterada")
        self.assertIn(self.pid, fresh._root_state.delete_blocked, "pendencia sem bloqueio")
        for folder in (self.folder, staged):
            with self.assertRaisesRegex(storage.ProjectTransitionError, "delete_blocked"):
                fresh._atomic_write(folder / "late", "tarde")
        fresh.write_doc(other, "GDD.md", "ok")
        self.assertEqual(fresh.read_doc(other, "GDD.md"), "ok")
        return fresh

    def test_recovery_oserror(self):
        staged = self.interrupt("T1")
        with (patch.object(storage.os, "replace", side_effect=OSError("ocupado")),
              self.assertLogs(storage.__name__, level="WARNING")):
            try:
                fresh = self.restart()
            except OSError:
                self.fail("E/S derrubou attach")
        self.assertIn(self.pid, fresh._root_state.delete_blocked)
        self.assertTrue(staged.exists())
        fresh.kernel.attach()
        self.assertEqual(fresh.read_doc(self.pid, "GDD.md"), "preservar")

    def test_recovery_integrity(self):
        staged = self.interrupt("T2")
        with patch.object(storage.LifecycleRegistry, "advance_delete", side_effect=reg.RegistryError("integridade")):
            with self.assertRaisesRegex(storage.StorageError, "integridade", msg="integridade ignorada"):
                self.restart()
        self.assertTrue(staged.exists())

    def test_terminal(self):
        self.store.delete_project(self.pid, True)
        path = self.folder / "x" / "late"
        with patch.object(storage, "_ROOT_STATES", {}):
            fresh = storage.Storage(self.index.parent)
            with self.assertRaises(storage.ProjectTransitionError, msg="caminho terminal livre"):
                fresh._atomic_write(path, "tarde")
        self.index.write_bytes(b"{")
        fresh.recover_json(storage.INDEX_FILE, confirm=True)
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted", "backup reabriu T5")
        with self.assertRaises(storage.ProjectTransitionError, msg="indice terminal gravavel"):
            fresh.write_doc(self.pid, "GDD.md", "tarde")
        self.assertFalse(self.folder.exists())

    def test_create_inside(self):
        before = self.index.read_bytes()
        base = self.folder / "new"
        with self.assertRaises(storage.StorageError, msg="criou dentro de projeto"):
            self.store.create_project("B", str(base))
        self.assertFalse(base.exists(), "criou pai antes de validar")
        self.assertEqual(self.index.read_bytes(), before)

    def test_create_ancestor(self):
        base = self.base / "other"
        target = base / "b-123456" / "old"
        idx = self.store._read_index()
        idx["projects"][0].update(folder=str(target), location=str(target))
        self.store._write_index(idx)
        with patch.object(storage.uuid, "uuid4", return_value=SimpleNamespace(hex="123456789abc")):
            with self.assertRaises(storage.StorageError, msg="criou ancestral"):
                self.store.create_project("B", str(base))
        self.assertFalse(base.exists())

    def test_worktree(self):
        work = self.base / "work"
        work.mkdir()
        (work / ".git").write_text("gitdir: fixture", encoding="utf-8")
        with self.assertRaises(storage.StorageError, msg="criou dentro do worktree"):
            self.store.create_project("B", str(work / "source"))
        self.assertFalse((work / "source").exists())

    def test_ancestor(self):
        child = self.store.create_project("B")
        nested = self.folder / "child"
        self.store.project_path(child["id"]).rename(nested)
        idx = self.store._read_index()
        idx["projects"][-1].update(folder=str(nested), location=str(nested))
        self.store._write_index(idx)
        before = self.index.read_bytes()
        fresh = self.restart()
        self.assertEqual(fresh._root_state.delete_blocked, {self.pid}, "ancestral sem bloqueio")
        self.assertFalse(self.registry.path.exists(), "attach materializou registro")
        self.assertEqual(self.index.read_bytes(), before)
        with self.assertRaises(storage.ProjectTransitionError) as exc:
            fresh.delete_project(self.pid, True)
        self.assertEqual((exc.exception.status, exc.exception.code), (409, "contains_project"), "codigo ancestral")
        self.assertTrue(nested.is_dir())
        self.assertEqual(fresh.read_doc(self.pid, "GDD.md"), "preservar")
        with self.assertRaisesRegex(storage.ProjectTransitionError, "delete_blocked"):
            fresh.update_entry(self.pid)
        fresh.write_doc(child["id"], "GDD.md", "filho")
        self.assertEqual((nested / "GDD.md").read_text(encoding="utf-8"), "filho")

    def test_swapped(self):
        staged = self.interrupt("T3")
        staged.rename(self.base / "saved")
        staged.mkdir()
        sentinel = staged / "outro"
        sentinel.touch()
        with patch.object(storage.shutil, "rmtree") as remove:
            fresh = self.restart()
            self.assertFalse(remove.called, "apagou pasta trocada")
            self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked", "bloqueio nao persistiu")
            self.assertIn(self.pid, fresh._root_state.delete_blocked, "bloqueio so em disco")
            snapshot = self.registry.path.read_bytes()
            fresh.kernel.attach()
            self.assertEqual(self.registry.path.read_bytes(), snapshot, "bloqueio instavel")
        self.assertTrue(sentinel.is_file())

    def test_device(self):
        staged = self.interrupt("T1")
        directory = project_folders.directory
        def changed(path):
            info = directory(path)
            if path == staged and info:
                return SimpleNamespace(st_dev=info.st_dev + 1, st_ino=info.st_ino)
            return info

        with patch.object(storage.project_folders, "directory", changed):
            self.restart()
        self.assertTrue(staged.exists(), "desfez em outro volume")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")

    def reparse(self, target):
        original = Path.lstat
        def observed(path):
            info = original(path)
            if path == target:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                                       st_dev=info.st_dev, st_ino=info.st_ino)
            return info
        return patch.object(Path, "lstat", observed)

    def test_parent_reparse(self):
        with self.reparse(self.folder.parent):
            with self.assertRaises(storage.StorageError, msg="aceitou pai reparse"):
                self.store.delete_project(self.pid, True)
        self.assertTrue(self.folder.is_dir())

    def test_internal_reparse(self):
        child = self.folder / "inside"
        child.mkdir()
        mark = child / "deep"
        mark.touch()
        with self.reparse(mark):
            with self.assertRaises(storage.StorageError, msg="aceitou reparse interno"):
                self.store.delete_project(self.pid, True)
        self.assertTrue(mark.is_file())

    def test_before_remove(self):
        def replace(point):
            if point == "T3":
                staged = Path(self.data()["tombstones"][self.pid]["staged"])
                staged.rename(self.base / "saved")
                staged.mkdir()

        self.registry.hook = replace
        with patch.object(storage.shutil, "rmtree") as remove:
            with self.assertRaisesRegex(kernel.KernelError, "commit_unknown"):
                self.store.delete_project(self.pid, True)
            self.assertFalse(remove.called, "T4 sem revalidar")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")

    def test_staged_reparse(self):
        staged = self.interrupt("T3")
        mark = staged / "GDD.md"
        with self.reparse(mark), patch.object(storage.shutil, "rmtree") as remove:
            self.restart()
            self.assertFalse(remove.called, "retomada seguiu reparse")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")
        self.assertTrue(mark.exists())

    def test_during_scan(self):
        staged = self.interrupt("T3")
        inspect = project_folders.check_tree
        def replace(path):
            inspect(path)
            if path == staged:
                staged.rename(self.base / "saved")
                staged.mkdir()

        with patch.object(storage.project_folders, "check_tree", replace), patch.object(storage.shutil, "rmtree") as remove:
            self.restart()
            self.assertFalse(remove.called, "troca durante varredura")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")

    def test_indexed_staged(self):
        other = self.store.create_project("B")
        staged = self.interrupt("T3")
        child = staged / "B"
        self.store.project_path(other["id"]).rename(child)
        idx = self.store._read_index()
        idx["projects"][0].update(folder=str(child), location=str(child))
        self.store._write_index(idx)
        with patch.object(storage.shutil, "rmtree") as remove:
            self.restart()
            self.assertFalse(remove.called, "quarentena contem projeto")
        self.assertTrue(child.is_dir())
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")

    def test_no_overwrite(self):
        staged = self.interrupt("T1")
        self.folder.mkdir()
        with patch.object(storage.shutil, "rmtree") as remove:
            self.restart()
            self.assertFalse(remove.called)
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")
        self.assertTrue(staged.exists())
        self.assertTrue(self.folder.is_dir())

    def test_quarantine_name(self):
        staged = self.interrupt("T3")
        other = staged.with_name("x" + staged.name[1:])
        staged.rename(other)
        data = self.data()
        data["tombstones"][self.pid]["staged"] = str(other)
        data["seq"] += 1
        self.registry.path.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(storage.shutil, "rmtree") as remove:
            self.restart()
            self.assertFalse(remove.called, "aceitou caminho livre")
        self.assertEqual(self.data()["tombstones"][self.pid]["phase"], "blocked")

    def test_delete_mutants(self):
        expected = {"M18", "GENERAL", "STAGE", "M19", "ANCESTOR", "WORKTREE", "ATTACH", "CONTAINS",
                    "DEV", "INO", "PARENT", "REPARSE", "TREE", "NAME", "UNDO", "BACKUP", "TERMINAL",
                    "BLOCKED", "EPOCH", "SCAN", "NESTED", "T0", "T1", "T2", "T3", "T4", "T5",
                    "ONERROR", "CHMOD", "UNLINK", "READONLY", "HARDLINK", "RO_PARENT", "RO_PATH",
                    "RO_DEV", "RO_INO", "RO_OPERATION", "RO_ERROR", "DIAG", "PENDING", "RETRY", "OSERROR",
                    "INTEGRITY"}
        self.assertEqual({row[0] for row in CORPUS}, expected, "corpus incompleto")
        self.assertEqual(len(CORPUS), len(expected), "mutante duplicado")
        sources = {mod: Path(mod.__file__).read_text(encoding="utf-8") for mod in (storage, reg, project_folders)}
        for case in sorted({row[-2] for row in CORPUS}):
            result = type(self)("test_" + case).run()
            self.assertTrue(result.wasSuccessful() and not result.skipped, (case, result.errors, result.failures))
        for name, module, old, new, case, reason in CORPUS:
            with self.subTest(mutant=name), ExitStack() as stack:
                source = sources[module]
                self.assertEqual(source.count(old), 1, "alvo ambiguo")
                self.assertNotEqual(old, new)
                variant = ModuleType(module.__name__ + "_mutant")
                variant.__package__ = module.__package__
                stack.enter_context(patch.dict(sys.modules, {variant.__name__: variant}))
                exec(compile(source.replace(old, new), "<mutant-" + name + ">", "exec"), vars(variant))
                if module is storage:
                    stack.enter_context(patch.object(sys.modules[__name__], "storage", variant))
                elif module is reg:
                    stack.enter_context(patch.multiple(storage, LifecycleRegistry=variant.LifecycleRegistry,
                                                       RegistryError=variant.RegistryError))
                else:
                    stack.enter_context(patch.object(storage, "project_folders", variant))
                result = type(self)("test_" + case).run()
                self.assertEqual(result.testsRun, 1)
                self.assertFalse(result.errors or result.skipped or result.unexpectedSuccesses
                                 or result.expectedFailures, result.errors)
                self.assertEqual(len(result.failures), 1, "mutante vivo")
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


CORPUS = (
    ("M18", storage, 'monotonic_updated(p.get("updated"), _now())', "_now()", "b10m", "relogio regressivo"),
    ("GENERAL", storage, 'updated=monotonic_updated(entry.get("updated"), _now())', "updated=_now()",
     "b10m", "geral regrediu"),
    ("STAGE", storage, 'entry["updated"] = monotonic_updated(entry.get("updated"), _now())',
     'entry["updated"] = _now()', "b10m", "etapa regrediu"),
    ("M19", project_folders, "candidate.is_relative_to(other) or ", "", "create_inside", "criou dentro"),
    ("ANCESTOR", project_folders, " or other.is_relative_to(candidate)", "", "create_ancestor", "criou ancestral"),
    ("WORKTREE", storage, "or project_folders.inside_worktree(proj_dir)", "", "worktree", "criou dentro"),
    ("ATTACH", storage, "blocked = project_folders.ancestors(entries, self.projects_dir)", "blocked = set()",
     "ancestor", "ancestral sem bloqueio"),
    ("CONTAINS", storage, "if project_id in project_folders.ancestors(entries, self.projects_dir):", "if False:",
     "ancestor", "codigo ancestral"),
    ("DEV", storage, 'info.st_dev == stone["dev"] and ', "", "device", "desfez em outro volume"),
    ("INO", storage, ' and info.st_ino == stone["ino"]', "", "swapped", "apagou pasta trocada"),
    ("PARENT", project_folders, "for parent in reversed(path.parents):", "for parent in ():",
     "parent_reparse", "aceitou pai reparse"),
    ("REPARSE", project_folders, 'getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT', "0",
     "internal_reparse", "aceitou reparse interno"),
    ("TREE", storage, "project_folders.check_tree(tree)", "pass",
     "staged_reparse", "retomada seguiu reparse"),
    ("SCAN", storage, "or not os.path.samestat(info, verified)", "", "during_scan", "troca durante varredura"),
    ("NESTED", storage, " or other.is_relative_to(staged)", "", "indexed_staged", "quarentena contem projeto"),
    ("NAME", project_folders, "not staged.name.startswith(prefix)", "False", "quarantine_name", "aceitou caminho livre"),
    ("UNDO", storage, 'os.replace(stone["staged"], stone["original"])', "pass", "rollback", "T1 sem desfazer"),
    ("BACKUP", reg, "writes.write(self.backup, current.raw)\n        elif current.data", "pass\n        elif current.data",
     "rollback", "backup revive staged"),
    ("TERMINAL", storage, "root.deleted_folders = folders", "pass", "terminal", "caminho terminal livre"),
    ("BLOCKED", storage, 'if stone["phase"] == "blocked":', "if False:", "swapped", "bloqueio so em disco"),
    ("EPOCH", reg, "if (project and pid not in states and pid not in facts.terminal", "if (False",
     "partial_remove", "epoca duplicada"),
    *((f"T{n}", storage, f'registry.hook("T{n}")', "pass", "phases", "ordem T0-T5") for n in range(6)),
    ("ONERROR", storage, ", onerror=partial(self._retry_readonly, stone)", "", "readonly_retry", "T4 sem callback"),
    ("CHMOD", storage, "os.chmod(name, stat.S_IWRITE)", "pass", "readonly_retry", "faltou chmod"),
    ("UNLINK", storage, "        operation(name)\n", "        pass\n", "readonly_retry", "faltou repetir unlink"),
    ("READONLY", project_folders, 'bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY)',
     "True", "readonly_retry", "gravavel"),
    ("HARDLINK", project_folders, " and info.st_nlink == 1", "", "readonly_retry", "hardlink"),
    ("RO_PARENT", project_folders, "_regular_component(current)", "pass", "readonly_retry", "pai reparse"),
    ("RO_PATH", project_folders, ' or ".." in path.parts', "", "readonly_retry", "fora da quarentena"),
    ("RO_DEV", project_folders, ' or folder.st_dev != stone["dev"]', "", "readonly_retry", "volume trocado"),
    ("RO_INO", project_folders, ' or folder.st_ino != stone["ino"]', "", "readonly_retry", "pasta trocada"),
    ("RO_OPERATION", storage, "operation is not os.unlink or ", "", "readonly_retry", "operacao indevida"),
    ("RO_ERROR", storage, " or not isinstance(error, PermissionError)", "",
     "readonly_retry", "erro sem relacao com permissao"),
    ("DIAG", storage, "if isinstance(exc.__cause__, _DeletePending):", "if False:", "delete_pending", "sem diagnostico"),
    ("PENDING", storage, "                        blocked.add(pid)", "                        pass",
     "delete_pending", "pendencia sem bloqueio"),
    ("RETRY", storage, "except (OSError, _DeletePending):", "except OSError:", "delete_pending", "T4 derrubou attach"),
    ("OSERROR", storage, "except (OSError, _DeletePending):", "except _DeletePending:",
     "recovery_oserror", "E/S derrubou attach"),
    ("INTEGRITY", storage, "except (OSError, _DeletePending):", "except (OSError, _DeletePending, RegistryError):",
     "recovery_integrity", "integridade ignorada"),
)
