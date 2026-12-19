"""Inventory and dry-run profile contract against disposable descriptors."""
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia import editor_runs, engine_process, unreal_adapter, unreal_plugins
from app.lia.storage import Storage, StorageError


class UnrealPluginsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.engine = self.root / "UE"
        for relative in (unreal_adapter.EDITOR_REL, unreal_adapter.UBT_REL, unreal_adapter.CMD_REL):
            exe = self.engine / relative
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.touch()
        version = self.engine / unreal_adapter.VERSION_REL
        version.parent.mkdir(parents=True)
        version.write_text('{"MajorVersion":5,"MinorVersion":9,"PatchVersion":0,"Changelist":123}', encoding="utf-8")
        self.game = self.root / "game"
        self.game.mkdir()
        self.project = self.game / "Sample.uproject"
        self.save_project()
        self.store = Storage(self.root / "studio")
        self.pid = self.store.create_project("Sample")["id"]
        editor_runs.save_config(self.store, self.pid, "unreal", {
            "executable": str(self.engine / unreal_adapter.EDITOR_REL), "project_path": str(self.project), "confirm": True,
        })

    def save_project(self, **data):
        self.project.write_text(json.dumps({"FileVersion": 3, **data}), encoding="utf-8")

    def plugin(self, location, name, **data):
        path = location / name / (name + ".uplugin")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"FileVersion": 3, **data}), encoding="utf-8")
        return path

    def indexed(self):
        return {item["id"]: item for item in unreal_plugins.inventory(self.store, self.pid)["plugins"]}

    def revisions(self):
        snapshot = unreal_plugins.inventory(self.store, self.pid)
        return {key: snapshot[key] for key in ("binding_revision", "inventory_revision")}

    def test_discovers_sources_project_references_defaults_and_targets(self):
        engine = self.engine / "Engine" / "Plugins"
        self.plugin(engine / "Marketplace", "Purchased", VersionName="2.1", Installed=True, MarketplaceURL="example")
        self.plugin(engine / "Runtime", "Native", EnabledByDefault=True)
        self.plugin(engine, "RuntimeShared", SupportedTargetPlatforms=["Win64"], EnabledByDefault=True)
        self.plugin(engine, "OptionalEditor", EnabledByDefault=True, Plugins=[
            {"Name": "RuntimeShared", "Enabled": True}, {"Name": "NotInstalled", "Enabled": True, "Optional": True},
        ])
        self.plugin(engine, "Blocked", EnabledByDefault=True, Plugins=[{"Name": "Absent", "Enabled": True}])
        self.plugin(engine, "LinuxOnly", SupportedTargetPlatforms=["Linux"], EnabledByDefault=True)
        self.plugin(self.game / "Plugins", "OurPlugin")
        self.plugin(self.game / "Mods", "OurMod")
        self.plugin(self.game / "Extra", "ExtraPlugin")
        outside = self.plugin(self.root / "OtherProject", "Outside")
        self.save_project(AdditionalPluginDirectories=["Extra", "../OtherProject", str(outside.parent.parent)],
                          Plugins=[{"Name": "native", "Enabled": False},
                                   {"Name": "OptionalEditor", "Enabled": True, "WhitelistTargets": ["Editor"]}])
        snapshot = unreal_plugins.inventory(self.store, self.pid)
        catalog = {item["id"]: item for item in snapshot["plugins"]}
        self.assertEqual(snapshot["project"]["mode"], "r0")
        self.assertEqual(snapshot["installation"]["version"], "5.9.0")
        self.assertEqual(catalog["Purchased"]["source"], "marketplace")
        self.assertEqual(catalog["Purchased"]["version"], "2.1")
        self.assertEqual(catalog["OurPlugin"]["source"], "project")
        self.assertEqual(catalog["OurPlugin"]["editor"]["state"], "enabled")
        self.assertEqual(catalog["OurMod"]["source"], "project")
        self.assertEqual(catalog["ExtraPlugin"]["source"], "additional")
        self.assertNotIn("Outside", catalog)
        self.assertNotIn(str(outside), json.dumps(snapshot))
        self.assertEqual({issue["code"] for issue in snapshot["issues"]}, {"additional_uninspected"})
        self.assertEqual(catalog["Native"]["editor"]["state"], "disabled")
        self.assertEqual(catalog["OptionalEditor"]["editor"]["state"], "enabled")
        self.assertEqual(catalog["OptionalEditor"]["shipping"]["state"], "excluded")
        self.assertEqual(catalog["Blocked"]["editor"]["state"], "blocked")
        self.assertEqual(catalog["Absent"]["source"], "missing")
        self.assertEqual(catalog["LinuxOnly"]["editor"]["state"], "excluded")

    def test_version_duplicates_and_unreal_trailing_commas(self):
        plugins = self.engine / "Engine" / "Plugins"
        compat = self.plugin(plugins, "Trailing")
        compat.write_text('{"FileVersion":3,"FriendlyName":"Name, }",'
                          '"EnabledByDefault":true,"Modules":[{"Type":"Editor",},],}', encoding="utf-8")
        self.plugin(plugins, "Conflict")
        self.plugin(self.game / "Plugins", "conflict")
        self.plugin(plugins, "WithPin", Version=20)
        self.save_project(Plugins=[{"Name": "WithPin", "Enabled": True, "Version": 19}])
        catalog = self.indexed()
        self.assertEqual(catalog["Trailing"]["name"], "Name, }")
        self.assertEqual(catalog["Trailing"]["module_types"], ["Editor"])
        self.assertEqual(catalog["Conflict"]["editor"]["state"], "ambiguous")
        self.assertEqual(catalog["WithPin"]["editor"]["state"], "blocked")
        preview = unreal_plugins.plan(self.store, self.pid, {**self.revisions(), "plugin_ids": ["Conflict", "WithPin"]})
        self.assertEqual(preview["status"], "blocked")
        self.assertEqual({item["id"] for item in preview["blockers"]}, {"Conflict", "WithPin"})

    def test_profile_distinguishes_new_activation_from_existing_and_required_plugins(self):
        plugins = self.engine / "Engine" / "Plugins"
        for plugin in unreal_plugins.PROFILE["plugins"]:
            self.plugin(plugins, plugin, Plugins=[{"Name": "Common", "Enabled": True}] if plugin == "AllToolsets" else [])
        self.plugin(plugins, "Common")
        self.plugin(plugins, "Already", EnabledByDefault=True)
        self.save_project(Plugins=[{"Name": "PythonScriptPlugin", "Enabled": True, "TargetAllowList": ["Editor"]}])
        installed_before = self.project.read_bytes()
        request = {**self.revisions(), "profile": "unreal-ai-editor"}
        preview = unreal_plugins.plan(self.store, self.pid, request)
        self.assertEqual(preview["status"], "ready")
        self.assertEqual({item["id"] for item in preview["changes"]}, {"ModelContextProtocol", "AllToolsets", "ToolsetRegistry"})
        self.assertTrue(all(item["target_allow_list"] == ["Editor"] for item in preview["changes"]))
        self.assertEqual(preview["dependencies"], [{"id": "Common", "state": "enabled", "optional": False}])
        self.assertTrue(preview["restart_required"])
        self.assertEqual(preview["affected_files"], [self.project.name])
        self.assertEqual(self.project.read_bytes(), installed_before)
        self.assertEqual(preview, unreal_plugins.plan(self.store, self.pid, request))
        unchanged = unreal_plugins.plan(self.store, self.pid, {**self.revisions(), "plugin_ids": ["Already"]})
        self.assertEqual(unchanged["status"], "no_changes")
        self.assertFalse(unchanged["restart_required"])
        self.plugin(plugins, "Common", Version=2)
        with self.assertRaisesRegex(StorageError, "inventário ou vínculo mudou"):
            unreal_plugins.plan(self.store, self.pid, request)
        with self.assertRaisesRegex(StorageError, "identificadores de plugins distintos"):
            unreal_plugins.plan(self.store, self.pid, {**self.revisions(), "plugin_ids": ["Common", "common"]})

    def test_editor_profile_preserves_existing_shipping_dependencies(self):
        plugins = self.engine / "Engine" / "Plugins"
        self.plugin(plugins, "ModelContextProtocol", EnabledByDefault=True)
        for plugin in ("AllToolsets", "ToolsetRegistry", "PythonScriptPlugin"):
            self.plugin(plugins, plugin)
        self.plugin(plugins, "GameplayRuntime", EnabledByDefault=True,
                    Plugins=[{"Name": "ModelContextProtocol", "Enabled": True}])
        preview = unreal_plugins.plan(self.store, self.pid, {**self.revisions(), "profile": "unreal-ai-editor"})
        self.assertEqual(preview["status"], "ready")
        self.assertEqual(preview["blockers"], [])
        self.assertEqual(preview["existing_shipping"], ["ModelContextProtocol"])
        self.assertNotIn("ModelContextProtocol", {item["id"] for item in preview["changes"]})

    def test_dependency_required_status_and_revision_are_independent_of_selection_order(self):
        plugins = self.engine / "Engine" / "Plugins"
        self.plugin(plugins, "A", Plugins=[{"Name": "Shared", "Enabled": True, "Optional": True}])
        self.plugin(plugins, "B", Plugins=[{"Name": "Shared", "Enabled": True}])
        self.plugin(plugins, "Shared", Plugins=[{"Name": "Leaf", "Enabled": True}])
        self.plugin(plugins, "Leaf")
        request = self.revisions()
        optional = unreal_plugins.plan(self.store, self.pid, {**request, "plugin_ids": ["A"]})
        self.assertTrue(all(item["optional"] for item in optional["dependencies"]))
        preview = unreal_plugins.plan(self.store, self.pid, {**request, "plugin_ids": ["A", "B"]})
        self.assertEqual(preview, unreal_plugins.plan(self.store, self.pid, {**request, "plugin_ids": ["B", "A"]}))
        self.assertEqual([item["id"] for item in preview["dependencies"]], ["Leaf", "Shared"])
        self.assertTrue(all(not item["optional"] for item in preview["dependencies"]))

    def test_incomplete_inventory_blocks_plan(self):
        self.plugin(self.engine / "Engine" / "Plugins", "Large", FriendlyName="Engine plugin")
        with patch.object(unreal_plugins, "MAX_SCAN_BYTES", 1):
            snapshot = unreal_plugins.inventory(self.store, self.pid)
            self.assertEqual({item["code"] for item in snapshot["issues"]}, {"scan_limit"})
            plan = unreal_plugins.plan(self.store, self.pid, {
                "binding_revision": snapshot["binding_revision"], "inventory_revision": snapshot["inventory_revision"],
                "plugin_ids": ["Large"],
            })
        self.assertEqual(plan["status"], "blocked")
        self.assertTrue(any(item["id"] == "inventário" for item in plan["blockers"]))

    def test_editor_comparison_separates_differences_from_uncertain_estimates(self):
        snapshot = {"plugins": [{"id": name, "editor": {"state": state}} for name, state in (
            ("Match", "enabled"), ("AbsentInEditor", "enabled"), ("ObservedDisabled", "disabled"), ("Unknown", "ambiguous"),
        )]}
        self.assertEqual(unreal_plugins.compare_editor(snapshot, ["match", "ObservedDisabled", "Outside", "Unknown"]), {
            "observed_only": ["ObservedDisabled"], "estimated_only": ["AbsentInEditor"], "indeterminate": ["Outside", "Unknown"],
        })

    @unittest.skipUnless(os.name == "nt", "escrita supervisionada Windows")
    def test_applies_confirmed_editor_profile_and_preserves_existing_fields(self):
        base = self.engine / "Engine" / "Plugins"
        for name in unreal_plugins.PROFILE["plugins"]:
            self.plugin(base, name)
        self.plugin(self.game / "Plugins", "Existing")
        self.save_project(Description="É uma fixture", Plugins=[
            {"Name": "Existing", "Enabled": True, "Custom": {"key": "valor"}},
            {"Name": "pythonScriptPlugin", "Enabled": False, "PlatformAllowList": ["Win64"]},
        ])
        request = {**self.revisions(), "profile": unreal_plugins.PROFILE["id"]}
        preview = unreal_plugins.plan(self.store, self.pid, request)
        self.assertFalse(preview["can_apply"])
        with self.assertRaisesRegex(StorageError, "R0"):
            unreal_plugins.apply_plan(self.store, self.pid, {**request, "plan_revision": preview["plan_revision"], "confirm": True})
        (self.game / ".lia-disposable").touch()
        preview = unreal_plugins.plan(self.store, self.pid, request)
        original = self.project.read_bytes()
        payload = {**request, "plan_revision": preview["plan_revision"], "confirm": True}
        with self.assertRaisesRegex(StorageError, "prévia mudou"):
            unreal_plugins.apply_plan(self.store, self.pid, {**payload, "plan_revision": "stale"})
        with patch.object(editor_runs, "has_active", return_value=True):
            with self.assertRaisesRegex(StorageError, "operações Unreal"):
                unreal_plugins.apply_plan(self.store, self.pid, payload)
        self.assertEqual(self.project.read_bytes(), original)
        local = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 0)),
                                client_address=("127.0.0.1", 4321))
        restored = Storage(self.store.projects_dir)
        with patch.object(server, "storage", restored):
            result = server.api_projects(local, self.pid, ["unreal", "plugins", "apply"], "POST", payload, {})
        self.assertEqual(result["status"], "applied")
        backup = restored.project_path(self.pid) / result["backup"]
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(result["before_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(result["after_sha256"], hashlib.sha256(self.project.read_bytes()).hexdigest())
        descriptor = json.loads(self.project.read_bytes())
        self.assertEqual(descriptor["Description"], "É uma fixture")
        refs = {item["Name"]: item for item in descriptor["Plugins"]}
        self.assertEqual(refs["Existing"]["Custom"], {"key": "valor"})
        self.assertEqual(refs["PythonScriptPlugin"]["PlatformAllowList"], ["Win64"])
        for name in unreal_plugins.PROFILE["plugins"]:
            self.assertTrue(refs[name]["Enabled"])
            self.assertEqual(refs[name]["TargetAllowList"], ["Editor"])
        self.assertEqual(unreal_plugins.plan(restored, self.pid, {**self.revisions(), "profile": request["profile"]})["status"], "no_changes")
        with self.assertRaisesRegex(StorageError, "inventário ou vínculo mudou"):
            unreal_plugins.apply_plan(restored, self.pid, payload)
        self.assertEqual(backup.read_bytes(), original)

    @unittest.skipUnless(os.name == "nt", "escrita supervisionada Windows")
    def test_fails_without_losing_backup_and_rejects_descriptor_changed_while_staging(self):
        self.plugin(self.engine / "Engine" / "Plugins", "Extra")
        (self.game / ".lia-disposable").touch()
        original = self.project.read_bytes()
        request = {**self.revisions(), "plugin_ids": ["Extra"]}
        plan = unreal_plugins.plan(self.store, self.pid, request)
        payload = {**request, "plan_revision": plan["plan_revision"], "confirm": True}
        with patch.object(unreal_plugins.os, "replace", side_effect=PermissionError):
            with self.assertRaisesRegex(StorageError, "não foi possível gravar"):
                unreal_plugins.apply_plan(self.store, self.pid, payload)
        self.assertEqual(self.project.read_bytes(), original)
        self.assertEqual(list(self.game.glob(".lia-plugins-*.tmp")), [])
        backup, = list((self.store.project_path(self.pid) / "qa").glob("*.uproject.bak"))
        self.assertEqual(backup.read_bytes(), original)
        original_backup = unreal_plugins._write_backup

        def external_edit(path, content):
            original_backup(path, content)
            self.save_project(EditedOutsideStudio=True)

        with patch.object(unreal_plugins, "_write_backup", side_effect=external_edit):
            with self.assertRaisesRegex(StorageError, "mudou antes da gravação"):
                unreal_plugins.apply_plan(self.store, self.pid, payload)
        self.assertTrue(json.loads(self.project.read_bytes())["EditedOutsideStudio"])
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(list(self.game.glob(".lia-plugins-*.tmp")), [])

    def test_windows_local_routes_and_unlinked_inventory(self):
        unlinked = self.store.create_project("Unlinked")["id"]
        local = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 0)),
                                client_address=("127.0.0.1", 4321), path="/api/engines/unreal/installs",
                                command="GET", _body={})
        remote = SimpleNamespace(**{**vars(local), "client_address": ("192.0.2.1", 4321)})
        with (patch.object(server, "storage", self.store),
              patch.object(unreal_adapter, "discover_installs", return_value=[{"root": "fake"}]) as discover):
            self.assertEqual(server.Handler._dispatch_api(remote)[1], 403)
            discover.assert_not_called()
            self.assertEqual(server.Handler._dispatch_api(local), ({"installs": [{"root": "fake"}]}, 200))
            self.assertEqual(server.api_projects(remote, self.pid, ["unreal", "plugins"], "GET", {}, {})[1], 403)
            self.assertEqual(server.api_projects(remote, self.pid, ["unreal", "plugins", "plan"], "POST", {}, {})[1], 403)
            self.assertEqual(server.api_projects(remote, self.pid, ["unreal", "plugins", "apply"], "POST", {}, {})[1], 403)
            self.assertEqual(server.api_projects(local, unlinked, ["unreal", "plugins"], "GET", {}, {})["status"], "unlinked")
            with self.assertRaises(StorageError):
                server.api_projects(local, self.pid, ["unreal", "plugins", "apply"], "POST", {}, {})


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_PLUGIN_ROOT"),
                     "UBT real opt-in via LIA_TEST_UNREAL_PLUGIN_ROOT")
class UnrealPluginTargetsTest(unittest.TestCase):
    def test_editor_profile_changes_targets_resolved_by_ubt(self):
        from test_unreal_package import GAME_TARGET
        from test_unreal_pie import PROJECT, create_fixture

        base = Path(os.environ["LIA_TEST_UNREAL_PLUGIN_ROOT"])
        engine = unreal_adapter.read_install(base)
        self.assertTrue(engine["verified"] and engine["version"].startswith("5.9."), engine)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-plugin-ubt-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
        project = create_fixture(root / "game", "5.9")
        (project.parent / "Source" / f"{PROJECT}.Target.cs").write_text(GAME_TARGET, encoding="utf-8")
        descriptor = json.loads(project.read_bytes())
        descriptor["DisableEnginePluginsByDefault"] = True
        project.write_text(json.dumps(descriptor), encoding="utf-8")
        store = Storage(root / "studio")
        pid = store.create_project("Verificação dos alvos do perfil IA")["id"]
        binding = editor_runs.save_config(store, pid, "unreal", {"executable": str(base / unreal_adapter.EDITOR_REL),
                                                                  "project_path": str(project), "confirm": True})
        snapshot = unreal_plugins.inventory(store, pid)
        request = {"binding_revision": binding["revision"], "inventory_revision": snapshot["inventory_revision"],
                   "profile": unreal_plugins.PROFILE["id"]}
        plan = unreal_plugins.plan(store, pid, request)
        self.assertTrue(plan["can_apply"], plan)
        self.assertEqual(len(plan["changes"]), 4)
        applied = unreal_plugins.apply_plan(store, pid, {**request, "plan_revision": plan["plan_revision"], "confirm": True})
        print(f"Perfil IA aplicado; SHA-256 do .uproject {applied['after_sha256']}", flush=True)
        selected = {"ModelContextProtocol", "ToolsetRegistry", "PythonScriptPlugin", "PluginToolset"}
        cases = ((PROJECT + "Editor", "Development", selected), (PROJECT, "Shipping", set()))
        (root / "targets").mkdir()
        for target, config, expected in cases:
            export = root / "targets" / (config + ".target.json")
            argv = [str(base / unreal_adapter.UBT_REL), "-Mode=JsonExport", target, "Win64", config,
                    f"-Project={project}", f"-OutputFile={export}", f"-Log={root / ('ubt-' + config + '.log')}", "-NoHotReloadFromIDE"]
            process = engine_process.start(argv, project.parent, engine_process.minimal_env())
            deadline = time.monotonic() + 90
            try:
                while process.is_running() and time.monotonic() < deadline:
                    time.sleep(.25)
                if process.is_running():
                    process.cancel()
                result = process.wait()
            finally:
                if process.is_running():
                    process.cancel()
                    process.wait()
            self.assertEqual(result["exit_code"], 0, (result["stdout"] + result["stderr"])[-4000:])
            raw = export.read_bytes()
            target_data = json.loads(raw)
            self.assertEqual((target_data["Name"], target_data["Platform"], target_data["Configuration"]),
                             (target, "Win64", config))
            modules = set(target_data["Modules"])
            self.assertIn(PROJECT, modules)
            self.assertEqual(modules & selected, expected)
            print(f"UBT JsonExport {config}: {len(modules)} módulos, alvos de IA {sorted(modules & selected)}, "
                  f"SHA-256 {hashlib.sha256(raw).hexdigest()}", flush=True)


if __name__ == "__main__":
    unittest.main()
