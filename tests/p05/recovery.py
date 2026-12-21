"""Regressões de interoperabilidade. test_kernel fornece HTTP e a raiz da C0."""
from contextlib import nullcontext
from http.client import HTTPConnection
import inspect
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import textwrap
from unittest.mock import patch

from app.lia import kernel, lifecycle_registry as reg, local_server, project_folders, runtime_owner, storage
import run


class RecoveryCases:
    route = "/api/storage/accept-index"
    fake = "X" * 43

    def post(self, path, body):
        self.http.owner_verifier = local_server._digest_owner_token(self.fake)
        conn = HTTPConnection(*self.http.server_address, timeout=10)
        try:
            conn.request("POST", path, json.dumps(body), {"Authorization": "Bearer " + self.fake})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def change(self, **fields):
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": False, "status": "ativo", **fields})
        self.store.kernel.attach()

    def divergent(self):
        self.store.archive_project(self.pid)
        self.change(name="Outro")
        issues = self.store.lifecycle_issues()
        self.assertEqual([i["code"] for i in issues], ["diverged"], "divergencia invisivel")
        return dict(project_id=self.pid, revision=issues[0]["revision"], confirm=True)

    def test_legacy(self):
        store = self.store
        beta = store.create_project("Beta")["id"]
        gamma = store.create_project("Gama")["id"]
        store.archive_project(self.pid)
        token = store.kernel.current(self.pid)["token"]
        with store.stage_lock:
            store._update_entry(beta, {"archived": True, "status": "arquivado"})
        store.write_doc(gamma, "GDD.md", "texto")
        self.change()
        self.assertEqual(store.kernel.current(self.pid)["state"], "open", "reabertura nao reconhecida")
        self.assertNotEqual(store.kernel.current(self.pid)["token"], token, "token reutilizado")
        self.assertEqual(store.kernel.current(beta)["state"], "archived")
        self.assertEqual(store.read_doc(gamma, "GDD.md"), "texto")
        path = store.kernel.registry.path
        before = path.read_bytes()
        log = json.loads(before).get("recovery_log", [])
        self.assertEqual({e["pid"] for e in log if e["action"] == "legacy-index"}, {self.pid, beta}, "sem auditoria")
        store.kernel.attach()
        self.assertEqual(path.read_bytes(), before)
        store.write_doc(self.pid, "GDD.md", "ok")
        store.reopen_project(beta)

    def test_changed_directory(self):
        self.store.archive_project(self.pid)
        folder = self.store.project_path(self.pid)
        folder.rename(folder.with_name("antes"))
        folder.mkdir()
        self.change()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged", "aceitou outra pasta")
        with self.assertRaises(storage.ProjectTransitionError):
            self.store.write_doc(self.pid, "GDD.md", "bloquear")
        self.change(status="arquivado")
        self.assertNotIn("revision", self.store.lifecycle_issues()[0])

    def test_manual(self):
        body = self.divergent()
        store = self.store
        registry = store.kernel.registry
        before = [p.read_bytes() for p in (registry.path, registry.backup, registry.reference)]
        self.assertEqual(self.api_request("POST", self.route, body)[0], 403, "sem proprietario")
        with patch.object(self.server, "_local_engine_access", return_value=False):
            self.assertEqual(self.post(self.route, body)[0], 403, "fora de loopback")
        self.assertEqual(self.post(self.route, dict(body, confirm=1))[0], 400, "sem confirmacao")
        self.assertEqual(self.post(self.route, dict(body, revision="0" * 64))[0], 409, "sem CAS")
        self.assertEqual(self.post(self.route, dict(body, extra=True))[0], 400)
        self.assertEqual(self.post(self.route, body), (200, dict(project_id=self.pid, state="open", replayed=False)))
        event = json.loads(registry.path.read_bytes())["recovery_log"][-1]
        self.assertEqual(event["action"], "accept-index")
        base = registry.reference.parent / (registry.reference.stem + ".recovery-" + event["backup"])
        self.assertTrue((base / "reference.json").is_file(), "referencia sem backup")
        self.assertEqual([(base / n).read_bytes() for n in ("registry.json", "registry.json.bak", "reference.json")],
                         before, "backup inexato")
        store.kernel.attach()
        self.assertEqual(self.post(self.route, body), (200, dict(project_id=self.pid, state="open", replayed=True)))
        self.assertEqual(len(list(base.parent.glob(registry.reference.stem + ".recovery-*"))), 1)
        store.write_doc(self.pid, "GDD.md", "ok")

    def test_failed_backup(self):
        body = self.divergent()
        registry = self.store.kernel.registry
        before = registry.path.read_bytes()
        with patch.object(registry, "_preserve", side_effect=OSError):
            self.assertEqual(self.post(self.route, body)[0], 500)
        self.assertEqual(registry.path.read_bytes(), before)
        self.store.kernel.attach()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")

    def test_stale_confirmation(self):
        body = self.divergent()
        registry = self.store.kernel.registry
        path = self.store._index_path
        before = path.read_bytes()
        changed = before.replace(b"Outro", b"Novo")
        path.write_bytes(changed)
        self.assertEqual(self.post(self.route, body)[0], 409, "indice alterado aceito")
        path.write_bytes(before)

        def crash(point):
            if point == "P1":
                raise OSError

        with patch.object(registry, "hook", crash):
            self.assertEqual(self.post(self.route, body)[0], 500)
        path.write_bytes(changed)
        self.store.kernel.attach()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged", "aceitou outro indice apos P1")
        self.assertEqual(json.loads(registry.path.read_bytes())["recovery_log"][-1]["action"], "accept-stale")
        self.assertEqual(self.post(self.route, body)[0], 409)

    def test_cli(self):
        self.divergent()
        root = self.store.projects_dir
        owner = SimpleNamespace(storage=self.store)
        with (patch.object(runtime_owner, "owned_runtime", return_value=nullcontext(owner)),
              patch.object(local_server, "owner_verifier", return_value=local_server._digest_owner_token(self.fake)),
              patch.object(run.getpass, "getpass", side_effect=["bad", "Y" * 43, self.fake, self.fake, self.fake]),
              patch("builtins.input", side_effect=["", "ACEITAR"]), patch("builtins.print")):
            with self.assertRaises(ValueError, msg="formato aceito"):
                run._private_owner_token()
            with self.assertRaises(storage.StorageError, msg="CLI sem dono"):
                run._accept_index(root, self.pid)
            self.assertEqual(run._accept_index(root, self.pid), 1, "CLI sem confirmacao")
            self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")
            self.assertEqual(run._accept_index(root, self.pid), 0)
            self.assertEqual(run._accept_index(root, self.pid), 0)
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "open")

    def test_root_only(self):
        store = self.store
        root = store.projects_dir
        other = store.create_project("Segundo")["id"]
        store.write_doc(other, "GDD.md", "original")
        snap = root.with_name(root.name + "-saved")
        shutil.copytree(root, snap)
        store.archive_project(self.pid)
        previous = json.loads(store.kernel.registry.reference.read_bytes())
        root.rename(root.with_name(root.name + "-after"))
        snap.rename(root)
        fresh = storage.Storage(root)
        fresh.kernel.attach()
        data = json.loads(fresh.kernel.registry.path.read_bytes())
        self.assertEqual([p["state"] for p in data["projects"].values()], ["open", "open"], "falsa divergencia")
        self.assertGreater(data["seq"], previous["seq"])
        self.assertNotEqual(data["anchor"]["generation"], previous["anchor"]["generation"])
        self.assertEqual(data["recovery_log"][-1]["action"], "restore-root")
        self.assertEqual(fresh.read_doc(other, "GDD.md"), "original")
        fresh.write_doc(self.pid, "GDD.md", "depois")
        fresh.archive_project(other)

    def test_terminal_restore(self):
        root = self.store.projects_dir
        saved = root.with_name(root.name + "-saved")
        shutil.copytree(root, saved)
        self.store.delete_project(self.pid, True)
        root.rename(root.with_name(root.name + "-after"))
        saved.rename(root)
        fresh = storage.Storage(root)
        fresh.kernel.attach()
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted")
        with self.assertRaises(storage.ProjectTransitionError):
            fresh.write_doc(self.pid, "GDD.md", "bloquear")

    def test_earlier_generation(self):
        store = self.store
        root = store.projects_dir
        store.archive_project(self.pid)
        saved = root.with_name(root.name + "-earlier")
        shutil.copytree(root, saved)
        store.reopen_project(self.pid)
        previous = json.loads(store.kernel.registry.reference.read_bytes())["seq"]
        root.rename(root.with_name(root.name + "-latest"))
        saved.rename(root)
        restored = storage.Storage(root)
        restored.kernel.attach()
        self.assertEqual(restored.kernel.current(self.pid)["state"], "archived")
        self.assertTrue(restored.get_entry(self.pid)["archived"])
        self.assertGreater(json.loads(restored.kernel.registry.reference.read_bytes())["seq"], previous)
        restored.reopen_project(self.pid)

    def test_quarantine(self):
        with patch.object(storage.shutil, "rmtree", side_effect=PermissionError):
            with self.assertRaises(storage.StorageError):
                self.store.delete_project(self.pid, True)
        registry = self.store.kernel.registry
        stone = json.loads(registry.path.read_bytes())["tombstones"][self.pid]
        Path(stone["original"]).mkdir()
        self.store.kernel.attach()
        (self.store.projects_dir / ".other.pending-delete-0123abcd").mkdir()
        status, health = self.api_request("GET", "/api/storage/health", None)
        self.assertEqual(status, 200)
        self.assertEqual(health["quarantine_count"], 2, "quarentena invisivel")
        self.assertEqual({i["phase"] for i in health["issues"] if i["code"] == "quarantine"},
                         {"blocked", "untracked"})
        self.assertTrue(Path(stone["staged"]).exists())
        self.assertNotIn(stone["staged"], str(health))

    def test_export(self):
        store = self.store
        store.write_doc(self.pid, "GDD.md", "texto")
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        self.assertEqual(self.request("POST", "/export", body)[0], 403, "export sem dono")
        self.assertEqual(self.post(route, dict(body, confirm=1))[0], 400)
        for names in (["../GDD.md"], ["JOURNAL.md"], ["assets.json"], ["GDD.md"] * 2, []):
            self.assertEqual(self.post(route, dict(body, documents=names))[0], 400, "lista insegura")
        observed = []
        send = self.server._send_json

        def sending(*args):
            gate = store.kernel._gates[self.pid]
            observed.append((gate.transmitting(), store.stage_lock.held_by_me()))
            send(*args)

        with patch.object(self.server, "_send_json", sending):
            self.assertEqual(self.post(route, body), (200, dict(schema_version=1, project_id=self.pid,
                                                                documents={"GDD.md": "texto"})))
        self.assertEqual(observed, [(True, False)], "envio sem lease")
        with store.export_documents(self.pid, ["GDD.md"], confirm=True):
            with self.assertRaisesRegex(kernel.KernelError, "inflight"):
                store.archive_project(self.pid)
        path = store.project_path(self.pid) / "GDD.md"
        os.link(path, path.with_suffix(".copy"))
        self.assertEqual(self.post(route, body)[0], 400, "hardlink exportado")
        path.with_suffix(".copy").unlink()
        path.write_bytes(b"SQLite format 3\0")
        self.assertEqual(self.post(route, body)[0], 400)
        path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        self.assertEqual(self.post(route, body)[0], 400)
        store.archive_project(self.pid)
        self.assertEqual(self.post(route, body)[0], 409)
        self.change(name="Divergente")
        self.assertEqual(self.post(route, body)[0], 409)

    def test_export_identity(self):
        store = self.store
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        store.write_doc(self.pid, "GDD.md", "original")
        store.archive_project(self.pid)
        store.reopen_project(self.pid)
        self.assertEqual(self.post(route, body)[0], 200)
        with patch.object(store._root_state, "pending_deletes", {self.pid}):
            self.assertEqual(self.post(route, body)[0], 409)
        folder = store.project_path(self.pid)
        folder.rename(folder.with_name("original"))
        folder.mkdir()
        (folder / "GDD.md").write_bytes(b"outra pasta")
        self.assertEqual(self.post(route, body)[0], 409, "exportou pasta substituida")

    def test_siblings(self):
        directory = SimpleNamespace(name="A", is_dir=lambda **_: True,
                                    stat=lambda **_: SimpleNamespace(st_file_attributes=1024))
        with patch.object(os, "scandir", return_value=nullcontext([directory])):
            self.assertEqual(project_folders.ordinary_children(self.store.projects_dir), set(), "reparse ignorado")
        with patch.object(project_folders, "canonical", wraps=project_folders.canonical) as resolved:
            self.store.create_project("B")
            self.assertNotIn(self.store.project_path(self.pid), [c.args[0] for c in resolved.call_args_list])

    def test_recovery_mutants(self):
        for obj, name, old, new, oracle, reason in MUTANTS:
            with self.subTest(function=name, target=old):
                fn = getattr(obj, name)
                source = textwrap.dedent(inspect.getsource(fn))
                self.assertEqual(source.count(old), 1, "alvo ambiguo")
                env = dict(inspect.unwrap(fn).__globals__)
                exec(compile(source.replace(old, new), "<mutant>", "exec"), env)
                with (patch.object(obj, name, env[name]),
                      patch.object(storage, "accept_revision", reg.accept_revision),
                      patch.object(self.server, "storage", runtime_owner.StorageProxy())):
                    result = type(self)("test_" + oracle).run()
                self.assertFalse(result.errors or result.skipped, result.errors)
                self.assertEqual(len(result.failures), 1, "mutante vivo")
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


MUTANTS = (
    (reg, "_audit", 'data["recovery_log"] =', "discard =", "legacy", "sem auditoria"),
    (reg, "accept_revision", 'evidence["index"], evidence["entries"].get(pid)', "None", "stale_confirmation",
     "indice alterado aceito"),
    (reg, "_restored_projects", "result.add(pid)", "pass", "root_only", "falsa divergencia"),
    (reg.LifecycleRegistry, "_reconcile", "if (trusted and", "if (False and", "legacy", "reabertura nao reconhecida"),
    (reg.LifecycleRegistry, "_preserve", "if source.raw is not None:", 'if name != "reference.json" and source.raw is not None:',
     "manual", "referencia sem backup"),
    (storage._IndexProjection, "evidence", "[info.st_dev, info.st_ino]", "[1, 1]", "changed_directory", "aceitou outra pasta"),
    (storage.Storage, "lifecycle_issues", "issues.append(issue)", "pass", "manual", "divergencia invisivel"),
    (storage.Storage, "recover_index_state", "confirm is not True", "False", "manual", "sem confirmacao"),
    (storage.Storage, "export_documents", " or len(set(names)) != len(names)", "", "export", "lista insegura"),
    (storage.Storage, "export_documents", 'witness["disk"] != observed["disk"]', "False",
     "export_identity", "exportou pasta substituida"),
    (project_folders, "ordinary_children", "& stat.FILE_ATTRIBUTE_REPARSE_POINT", "& 0", "siblings", "reparse ignorado"),
    (run, "_private_owner_token", "if not OWNER_TOKEN.fullmatch(token):", "if False:", "cli", "formato aceito"),
    (run, "_accept_index", '!= "ACEITAR"', '== "ACEITAR"', "cli", "CLI sem confirmacao"),
)
