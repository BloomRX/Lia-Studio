"""Inventory and dry-run profile contract against disposable descriptors."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia import editor_runs, unreal_adapter, unreal_plugins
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

    def test_needed_editor_override_and_existing_shipping_conflict(self):
        plugins = self.engine / "Engine" / "Plugins"
        self.plugin(plugins, "ModelContextProtocol", EnabledByDefault=True)
        for plugin in ("AllToolsets", "ToolsetRegistry", "PythonScriptPlugin"):
            self.plugin(plugins, plugin)
        self.plugin(plugins, "GameplayRuntime", EnabledByDefault=True,
                    Plugins=[{"Name": "ModelContextProtocol", "Enabled": True}])
        preview = unreal_plugins.plan(self.store, self.pid, {**self.revisions(), "profile": "unreal-ai-editor"})
        self.assertEqual(preview["status"], "blocked")
        self.assertIn("GameplayRuntime", {item["id"] for item in preview["blockers"]})
        self.assertIn("ModelContextProtocol", {item["id"] for item in preview["changes"]})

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
            self.assertEqual(server.api_projects(local, unlinked, ["unreal", "plugins"], "GET", {}, {})["status"], "unlinked")
            with self.assertRaises(StorageError):
                server.api_projects(local, self.pid, ["unreal", "plugins", "apply"], "POST", {}, {})


if __name__ == "__main__":
    unittest.main()
