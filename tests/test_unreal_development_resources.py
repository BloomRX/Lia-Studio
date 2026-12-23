"""Read-only inventory against synthetic installs and an opt-in native metadata check."""
from contextlib import closing
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia import assets, editor_runs, headless, project_source, resource_catalog, unreal_adapter, unreal_development_resources as resources
from app.lia.engine_inspection import MAX_DESCRIPTOR_BYTES
from app.lia.storage import Storage, StorageError


class UnrealDevelopmentResourcesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.engine = self.root / "engine"
        for executable in (unreal_adapter.EDITOR_REL, unreal_adapter.UBT_REL, unreal_adapter.CMD_REL):
            self.write(executable, b"")
        self.write(unreal_adapter.VERSION_REL,
                   b'{"MajorVersion":5,"MinorVersion":9,"PatchVersion":1,"Changelist":33}')
        self.store = Storage(self.root / "studio")
        self.pid = self.store.create_project("fixture")["id"]
        self.descriptor = self.root / "project" / "Fixture.uproject"
        self.descriptor.parent.mkdir()
        self.descriptor.write_text('{"FileVersion":3}', encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {resource_catalog.ENV_PATH: ""}))

    def write(self, relative, data=b"fixture"):
        path = self.engine / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def bind(self):
        return editor_runs.save_config(self.store, self.pid, "unreal", {
            "executable": str(self.engine / unreal_adapter.EDITOR_REL),
            "project_path": str(self.descriptor), "confirm": True,
        })

    def template(self, name="FixtureTemplate", *, cpp=False, properties=""):
        project = {"FileVersion": 3, "Modules": [{"Name": "Fixture", "Type": "Runtime"}] if cpp else []}
        folder = Path("Templates") / name
        self.write(folder / (name + ".uproject"), json.dumps(project).encode("utf-8"))
        return self.write(folder / "Config/TemplateDefs.ini", f"""
[/Script/GameProjectGeneration.TemplateProjectDefs]
+Categories=Games
+Categories=RemoveMe
-Categories=RemoveMe
LocalizedDisplayNames=(Language="en",Text="A fixture template")
LocalizedDisplayNames=(Language="pt",Text="Nome em português")
LocalizedDescriptions=(Language="en",Text="A fixture saying \\"hello\\".")
AssetTypes=Animation Sequence, Control Rig
Variants=(Name="Traversal",LocalizedDisplayNames=((Language="en",Text="Traversal")),SharedContentPacks=((MountName="VariantPack",DetailLevels=(Standard))))
SharedContentPacks=(MountName="Characters",DetailLevels=(High))
bAllowProjectCreation=false
{properties}
[UnrelatedSection]
Categories=Ignored
""".encode("utf-8-sig"))

    def http(self):
        self.enterContext(patch.object(server, "storage", self.store))
        service = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        service.coordinator_mutation = threading.Lock()
        service.coordinator_stopping = False
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(service.shutdown)
        return service

    def request(self, service, method, *, suffix="", data=None, route="unreal/development-resources", pid=None):
        url = f"/api/projects/{pid or self.pid}/{route}" + suffix
        with closing(http.client.HTTPConnection(*service.server_address, timeout=10)) as client:
            client.request(method, url, body=json.dumps(data) if data is not None else None,
                           headers={"Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())

    def test_delegation_uses_selective_resources_without_an_editor_binding(self):
        self.descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9","Plugins":[{"Name":"EnhancedInput","Enabled":false}]}',
                                   encoding="utf-8")
        self.store.bind_project_source(self.pid, {"engine": "unreal", "descriptor": str(self.descriptor)})
        for name in ("ThirdPerson", "Flying", "Puzzle", "Vehicle", "FirstPerson"):
            self.template(name)
        self.write("Engine/Plugins/EnhancedInput/EnhancedInput.uplugin", b'{"FileVersion":3,"EnabledByDefault":true}')
        asset = self.store.project_path(self.pid) / "MannequinIdle.fbx"
        asset.write_bytes(b"fixture")
        record = assets.register(self.store, self.pid, {"path": asset.name, "category": "model_3d", "source_kind": "own",
            "source_ref": "", "license_note": "", "target_ref": "", "note": "metadata must not reach the prompt"})
        with (patch.object(unreal_adapter, "discover_installs", return_value=[unreal_adapter.read_install(self.engine)]),
              patch.object(headless.runtime, "task_of", return_value={"name": "Third Person template", "verify": "asset Mannequin Idle"}),
              patch.object(headless.runtime, "run", return_value={"id": "fixture"}) as run):
            task_query = "Third Person template, asset Mannequin Idle e plugin Enhanced Input"
            headless._start(self.store, self.pid, {"revision": "revision"}, self.descriptor.parent, "codex", "read_only",
                            "module", "task", task_query, {})
            references = project_source.resources_for_task(self.store, self.pid, task_query, local_preview=True)
            worker_refs = project_source.resources_for_task(self.store, self.pid, task_query)
            service = self.http()
            service.coordinator_only = True
            code, preview = self.request(service, "GET", suffix="?query=" + quote(task_query))
        self.assertEqual(code, 200, preview)
        self.assertEqual(preview, {"references": references, "context_authority": "reference"})
        self.assertEqual(len(references), 4)
        self.assertTrue(any("template instalado ThirdPerson" in item for item in references))
        self.assertTrue(any(f"asset registrado no projeto {record['id']}" in item for item in references))
        self.assertTrue(any("EnhancedInput (desabilitado no descritor do Editor)" in item for item in references))
        prompt = run.call_args.args[2]["prompt"]
        self.assertNotIn(record["id"], prompt)
        self.assertNotIn(record["sha256"][:12], prompt)
        self.assertTrue(any("template instalado ThirdPerson" in item for item in worker_refs))
        for item in worker_refs:
            self.assertIn(item, prompt)
        self.assertNotIn(str(self.engine), prompt)
        self.assertNotIn("metadata must not reach", prompt)
        self.assertNotIn("A fixture saying", prompt)

    def test_unrelated_query_does_not_scan_installations(self):
        with patch.object(unreal_adapter, "discover_installs", side_effect=AssertionError("must not scan")):
            self.assertEqual(project_source.resources_for_task(self.store, self.pid, "Revisar checkpoints Git"), [])

    def test_catalog_candidates_stay_in_local_preview_for_three_engines(self):
        db_path = self.root / "catalog.sqlite"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript("""
                PRAGMA user_version=3;
                CREATE TABLE resources(id TEXT PRIMARY KEY, name TEXT, kind TEXT, category TEXT,
                    compatibility TEXT, availability TEXT, acquisition TEXT, license TEXT,
                    rights_class TEXT, active INTEGER, path TEXT);
                CREATE VIRTUAL TABLE resource_search USING fts5(name, description);
            """)
            entries = [(f"tex:{i}", f"Basalto {i}", 1) for i in range(6)]
            entries += [("metadata-only", "Metal", 1), ("retired", "Basalto antigo", 0)]
            db.executemany("INSERT INTO resources VALUES (?, ?, 'file', 'texture', '', 'in_archive', "
                           "'owner_attested', '', '', ?, 'PRIVATE-PATH')", entries)
            db.execute("INSERT INTO resource_search(rowid,name,description) "
                       "SELECT rowid,name,'Basalto PRIVATE-NOTE' FROM resources")
        original = db_path.read_bytes()
        sources = {"unreal": self.descriptor, "godot": self.root / "gd/project.godot",
                   "unity": self.root / "unity/ProjectSettings/ProjectVersion.txt"}
        query = "Reutilizar a textura Basalto"
        service = self.http()
        service.coordinator_only = True
        with patch.dict(os.environ, {resource_catalog.ENV_PATH: str(db_path)}):
            for engine, descriptor in sources.items():
                with self.subTest(engine=engine):
                    if engine != "unreal":
                        descriptor.parent.mkdir(parents=True)
                        descriptor.write_text("config_version=5" if engine == "godot"
                                              else "m_EditorVersion: 6000.0.1f1")
                    pid = self.store.create_project(engine, source={"engine": engine, "descriptor": str(descriptor)})["id"]
                    with patch.object(unreal_adapter, "discover_installs", side_effect=AssertionError("asset-only task")):
                        code, result = self.request(service, "GET", pid=pid, route="development-resources",
                                                    suffix="?query=" + quote(query))
                    self.assertEqual(code, 200, result)
                    expected = [f"Resource Catalog tex:{i} (confirme compatibilidade, disponibilidade e licença) "
                                f"@{resource_catalog.lookup(f'tex:{i}')['revision'][:12]}" for i in range(4)]
                    self.assertEqual(result, {"references": expected, "context_authority": "reference"})
                    long_query = ("Conferir primeiro os componentes anteriores envolvidos nesta entrega delimitada "
                                  "pelo coordenador. " + query)
                    self.assertEqual(project_source.resources_for_task(self.store, pid, long_query,
                                                                       local_preview=True), expected)
                    with (patch.object(headless.runtime, "task_of", return_value={"name": "Arte", "objective": query}),
                          patch.object(resource_catalog, "_connection", side_effect=AssertionError("worker catalog")),
                          patch.object(assets, "_load", side_effect=AssertionError("worker assets")),
                          patch.object(headless.runtime, "run", return_value={}) as run):
                        headless._start(self.store, pid, {"revision": "fixture"}, descriptor.parent, "codex",
                                        "read_only", "module", "task", "Pesquisar", {})
                        prompt = run.call_args.args[2]["prompt"]
                        self.assertNotIn("tex:", prompt)
                        self.assertNotIn("Resource Catalog", prompt)
                        self.assertNotIn("PRIVATE-", prompt)
                        chain_step = headless.runtime.compose_prompt(self.store, pid, "module", "task",
                                                                    "Pesquisar", handoff="passo anterior da fixture")
                        self.assertIn("passo anterior da fixture", chain_step)
                        self.assertNotIn("tex:", chain_step)
                        self.assertNotIn("Resource Catalog", chain_step)
                        self.assertNotIn("PRIVATE-", chain_step)
                    with patch.object(resource_catalog, "_connection", side_effect=AssertionError("unrelated task")):
                        self.assertEqual(project_source.resources_for_task(self.store, pid, "Revisar commits Git"), [])
        self.assertEqual(db_path.read_bytes(), original)

    def test_unavailable_catalog_preserves_local_asset_candidate(self):
        self.store.bind_project_source(self.pid, {"engine": "unreal", "descriptor": str(self.descriptor)})
        path = self.store.project_path(self.pid) / "Basalto.png"
        path.write_bytes(b"fixture")
        asset = assets.register(self.store, self.pid, {"path": path.name, "category": "image", "source_kind": "own",
                               "source_ref": "", "license_note": "", "target_ref": "", "note": ""})
        missing = self.root / "missing.sqlite"
        with patch.dict(os.environ, {resource_catalog.ENV_PATH: str(missing)}):
            refs = project_source.resources_for_task(self.store, self.pid, "Reutilizar a textura Basalto",
                                                     local_preview=True)
        self.assertEqual(len(refs), 1)
        self.assertIn(f"asset registrado no projeto {asset['id']}", refs[0])
        self.assertFalse(missing.exists())

    def test_query_route_rejects_mutations_and_invalid_terms(self):
        service = self.http()
        service.coordinator_only = True
        with patch.object(project_source, "resources_for_task", side_effect=AssertionError("unexpected search")):
            for suffix in ("", "?query=", "?query=%20", "?query=a&query=b", "?query=a&path=b", "?query=" + "x"*1201):
                with self.subTest(suffix=suffix[:32]):
                    self.assertEqual(self.request(service, "GET", route="development-resources", suffix=suffix)[0], 400)
            self.assertEqual(self.request(service, "POST", route="development-resources", data={"query": "asset"})[0], 403)

    def test_invalid_association_does_not_block_the_optional_references(self):
        self.descriptor.write_text('{"FileVersion":3,"EngineAssociation":[]}', encoding="utf-8")
        self.store.bind_project_source(self.pid, {"engine": "unreal", "descriptor": str(self.descriptor)})
        with patch.object(unreal_adapter, "discover_installs", side_effect=AssertionError("no association to resolve")):
            self.assertEqual(project_source.resources_for_task(self.store, self.pid, "Third Person template"), [])

    def test_discovers_resources_from_descriptors_and_leaves_engine_unchanged(self):
        self.bind()
        template = self.template(cpp=True)
        native_asset = self.write("Engine/Content/Animation/Compression.uasset")
        example = self.write("Templates/TemplateResources/High/Characters/Content/Mannequin/Anims/Idle.uasset")
        self.write("Templates/TemplateResources/Standard/VariantPack/Content/Animations/Ledge.uasset")
        feature_pack = self.write("FeaturePacks/Fixture.upack", b"something")
        self.write("Engine/Source/Runtime/Core/Core.Build.cs")
        self.write("Engine/Documentation/Source/Shared/Fixture.INT.udn")
        self.write("Engine/Plugins/Animation/FixtureAnimation/FixtureAnimation.uplugin",
                   b'{"FileVersion":3,"FriendlyName":"Fixture animation library",}')
        files = [template, native_asset, example, feature_pack, self.descriptor]
        before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in files]
        with (patch("app.lia.unreal_adapter.subprocess.run", side_effect=AssertionError("must not spawn")),
              patch("app.lia.engine_process.start", side_effect=AssertionError("must not launch engine"))):
            report = resources.inventory(self.store, self.pid)
            self.assertEqual(report, resources.inventory(self.store, self.pid))
        row, = report["templates"]
        self.assertEqual((row["name"], row["kind"], row["categories"]), ("A fixture template", "cpp", ["Games"]))
        self.assertEqual(row["description"], 'A fixture saying "hello".')
        self.assertEqual(row["variants"], ["Traversal"])
        self.assertFalse(row["allows_project_creation"])
        self.assertEqual(row["template_defs_sha256"], hashlib.sha256(before[0][0]).hexdigest())
        self.assertEqual(row["shared_content"], [
            {"mount": "Characters", "paths": ["Templates/TemplateResources/High/Characters"]},
            {"mount": "VariantPack", "paths": ["Templates/TemplateResources/Standard/VariantPack"]},
        ])
        self.assertEqual(report["installation"], {"version": "5.9.1", "changelist": 33})
        self.assertEqual(report["binding_revision"], editor_runs.get_config(self.store, self.pid)["unreal"]["revision"])
        self.assertEqual(report["feature_packs"], [{"id": "Fixture", "path": "FeaturePacks/Fixture.upack", "bytes": 9}])
        self.assertEqual(report["source"]["directories"], ["Engine/Source/Runtime"])
        self.assertEqual(report["documentation"]["directories"], ["Engine/Documentation/Source"])
        self.assertEqual(report["animation"]["engine_content_paths"], ["Engine/Content/Animation/Compression.uasset"])
        self.assertEqual([row["id"] for row in report["animation"]["native_plugins"]], ["FixtureAnimation"])
        libraries = report["animation"]["template_asset_directories"]
        self.assertEqual(len(libraries), 2)
        self.assertEqual(libraries[0]["examples"], [example.relative_to(self.engine).as_posix()])
        self.assertFalse(report["issues"])
        self.assertEqual(before, [(path.read_bytes(), path.stat().st_mtime_ns) for path in files])
        self.assertNotIn(self.root.as_posix(), json.dumps(report))

    def test_optional_components_absent_and_partial_install_recognized(self):
        self.assertEqual(resources.inventory(self.store, self.pid)["status"], "unlinked")
        self.bind()
        report = resources.inventory(self.store, self.pid)
        self.assertEqual(report["templates"], [])
        self.assertEqual(report["feature_packs"], [])
        self.assertEqual(report["source"], {"path": None, "directories": []})
        self.assertEqual(report["catalog_animation"]["status"], "unconfigured")
        self.assertEqual(report["issues"], [])
        (self.engine / unreal_adapter.UBT_REL).unlink()
        with self.assertRaisesRegex(StorageError, "indisponível ou incompleta"):
            resources.inventory(self.store, self.pid)

    def test_invalid_overlarge_and_ambiguous_templates_are_reported(self):
        self.template("Ambiguous")
        self.template("Good")
        self.write("Templates/Ambiguous/More.uproject", b'{"FileVersion":3}')
        self.write("Templates/Large/Config/TemplateDefs.ini", b"x" * (MAX_DESCRIPTOR_BYTES + 1))
        self.write("Templates/Invalid/Config/TemplateDefs.ini", b"[AnotherSection]\nCategories=Games")
        initial = resources.inspect_install(self.engine)
        self.assertEqual([row["id"] for row in initial["templates"]], ["Good"])
        self.assertEqual({row["code"] for row in initial["issues"]}, {"invalid_descriptor", "invalid_template"})
        self.template("Good", cpp=True)
        self.assertNotEqual(resources.inspect_install(self.engine)["inventory_revision"], initial["inventory_revision"])

    def test_redirected_resource_is_not_scanned(self):
        self.template("Local")
        outer = self.root / "outside"
        outer.mkdir()
        (outer / "Outside.uproject").write_text('{"FileVersion":3}', encoding="utf-8")
        redirect = self.engine / "Templates/Redirected"
        try:
            redirect.symlink_to(outer, target_is_directory=True)
        except OSError as exc:
            if os.environ.get("LIA_EXIGE_LINKS") == "1":
                self.fail("Não foi possível criar o link simbólico exigido.")
            if os.name != "nt":
                self.skipTest(f"symlink indisponível na fixture ({exc.errno})")
            powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                                     "New-Item -ItemType Junction -Path $env:LIA_FIXTURE_LINK "
                                     "-Target $env:LIA_FIXTURE_TARGET -ErrorAction Stop | Out-Null"],
                                    env={**os.environ, "LIA_FIXTURE_LINK": str(redirect), "LIA_FIXTURE_TARGET": str(outer)},
                                    timeout=10, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        report = resources.inspect_install(self.engine)
        self.assertEqual([row["id"] for row in report["templates"]], ["Local"])
        self.assertIn({"code": "path_unavailable", "path": "Templates/Redirected"}, report["issues"])
        self.assertNotIn("Outside", json.dumps(report))

    def test_local_catalog_search_preserves_availability_and_rights(self):
        self.bind()
        db_path = self.root / "catalog.sqlite"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript("""
                PRAGMA user_version=3;
                CREATE TABLE resources(id TEXT PRIMARY KEY, name TEXT, kind TEXT, category TEXT,
                    compatibility TEXT, availability TEXT, acquisition TEXT, license TEXT, rights_class TEXT,
                    active INTEGER, path TEXT);
                CREATE VIRTUAL TABLE resource_search USING fts5(text);
                INSERT INTO resources VALUES ('sample','Game Animation Sample','product','animation','UE5',
                    'in_archive','owner_attested','','RESEARCH_ONLY',1,'PRIVATE LOCAL PATH');
                INSERT INTO resource_search(rowid,text) VALUES (1,'Game Animation Sample Unreal');
            """)
        with patch.dict(os.environ, {resource_catalog.ENV_PATH: str(db_path)}):
            found = resources.inventory(self.store, self.pid)["catalog_animation"]
        self.assertEqual(found["status"], "available")
        self.assertEqual([search["text"] for search in found["searches"]], ["Game Animation Sample", "Unreal animation"])
        item, = found["searches"][0]["items"]
        self.assertEqual((item["resource_id"], item["availability"], item["acquisition"], item["license"]),
                         ("sample", "in_archive", "owner_attested", ""))
        self.assertNotIn("PRIVATE LOCAL PATH", json.dumps(found))
        with patch.dict(os.environ, {resource_catalog.ENV_PATH: str(self.root / "missing.sqlite")}):
            self.assertEqual(resources.inventory(self.store, self.pid)["catalog_animation"]["status"], "unavailable")

    def test_route_is_get_only_and_uses_the_confirmed_project_binding(self):
        self.store.bind_project_source(self.pid, {"engine": "unreal", "descriptor": str(self.descriptor)})
        template = self.template()
        service = self.http()
        self.assertEqual(self.request(service, "GET")[1]["status"], "unlinked")
        service.coordinator_only = True
        self.assertEqual(self.request(service, "GET")[1]["blocker"]["code"], "unreal_editor_binding_required")
        self.bind()
        snapshots = [template.read_bytes(), self.descriptor.read_bytes()]
        with patch.object(resources, "inspect_install", wraps=resources.inspect_install) as inspect:
            status, report = self.request(service, "GET")
            inspect.assert_called_once_with(self.engine)
        self.assertEqual(status, 200, report)
        self.assertEqual(report["templates"][0]["id"], "FixtureTemplate")
        with patch.object(resources, "inspect_install", side_effect=AssertionError("must not inspect")):
            external = str(self.root / "other")
            for mutation in ("POST", "PUT", "DELETE"):
                status, denied = self.request(service, mutation, data={"path": external})
                self.assertEqual((status, denied["blocker"]["code"]), (403, "owner_action_required"))
            self.assertEqual(self.request(service, "GET", suffix="?path=" + quote(external))[0], 400)
            self.assertEqual(self.request(service, "GET", suffix="?path=")[0], 400)
            self.assertEqual(self.request(service, "GET", data={"path": external})[0], 400)
            service.coordinator_only = False
            self.assertEqual(self.request(service, "POST", data={"path": external})[0], 405)
            self.assertEqual(self.request(service, "GET", suffix="?path=" + quote(external))[0], 400)
        self.assertEqual(snapshots, [template.read_bytes(), self.descriptor.read_bytes()])

    def test_coordinator_rejects_a_mismatched_or_changed_binding(self):
        self.store.bind_project_source(self.pid, {"engine": "unreal", "descriptor": str(self.descriptor)})
        self.bind()
        service = self.http()
        service.coordinator_only = True
        with patch.object(resources, "inventory", return_value={"binding_revision": "unexpected"}):
            status, blocked = self.request(service, "GET")
            self.assertEqual((status, blocked["blocker"]["code"]), (409, "unreal_editor_binding_changed"))
        other = self.descriptor.with_name("Other.uproject")
        other.write_bytes(self.descriptor.read_bytes())
        editor_runs.save_config(self.store, self.pid, "unreal", {
            "executable": str(self.engine / unreal_adapter.EDITOR_REL), "project_path": str(other), "confirm": True,
        })
        with patch.object(resources, "inspect_install", side_effect=AssertionError("must not inspect")):
            status, blocked = self.request(service, "GET")
            self.assertEqual((status, blocked["blocker"]["code"]), (409, "unreal_editor_binding_required"))

    @unittest.skipUnless(os.environ.get("LIA_TEST_UNREAL_DEVELOPMENT_RESOURCES") == "1", "metadata only opt-in")
    def test_installed_engine_metadata_without_starting_unreal(self):
        installs = [row for row in unreal_adapter.discover_installs()
                    if row["verified"] and row["version"].startswith("5.")]
        self.assertTrue(installs, "nenhuma instalação Unreal 5.x verificada no registro")
        for install in installs:
            with self.subTest(version=install["version"]):
                report = resources.inspect_install(install["root"])
                self.assertEqual(report["installation"]["version"], install["version"])
                self.assertTrue(report["documentation"]["official_references"]["templates"].startswith("https://"))
                if (Path(install["root"]) / "Templates/TP_ThirdPersonBP/Config/TemplateDefs.ini").is_file():
                    example = next(row for row in report["templates"] if row["id"] == "TP_ThirdPersonBP")
                    self.assertTrue(example["name"])
                    self.assertTrue(example["descriptor"].endswith(".uproject"))


if __name__ == "__main__":
    unittest.main()
