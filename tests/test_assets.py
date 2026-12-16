"""Assets locais: contrato declarativo, integridade, origem e revisão sem engine."""
import ast
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import assets, planning, resource_catalog
from app.lia.storage import Storage, StorageError

class TestAssets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Storage(Path(self.tmp.name))
        self.pid = self.store.create_project("Assets locais")["id"]
        self.folder = self.store.project_path(self.pid)
        (self.folder/"arte").mkdir()
        (self.folder/"arte"/"personagem.png").write_bytes("png fictício, não imagem validada".encode())
        self.input = {"path":"arte/personagem.png","category":"image","source_kind":"third_party",
                      "source_ref":"autor informado pelo Dev","license_note":"licença a revisar",
                      "target_ref":"","note":"sprite provisório"}

    def test_register_integrity_declared_only_no_copy_or_automatic_qa(self):
        rec = assets.register(self.store,self.pid,self.input)
        self.assertEqual(rec["integrity"],"intact")
        self.assertFalse(rec["license_verified"])
        self.assertFalse(rec["engine_integrated"])
        self.assertNotIn("png fictício", json.dumps(rec))
        self.assertNotIn("png fictício",(self.folder/"assets.json").read_text())
        self.assertFalse((self.folder/"qa.json").exists())
        with self.assertRaises(StorageError): assets.register(self.store,self.pid,self.input)
        (self.folder/"arte"/"personagem.png").write_bytes(b"outros bytes")
        self.assertEqual(assets.list_assets(self.store,self.pid)[0]["integrity"],"changed")
        (self.folder/"arte"/"personagem.png").unlink()
        self.assertEqual(assets.list_assets(self.store,self.pid)[0]["integrity"],"unavailable")

    def test_invalid_paths_metadata_and_symlink_cannot_write(self):
        for rel in ("../fora.png","/tmp/fora.png","arte/../personagem.png",
                    "arte\\personagem.png","assets.json","personagem.exe","arte/personagem.png/.."):
            with self.assertRaises(StorageError, msg=rel):
                assets.register(self.store,self.pid,{**self.input,"path":rel})
        for bad in ({"source_kind":[]},{"category":[]},{"source_ref":""},
                    {"license_note":None},{"note":"x"*1000},{"extra":True}):
            with self.assertRaises(StorageError, msg=repr(bad)):
                assets.register(self.store,self.pid,{**self.input,**bad})
        outside=Path(self.tmp.name)/"private.png"
        outside.write_bytes(b"private")
        try: (self.folder/"arte"/"link.png").symlink_to(outside)
        except (OSError, NotImplementedError): pass
        else:
            with self.assertRaises(StorageError):
                assets.register(self.store,self.pid,{**self.input,"path":"arte/link.png"})
        self.assertFalse((self.folder/"assets.json").exists())

    def test_edit_requires_fresh_revision_and_cannot_replace_path_or_hash(self):
        rec=assets.register(self.store,self.pid,self.input)
        meta={k:v for k,v in self.input.items() if k!="path"}
        with self.assertRaises(StorageError):
            assets.update(self.store,self.pid,rec["id"],{**meta,"expected_revision":rec["metadata_revision"],"confirm":False})
        with self.assertRaises(StorageError):
            assets.update(self.store,self.pid,rec["id"],{**meta,"path":"other.png",
                "expected_revision":rec["metadata_revision"],"confirm":True})
        changed=assets.update(self.store,self.pid,rec["id"],{**meta,"source_kind":"own",
                    "source_ref":"criado por mim", "expected_revision":rec["metadata_revision"],"confirm":True})
        self.assertEqual(changed["sha256"],rec["sha256"])
        self.assertEqual(changed["bytes"],rec["bytes"])
        self.assertNotEqual(changed["metadata_revision"],rec["metadata_revision"])
        with self.assertRaises(StorageError):
            assets.update(self.store,self.pid,rec["id"],{**meta,"expected_revision":rec["metadata_revision"],"confirm":True})

    def test_archived_project_blocks_writes_but_keeps_catalog_readable(self):
        rec=assets.register(self.store,self.pid,self.input)
        self.store.archive_project(self.pid)
        with self.assertRaises(StorageError): assets.register(self.store,self.pid,
            {**self.input,"path":"arte/outra.png"})
        meta={k:v for k,v in self.input.items() if k!="path"}
        with self.assertRaises(StorageError): assets.update(self.store,self.pid,rec["id"],
            {**meta,"expected_revision":rec["metadata_revision"],"confirm":True})
        self.assertEqual(len(assets.list_assets(self.store,self.pid)),1)

    def test_corruption_is_visible_and_backup_recovery_checks_semantics(self):
        assets.register(self.store,self.pid,self.input)
        path=self.folder/"assets.json"
        stored=self.store.read_structured(self.pid,"assets.json")
        self.store.write_structured(self.pid,"assets.json",[{**stored[0],"sha256":"not-a-sha"}])
        with self.assertRaises(StorageError): assets.list_assets(self.store,self.pid)
        issue=next(i for i in self.store.inspect_json_issues() if i["name"]=="assets.json")
        self.assertTrue(issue["backup_available"])
        self.store.recover_json("assets.json",self.pid,confirm=True)
        self.assertEqual(assets.list_assets(self.store,self.pid)[0]["integrity"],"intact")

    def test_http_routes_validate_and_return_only_metadata(self):
        import app.server as server
        with patch.object(server,"storage",self.store):
            http=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
            thread=threading.Thread(target=http.serve_forever,daemon=True)
            thread.start()
            base=f"http://127.0.0.1:{http.server_address[1]}/api/projects/{self.pid}/assets"
            def req(method,url,body=None):
                request=Request(url,method=method,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type":"application/json"})
                with urlopen(request,timeout=5) as response: return json.load(response)
            try:
                self.assertEqual(req("GET",base),{"assets":[]})
                rec=req("POST",base,self.input)
                self.assertNotIn("png fictício",str(req("GET",base)))
                with self.assertRaises(HTTPError) as error:
                    req("PUT",base+"/"+rec["id"],{"confirm":True})
                with error.exception as response:
                    self.assertEqual(response.code, 400)
                meta={k:v for k,v in self.input.items() if k!="path"}
                result=req("PUT",base+"/"+rec["id"],{
                    **meta,"expected_revision":rec["metadata_revision"],"confirm":True})
                self.assertEqual(result["path"],self.input["path"])
                self.assertFalse(result["engine_integrated"])
            finally:
                http.shutdown();thread.join(5);http.server_close()

    def test_catalog_and_library_are_local_and_have_no_export_route(self):
        import app.server as server
        from app.lia import headless

        project = f"/api/projects/{self.pid}"
        catalog = project + "/assets/resource-catalog"
        request = SimpleNamespace(server=SimpleNamespace(), _body={})
        with patch.object(server, "storage", self.store):
            for bind, client in (("0.0.0.0", "127.0.0.1"), ("127.0.0.1", "192.0.2.1")):
                request.server.server_address = (bind, 8080)
                request.client_address = (client, 5000)
                request._body = {"skill_id": "lia-user-000000000001"}
                for request.path, request.command in (
                    ("/api/skills", "GET"), ("/api/skills/lia-user-000000000001", "GET"),
                    ("/api/skills", "POST"), (project + "/assets", "GET"),
                    (project + "/tasks/module/task/draft", "POST"),
                    (project + "/tasks/module/task/draft-jobs", "POST"),
                    (catalog + "/search", "POST"), (project + "/export", "POST"),
                ):
                    with self.subTest(bind=bind, client=client, route=request.path):
                        self.assertEqual(server.Handler._dispatch_api(request)[1], 403)
            request.server.server_address = ("127.0.0.1", 8080)
            request.client_address = ("127.0.0.1", 5000)
            self.assertFalse(headless.coordinator_route("POST", (project + "/export")[1:].split("/")))
            request._body = {}
            for request.command in ("GET", "POST"):
                for request.path in ("/api/library", "/api/library/local", "/api/library/index",
                                     "/api/library/export", "/api/skills/export", catalog + "/export"):
                    with self.subTest(method=request.command, route=request.path):
                        result = server.Handler._dispatch_api(request)
                        if result is not None:  # None vira 404 no handler
                            self.assertIn(result[1], (400, 403, 404))
                        self.assertFalse(headless.coordinator_route(request.command, request.path[1:].split("/")))

    def test_only_explicit_project_api_uses_tree_export(self):
        # Uma nova dependência no headless, handoff, backup ou Hub exige revisão.
        root = Path(__file__).resolve().parents[1]
        consumers = []
        for source in [root / "desktop.py", *(root / "app").rglob("*.py")]:
            code = source.read_text(encoding="utf-8-sig")
            if "export_project" not in code:
                continue
            for node in ast.walk(ast.parse(code)):
                if isinstance(node, ast.Attribute) and node.attr == "export_project":
                    consumers.append(source.relative_to(root).as_posix())
        self.assertEqual(consumers, ["app/server.py"])

    def test_project_export_disabled_before_reading_project_or_destination(self):
        destination = self.folder.parent / "exports"
        with patch.dict(os.environ), patch.object(self.store, "get_entry") as lookup:
            os.environ.pop("LIA_ENABLE_TREE_EXPORT", None)
            for value in (None, "", "0", "true", "yes", "01", " 1", "1 "):
                if value is not None:
                    os.environ["LIA_ENABLE_TREE_EXPORT"] = value
                with self.subTest(value=value), self.assertRaises(StorageError) as error:
                    self.store.export_project(self.pid, str(destination))
                self.assertEqual(str(error.exception), "Exportação da pasta do projeto desabilitada neste candidato.")
            lookup.assert_not_called()
        self.assertFalse(destination.exists())

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_blocks_local_catalog_and_recovery_files(self):
        destination = self.folder.parent / "exports"
        databases = [f"arte/catalog{extension}{suffix}"
                     for extension in (".sqlite", ".SQLITE3", ".db", ".Db3")
                     for suffix in ("", ".bak", ".OLD", ".tmp", ".bak.OLD.tmp", "-wal", "-shm", "-journal", ".bak.txt")]
        for name in ("assets.json", "ASSETS.JSON.bak", "assets.json.corrupt-1", "_skills",
                     ".resource-staging", "catalog.sqlite", "catalog.sqlite-wal", "arte/cache.sqlite",
                     "catalog.sqlite.bak", "catalog.sqlite3", "catalog.db", ".db", ".sqlite3", *databases):
            with self.subTest(name=name):
                source = self.folder / name
                source.write_bytes(b"local")
                with patch("app.lia.storage.shutil.copytree") as copy, self.assertRaisesRegex(StorageError, "catálogo"):
                    self.store.export_project(self.pid, str(destination))
                copy.assert_not_called()
                self.assertFalse(destination.exists())
                self.assertEqual(source.read_bytes(), b"local")
                source.unlink()
        self.assertTrue(Path(self.store.export_project(self.pid, str(destination))).is_dir())

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_allows_similar_but_unrelated_names(self):
        names = ("safe.dbg", "manual.dbus.md", "catalog.sqliteinfo", "data.db.md", "note.sqlite3.txt",
                 ".environment", ".envrc.md", "id_rsa_notes", "id_ecdsa.pub.md", "key.pem.txt", "note.keymap")
        for name in names:
            (self.folder / "arte" / name).write_bytes(b"fixture")
        exported = Path(self.store.export_project(self.pid, str(self.folder.parent / "exports")))
        for name in names:
            with self.subTest(name=name):
                self.assertEqual((exported / "arte" / name).read_bytes(), b"fixture")

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_refuses_renamed_sqlite_by_header(self):
        destination = self.folder.parent / "exports"
        catalog = self.folder / "arte" / "renomeado.txt"
        db = sqlite3.connect(catalog)
        try:
            db.executescript("PRAGMA user_version=3; CREATE TABLE resources(id); INSERT INTO resources VALUES (1),(2);")
        finally:
            db.close()
        header = b"SQLite format 3\x00"
        for name, data in (("renomeado.txt", catalog.read_bytes()), ("sem_extensao", header),
                           ("imagem.PNG", header + b"fixture"), ("copia.old.tmp", header)):
            with self.subTest(name=name):
                source = catalog.with_name(name)
                source.write_bytes(data)
                with patch("app.lia.storage.shutil.copytree") as copy, self.assertRaises(StorageError) as error:
                    self.store.export_project(self.pid, str(destination))
                copy.assert_not_called()
                self.assertNotIn(name, str(error.exception))
                self.assertNotIn(str(self.folder), str(error.exception))
                self.assertFalse(destination.exists())
                self.assertEqual(source.read_bytes(), data)
                source.unlink()
        catalog.write_bytes(b"texto " + header)
        exported = Path(self.store.export_project(self.pid, str(destination)))
        self.assertEqual((exported / "arte" / catalog.name).read_bytes(), catalog.read_bytes())

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_refuses_private_names_before_copy(self):
        destination = self.folder.parent / "exports"
        keys = [name + suffix for name in ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
                for suffix in ("", ".pub")]
        for name in (".env", "arte/.env", "arte/.EnV.local", ".ENV.production.bak",
                     ".env-prod", ".env_backup", ".envrc", "arte/.ENVRC.old", "arte/.ENV-Test",
                     ".claude/skills/x/SKILL.md", "arte/.CLAUDE/skills/x/SKILL.md",
                     "arte/.Agents/other.txt", ".CODEX/config.toml", "arte/.Git/config",
                     "arte/privado.PEM", "cert.Key", "cert.pem.old", "cert.KEY.bak.tmp",
                     *keys, "arte/ID_RSA.pub", "arte/ID_ED25519.PUB.tmp", ".library-key"):
            with self.subTest(name=name):
                source = self.folder / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"fixture")
                with patch("app.lia.storage.shutil.copytree") as copy, self.assertRaises(StorageError) as error:
                    self.store.export_project(self.pid, str(destination))
                copy.assert_not_called()
                self.assertFalse(destination.exists())
                self.assertNotIn(source.name, str(error.exception))
                self.assertNotIn(str(self.folder), str(error.exception))
                source.unlink()
                for parent in source.parents:
                    if parent in (self.folder, self.folder / "arte"):
                        break
                    parent.rmdir()
        for name in (".claude", ".agents", ".codex", ".git"):
            with self.subTest(empty=name):
                folder = self.folder / name
                folder.mkdir()
                with self.assertRaises(StorageError):
                    self.store.export_project(self.pid, str(destination))
                self.assertFalse(destination.exists())
                folder.rmdir()

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_fails_closed_on_unreadable_header(self):
        destination = self.folder.parent / "exports"
        original_open = Path.open

        def deny_read(path, *args, **kwargs):
            if path.name == "personagem.png":
                raise PermissionError(str(path))
            return original_open(path, *args, **kwargs)

        with (patch.object(Path, "open", deny_read), patch("app.lia.storage.shutil.copytree") as copy,
              self.assertRaises(StorageError) as error):
            self.store.export_project(self.pid, str(destination))
        copy.assert_not_called()
        self.assertNotIn(str(self.folder), str(error.exception))
        self.assertFalse(destination.exists())

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_discards_partial_copy_and_late_sqlite(self):
        destination = self.folder.parent / "exports"
        destination.mkdir()
        marker = destination / "existente.txt"
        marker.write_bytes(b"preservar")
        original_copy = shutil.copytree

        def changed_copy(src, dest, *args, **kwargs):
            result = original_copy(src, dest, *args, **kwargs)
            if src == self.folder.resolve():  # só na volta da chamada externa de copytree
                (dest / "arte" / "personagem.png").write_bytes(b"SQLite format 3\x00")
            return result

        def partial_copy(src, dest, **kwargs):
            dest.mkdir()
            (dest / "partial").write_bytes(b"fixture")
            raise PermissionError(str(dest))

        for target, failure, message in (("shutil.copytree", changed_copy, "SQLite"),
                                         ("shutil.copytree", partial_copy, "exportar"),
                                         ("Storage._atomic_write", OSError(str(destination)), "exportar")):
            with self.subTest(failure=failure), patch("app.lia.storage." + target, side_effect=failure):
                with self.assertRaisesRegex(StorageError, message) as error:
                    self.store.export_project(self.pid, str(destination))
                self.assertNotIn(str(destination), str(error.exception))
                self.assertEqual(list(destination.iterdir()), [marker])
                self.assertEqual(marker.read_bytes(), b"preservar")

    @patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1")
    def test_project_export_refuses_alias_of_catalog_before_copy(self):
        catalog = self.folder.parent / "catalog.sqlite"
        catalog.write_bytes(b"local")
        alias = self.folder / "arte" / "alias.bin"
        alias.hardlink_to(catalog)
        destination = self.folder.parent / "exports"
        with self.assertRaisesRegex(StorageError, "vínculo"):
            self.store.export_project(self.pid, str(destination))
        self.assertFalse(destination.exists())
        self.assertEqual(catalog.read_bytes(), b"local")

    def test_resource_catalog_search_and_links_are_local_and_recoverable(self):
        import app.server as server

        catalog = Path(self.tmp.name).resolve() / "catalog.sqlite"
        db = sqlite3.connect(catalog)
        try:
            db.executescript("""
                PRAGMA user_version=3;
                CREATE TABLE resources (id TEXT, name TEXT, kind TEXT, category TEXT, compatibility TEXT,
                    availability TEXT, acquisition TEXT, license TEXT, rights_class TEXT, active INTEGER, path TEXT);
                CREATE VIRTUAL TABLE resource_search USING fts5(name, tokenize='unicode61 remove_diacritics 2');
                INSERT INTO resources VALUES ('fab:1', 'Cenário para Unreal', 'product', 'environment', 'Unreal 5',
                    'local', 'confirmed', 'Licença a conferir', 'RESEARCH_ONLY', 1, 'C:/privado/original.zip');
                INSERT INTO resources VALUES ('fab:2', 'Cenário retirado', 'product', 'environment', '',
                    'removed', 'unknown', '', 'RESEARCH_ONLY', 0, 'C:/privado/outro.zip');
                INSERT INTO resource_search(rowid, name) SELECT rowid, name FROM resources;
            """)
            db.executemany("INSERT INTO resources VALUES (?, ?, 'file', 'art', '', 'local', 'unknown', '', 'RESEARCH_ONLY', 1, NULL)",
                           [(f"file:{index:02d}", f"Paisagem {index}") for index in range(22)])
            db.execute("INSERT INTO resource_search(rowid, name) SELECT rowid, name FROM resources WHERE kind='file'")
            db.commit()
        finally:
            db.close()
        before = catalog.read_bytes()
        module = planning.create_module(self.store, self.pid, {"name": "Arte"})
        task = planning.create_task(self.store, self.pid, module["id"], {"name": "Selecionar cenário"})
        asset = assets.register(self.store, self.pid, self.input)
        local = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 8080)), client_address=("127.0.0.1", 5000))
        remote = SimpleNamespace(server=local.server, client_address=("192.0.2.5", 5000))
        base = ["assets", "resource-catalog"]
        with patch.object(server, "storage", self.store), patch.dict("os.environ", {resource_catalog.ENV_PATH: str(catalog)}):
            self.assertEqual(server.api_projects(remote, self.pid, base, "GET", None, {})[1], 403)
            page = server.api_projects(local, self.pid, base + ["search"], "POST", {"text": "cenario"}, {})
            self.assertEqual([item["resource_id"] for item in page["items"]], ["fab:1"])
            self.assertNotIn("privado", json.dumps(page))
            self.assertIsNone(page["next_offset"])
            first = resource_catalog.search({"text": "paisagem"})
            second = resource_catalog.search({"text": "paisagem", "offset": first["next_offset"]})
            self.assertEqual((len(first["items"]), len(second["items"]), second["next_offset"]), (20, 2, None))
            self.assertEqual(len({item["resource_id"] for item in first["items"] + second["items"]}), 22)
            body = {"resource_id": "fab:1", "revision": page["items"][0]["revision"],
                    "target_ref": "task:" + task["id"], "confirm": True}
            for invalid in ({"revision": "0" * 64}, {"target_ref": "task:ausente"}, {"confirm": False}, {"path": str(catalog)}):
                with self.assertRaises(StorageError):
                    assets.link_resource(self.store, self.pid, {**body, **invalid})
            linked, status = server.api_projects(local, self.pid, base + ["links"], "POST", body, {})
            self.assertEqual(status, 201)
            with patch.dict(os.environ, LIA_ENABLE_TREE_EXPORT="1"), self.assertRaisesRegex(StorageError, "catálogo"):
                self.store.export_project(self.pid, str(self.folder.parent / "exports"))
            with self.assertRaisesRegex(StorageError, "já vinculado"):
                assets.link_resource(self.store, self.pid, body)
            with self.assertRaises(StorageError):
                resource_catalog.search({"text": "cenário", "path": str(catalog)})
            self.assertEqual(catalog.read_bytes(), before)
        restarted = Storage(self.store.projects_dir)
        with patch.dict("os.environ", {resource_catalog.ENV_PATH: ""}):
            self.assertEqual(assets.list_resource_links(restarted, self.pid), [linked])
            self.assertEqual(assets.list_assets(restarted, self.pid), [asset])
            self.assertFalse(resource_catalog.configured())
            with self.assertRaises(StorageError):
                resource_catalog.search({"text": "cenario"})
            self.assertFalse((self.folder / "qa.json").exists())
            self.assertEqual(planning.get_modules(restarted, self.pid)[0]["tasks"][0]["status"], "pendente")
            restarted.archive_project(self.pid)
            with self.assertRaises(StorageError):
                assets.unlink_resource(restarted, self.pid, linked["id"], {"confirm": True})
            restarted.reopen_project(self.pid)
            with self.assertRaises(StorageError):
                assets.unlink_resource(restarted, self.pid, asset["id"], {"confirm": True})
            self.assertTrue(assets.unlink_resource(restarted, self.pid, linked["id"], {"confirm": True})["removed"])
            self.assertEqual(assets.list_resource_links(restarted, self.pid), [])

if __name__=="__main__": unittest.main()
