"""Exercise Studio's reusable Unreal inputs with small disposable file trees."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from threading import Event
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import engine_process, unreal_adapter, unreal_worker_inputs as inputs
from app.lia.storage import StorageError


_SVN_WIN64 = Path("Engine/Binaries/ThirdParty/svn/Win64")


class WorkerInputsTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix="lia-inputs-"))).resolve()
        self.project_dir, engine, self.vs, kits = (home / part for part in ("project", "engine", "vs", "kits"))
        self.project_dir.mkdir()
        msvc = self.vs / "VC/Tools/MSVC" / inputs._MSVC_PACKAGE
        self.source = inputs.WorkerInputs(engine, msvc, kits, "engine-fixture", "5.9.0", 73)
        ue = {
            unreal_adapter.VERSION_REL: json.dumps({"MajorVersion": 5, "MinorVersion": 9,
                                                     "PatchVersion": 0, "Changelist": 73}).encode(),
            unreal_adapter.EDITOR_MODULES_REL: b'{"BuildId":"73","Modules":{"Core":"UnrealEditor-Core.dll"}}',
            unreal_adapter.UBT_REL: b"launcher",
            unreal_adapter.CMD_REL: b"cmd",
            unreal_adapter.EDITOR_REL: b"editor",
            inputs._UBT: b"ubt",
            inputs._DOTNET / "dotnet.exe": b"dotnet",
            inputs._RESOURCE: b"default resource",
            unreal_adapter.EDITOR_REL.parent / "UnrealEditor-Core.dll": b"core",
            Path("Engine/Content/Localization/Engine/Engine.locmeta"): b"localization metadata",
            Path("Engine/Content/Localization/Engine/en/Engine.locres"): b"localized content",
        }
        for relative, content in ue.items():
            self.write(engine / relative, content)
        self.write(engine / _SVN_WIN64 / "svn.exe", b"svn")
        self.write(engine / _SVN_WIN64 / "iconv/utf-8.so", b"iconv")
        self.write(msvc / inputs._MSVC_BIN / "cl.exe", b"compiler")
        self.write(msvc / inputs._MSVC_BIN / "link.exe", b"linker")
        self.write(msvc / "include/header.h", b"header")
        self.write(msvc / "lib/x64/library.lib", b"library")
        self.write(kits / inputs._SDK_BIN / "rc.exe", b"resources")
        self.write(kits / "Include" / inputs._SDK_VERSION / "header.h", b"sdk header")
        self.write(kits / "Lib" / inputs._SDK_VERSION / "um/x64/sdk.lib", b"sdk library")
        self.write(kits / "Lib" / inputs._SDK_VERSION / "ucrt/x64/sdk.lib", b"ucrt library")
        svn_inputs = tuple(path for path in inputs._ENGINE_INPUTS if path == _SVN_WIN64)
        self.enterContext(patch.object(inputs, "_ENGINE_INPUTS", tuple(ue) + svn_inputs))

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def prepare(self):
        return self.source.prepare(self.project_dir, lambda: False)

    def plugin(self, name, *, category="Runtime", **fields):
        relative = Path("Engine/Plugins") / category / name / f"{name}.uplugin"
        self.write(self.source.engine / relative, json.dumps({"FileVersion": 3, **fields}).encode())
        return relative

    def resolve_plugins(self, **fields):
        descriptor = self.project_dir / "Fixture.uproject"
        self.write(descriptor, json.dumps({"FileVersion": 3, **fields}).encode())
        return inputs.resolve_plugins(self.source.engine, inputs.prepared_project(descriptor), lambda: False)

    def module_rules(self, plugin, module, body, *, suffix=".Build.cs"):
        relative = plugin.parent / "Source" / module / (module + suffix)
        source = (f"public class {module} : ModuleRules {{\n"
                  f"public {module}(ReadOnlyTargetRules Target) : base(Target) {{\n{body}\n}}\n}}")
        self.write(self.source.engine / relative, source.encode())
        return relative

    def test_resolves_explicit_and_default_plugins_with_transitive_dependencies(self):
        explicit = {"Name": "Explicit", "Enabled": True}
        middle = {"Name": "Middle", "Enabled": True}
        leaf = {"Name": "Leaf", "Enabled": True}
        chosen = self.plugin("Explicit", Plugins=[middle])
        dependency = self.plugin("Middle", Plugins=[leaf])
        nested = self.plugin("Leaf", Plugins=[explicit, {"Name": "Absent", "Enabled": False}])
        default = self.plugin("Default", EnabledByDefault=True)
        self.plugin("OptOut", EnabledByDefault=True)
        self.plugin("Unselected", EnabledByDefault=False)
        project_references = [explicit, {"Name": "optout", "Enabled": False}]

        selected = self.resolve_plugins(Plugins=project_references)
        self.assertEqual(set(selected), {chosen, dependency, nested, default})
        self.assertEqual(set(self.resolve_plugins(DisableEnginePluginsByDefault=True, Plugins=project_references)),
                         {chosen, dependency, nested})

    def test_rejects_missing_and_marketplace_plugins_in_the_closure(self):
        marketplace = self.plugin("StorePlugin", category="Marketplace", EnabledByDefault=True)
        self.assertNotIn(marketplace, self.resolve_plugins())
        for name, message in (("Missing", "Missing não encontrado"), ("StorePlugin", "Marketplace StorePlugin")):
            with self.subTest(name=name):
                reference = {"Name": name, "Enabled": True}
                with self.assertRaisesRegex(StorageError, message):
                    self.resolve_plugins(Plugins=[reference])
                self.plugin("Dependent", Plugins=[reference])
                with self.assertRaisesRegex(StorageError, message):
                    self.resolve_plugins(Plugins=[{"Name": "Dependent", "Enabled": True}])

    def test_snapshot_includes_steam_shared_build_rules_with_eos_shared(self):
        steam = self.plugin("SteamShared", category="Runtime/Steam", EnabledByDefault=False)
        sibling = self.plugin("OtherSteam", category="Runtime/Steam")
        eos = self.plugin("EOSShared", category="Online",
                          Modules=[{"Name": "EOSShared", "Type": "Runtime"}],
                          Plugins=[{"Name": "SteamShared", "Enabled": False, "Optional": True}])
        rules = self.module_rules(steam, "SteamShared", "")
        self.module_rules(eos, "EOSShared", """
            bool steam = (Target.Platform == UnrealTargetPlatform.Win64 && Target.Architecture != UnrealArch.Arm64)
                || Target.Platform == UnrealTargetPlatform.Mac;
            if (steam)
                PrivateIncludePathModuleNames.Add("SteamShared");
        """)
        self.assertEqual(self.resolve_plugins(), {})

        selected = self.resolve_plugins(DisableEnginePluginsByDefault=True,
                                        Plugins=[{"Name": "EOSShared", "Enabled": True}])
        self.assertEqual(set(selected), {eos, steam})
        root = self.source.prepare(self.project_dir, lambda: False, plugins=selected)
        manifest = json.loads((root / inputs._MANIFEST).read_bytes())
        self.assertEqual(manifest["identity"]["plugins"], {path.as_posix(): digest for path, digest in selected.items()})
        self.assertEqual((root / "ue" / rules).read_bytes(), (self.source.engine / rules).read_bytes())
        self.assertEqual((root / "ue" / eos).read_bytes(), (self.source.engine / eos).read_bytes())
        self.assertFalse((root / "ue" / sibling.parent).exists())

    def test_optional_plugins_need_reachable_module_references_and_keep_their_closure(self):
        def ref(name, enabled=False, optional=True):
            return {"Name": name, "Enabled": enabled, "Optional": optional}

        chosen = self.plugin("Chosen", Modules=[
            {"Name": "Entry", "Type": "Runtime", "LoadingPhase": "None"},
            {"Name": "EarlyReturn", "Type": "Runtime"},
            {"Name": "ProgramEntry", "Type": "Program"},
            {"Name": "LinuxEntry", "Type": "Editor", "PlatformAllowList": ["Linux"]},
            {"Name": "GameEntry", "Type": "Runtime", "TargetAllowList": ["Game"]},
            {"Name": "ShippingEntry", "Type": "Runtime", "TargetConfigurationAllowList": ["Shipping"]},
        ], Plugins=[ref("Provider"), ref("Unused", enabled=True), ref("Inactive"),
                    ref("MissingRules"), ref("SyntaxOnly")])
        provider = self.plugin("Provider", Modules=[{"Name": "OtherEntry", "Type": "Editor"}],
                               Plugins=[ref("Required", True, False), ref("Second"), ref("Inactive")])
        required = self.plugin("Required")
        second = self.plugin("Second", Plugins=[ref("Provider")])
        missing = self.plugin("MissingRules", Modules=[{"Name": "MissingRulesModule", "Type": "Runtime"}])
        visible = self.module_rules(missing, "VisibleModule", "")
        self.write(self.source.engine / visible.parent / "Nested/MissingRulesModule.Build.cs",
                   b"public class MissingRulesModule : ModuleRules {}")
        for plugin in ("Unused", "Inactive", "SyntaxOnly", "Undeclared"):
            self.module_rules(self.plugin(plugin), plugin + "Module", "")
        self.module_rules(chosen, "Entry", """
            PublicDependencyModuleNames.AddRange(new string[] { "Internal", "MissingRulesModule",
                "UndeclaredModule", });
            PrivateDependencyModuleNames.AddRange(["Internal"]);
            // PublicDependencyModuleNames.Add("SyntaxOnlyModule");
            /* PublicDependencyModuleNames.Add("SyntaxOnlyModule"); */
            PublicDefinitions.Add("SyntaxOnlyModule");
            if (!Target.bBuildEditor) {
                PrivateDependencyModuleNames.Add("UnusedModule");
            } else if (Target.Platform != UnrealTargetPlatform.Win64) {
                PrivateDependencyModuleNames.Add("UnusedModule");
            }
        """, suffix=".build.cs")
        for module in ("ProgramEntry", "LinuxEntry", "GameEntry", "ShippingEntry", "Orphan"):
            self.module_rules(chosen, module, 'PrivateDependencyModuleNames.Add("InactiveModule");')
        self.module_rules(chosen, "EarlyReturn", """
            if (Target.Platform == UnrealTargetPlatform.Win64)
                return;
            PrivateDependencyModuleNames.Add("InactiveModule");
        """)
        self.module_rules(chosen, "Internal", 'DynamicallyLoadedModuleNames.Add("ProviderModule");')
        self.module_rules(provider, "ProviderModule", 'PublicIncludePathModuleNames.Add("SecondModule");')
        self.module_rules(provider, "OtherEntry", 'PublicIncludePathModuleNames.Add("InactiveModule");')
        self.module_rules(second, "SecondModule", 'PublicDependencyModuleNames.Add("ProviderModule");')

        self.assertEqual(set(self.resolve_plugins(Plugins=[ref("Chosen", True, False)])),
                         {chosen, provider, required, second})

    def test_rejects_project_plugin_paths_and_linked_engine_inputs(self):
        for name in ("Plugins", "Mods"):
            with self.subTest(name=name):
                directory = self.project_dir / name
                directory.mkdir()
                with self.assertRaisesRegex(StorageError, name):
                    self.resolve_plugins()
                directory.rmdir()
        for field in ("AdditionalPluginDirectories", "AdditionalRootDirectories"):
            with self.subTest(field=field), self.assertRaisesRegex(StorageError, field):
                self.resolve_plugins(**{field: ["external"]})

        descriptor = self.plugin("Default", EnabledByDefault=True)
        linked = self.source.engine / descriptor
        os.link(linked, linked.with_suffix(".bak"))
        with self.assertRaisesRegex(StorageError, "hardlinks"):
            self.resolve_plugins()

    def test_plugin_set_selects_the_generation_and_plugin_payload_uses_the_cache_checks(self):
        plugin = self.plugin("Default", EnabledByDefault=True)
        payload = plugin.parent / "Binaries/Win64/UnrealEditor-Default.dll"
        self.write(self.source.engine / payload, b"fixture plugin")
        self.plugin("Unused")
        base = self.prepare()
        selected = self.resolve_plugins()
        samples = []
        with_plugins = self.source.prepare(self.project_dir, lambda: False, plugins=selected,
                                           progress=lambda *sample: samples.append(sample))
        self.assertNotEqual(base.name.split("-")[0], with_plugins.name.split("-")[0])
        self.assertFalse((base / "ue/Engine/Plugins").exists())
        self.assertEqual((with_plugins / "ue" / payload).read_bytes(), b"fixture plugin")
        self.assertFalse((with_plugins / "ue/Engine/Plugins/Runtime/Unused").exists())
        expected_bytes = (self.source.engine / plugin).stat().st_size + len(b"fixture plugin")
        base_manifest = json.loads((base / inputs._MANIFEST).read_bytes())["files"]
        self.assertEqual(samples[-1][-1], sum(value[0][3] for value in base_manifest.values()) + expected_bytes)

        rediscovered = self.resolve_plugins(DisableEnginePluginsByDefault=True,
                                          Plugins=[{"Name": "Default", "Enabled": True}])
        self.assertEqual(self.source.prepare(self.project_dir, lambda: False, plugins=rediscovered), with_plugins)
        self.source.verified_existing_installation(self.project_dir, with_plugins, lambda: False, plugins=selected)
        with self.assertRaisesRegex(StorageError, "geração"):
            self.source.verified_existing_installation(self.project_dir, with_plugins, lambda: False)
        (with_plugins / "ue" / payload).write_bytes(b"tampered")
        with self.assertRaisesRegex(StorageError, "indisponível ou mudou"):
            self.source.verified_existing_installation(self.project_dir, with_plugins, lambda: False, plugins=selected)
        repaired = self.source.prepare(self.project_dir, lambda: False, plugins=selected)
        self.assertNotEqual(repaired, with_plugins)
        self.assertEqual((repaired / "ue" / payload).read_bytes(), b"fixture plugin")

    def test_rejects_plugin_descriptor_changed_between_resolution_and_copy(self):
        self.plugin("Default", EnabledByDefault=True)
        selected = self.resolve_plugins()
        self.plugin("Default", EnabledByDefault=False)
        with self.assertRaisesRegex(StorageError, "descritor de plugin Unreal mudou"):
            self.source.prepare(self.project_dir, lambda: False, plugins=selected)
        self.assertEqual(list((self.project_dir / "unreal_worker").glob("*/inputs.json")), [])

    @unittest.skipUnless(os.name == "nt", "descoberta do registro do Windows")
    def test_discovery_uses_supported_installed_versions(self):
        install = unreal_adapter.read_install(self.source.engine, self.source.label)

        def registry_paths(_, value):
            return [self.vs if value == "17.0" else self.source.kits]

        def product_version(path):
            return "10.0.22621" if path.name == "rc.exe" else "14.44.35228"

        with (patch.object(inputs, "_registry_paths", side_effect=registry_paths),
              patch.object(inputs, "_product_version", side_effect=product_version) as version):
            self.assertEqual(inputs.discover(install), self.source)
            self.assertIsNone(inputs.discover({**install, "changelist": 74}))
            version.side_effect = None
            version.return_value = "1.2.3"
            self.assertIsNone(inputs.discover(install))

    def test_publishes_one_independent_tree_and_reuses_with_fresh_discovery(self):
        root = self.prepare()
        expected = self.source.engine / unreal_adapter.CMD_REL
        staged = root / "ue" / unreal_adapter.CMD_REL
        self.assertEqual(staged.read_bytes(), expected.read_bytes())
        self.assertNotEqual(staged.stat().st_ino, expected.stat().st_ino)
        self.assertEqual(staged.stat().st_nlink, 1)
        self.assertTrue((root / "ue/Engine/Content/Localization/Engine/en/Engine.locres").is_file())
        rediscovered = inputs.WorkerInputs(**vars(self.source))
        self.assertEqual(rediscovered.prepare(self.project_dir, lambda: False), root)
        self.assertEqual(rediscovered.installation(root)["label"], "engine-fixture")
        snapshot = root / "work/turn/snapshot"
        project = snapshot / "project"
        project.mkdir(parents=True)
        build = rediscovered.build(root, snapshot, project)
        self.assertEqual(build.scope.project, project)
        self.assertEqual(build.scope.compiler.read_bytes(), b"compiler")
        self.assertEqual(build.scope.resource_compiler.read_bytes(), b"resources")
        with self.assertRaisesRegex(StorageError, "snapshot"):
            rediscovered.build(root, snapshot, self.project_dir)

    def test_replaces_tampered_copy_without_changing_previous_paths(self):
        old = self.prepare()
        stale = old / "ue" / unreal_adapter.CMD_REL
        timestamp = stale.stat()
        stale.write_bytes(b"bad")
        os.utime(stale, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
        new = self.prepare()
        self.assertNotEqual(new, old)
        self.assertEqual(stale.read_bytes(), b"bad")
        self.assertEqual((new / "ue" / unreal_adapter.CMD_REL).read_bytes(), b"cmd")
        self.assertEqual(self.prepare(), new)

    def test_inventories_win64_subversion_runtime_dependencies(self):
        self.write(self.source.engine / _SVN_WIN64.parent / "Mac/svn", b"mac svn")
        root = self.prepare()
        manifest = json.loads((root / inputs._MANIFEST).read_bytes())
        for relative, content in (("svn.exe", b"svn"), ("iconv/utf-8.so", b"iconv")):
            with self.subTest(relative=relative):
                path = Path("ue") / _SVN_WIN64 / relative
                self.assertIn(path.as_posix(), manifest["files"])
                self.assertEqual((root / path).read_bytes(), content)
        self.assertFalse((root / "ue" / _SVN_WIN64.parent / "Mac").exists())

    def test_recipe_v4_snapshot_is_rejected_and_rebuilt_with_recipe_v5(self):
        with patch.object(inputs, "_RECIPE_VERSION", 4):
            old = self.prepare()

        old_manifest = old / inputs._MANIFEST
        self.assertEqual(json.loads(old_manifest.read_bytes())["identity"]["recipe"], 4)
        with self.assertRaisesRegex(StorageError, "geração"):
            self.source.verified_existing_installation(self.project_dir, old, lambda: False)

        new = self.prepare()
        self.assertNotEqual(old.name.split("-")[0], new.name.split("-")[0])
        self.assertEqual(json.loads((new / inputs._MANIFEST).read_bytes())["identity"]["recipe"], 5)
        self.assertEqual(json.loads(old_manifest.read_bytes())["identity"]["recipe"], 4)
        self.assertEqual(self.prepare(), new)

    def test_recipe_copies_and_identifies_only_the_embedded_python_runtime(self):
        plugin = self.plugin("PythonScriptPlugin", EnabledByDefault=True)
        selected = self.resolve_plugins()
        source = self.source.engine / inputs._PYTHON_WIN64
        expected = (*inputs._PYTHON_CORE, "DLLs/_socket.pyd", "Lib/unittest/__init__.py")
        excluded = ("python.exe", "Tools/script.py", "DLLs/_testcapi.pyd", "Lib/site-packages/dependency.py",
                    "Lib/__pycache__/cache.pyc", "Lib/test/test_fixture.py")
        for name in (*expected, *excluded):
            self.write(source / name, name.encode())
        self.assertIn(plugin, selected)
        root = self.source.prepare(self.project_dir, lambda: False, plugins=selected)
        manifest = json.loads((root / inputs._MANIFEST).read_bytes())
        self.assertEqual(manifest["identity"]["python_runtime"], {
            (inputs._PYTHON_WIN64 / name).as_posix(): hashlib.sha256(name.encode()).hexdigest()
            for name in expected
        })
        staged = root / "ue" / inputs._PYTHON_WIN64
        self.assertTrue(all((staged / name).read_bytes() == name.encode() for name in expected))
        self.assertTrue(all(not (staged / name).exists() for name in excluded))
        self.assertFalse((self.prepare() / "ue" / inputs._PYTHON_WIN64).exists())
        self.write(source / "python311.dll", b"new runtime")
        with self.assertRaisesRegex(StorageError, "geração"):
            self.source.verified_existing_installation(self.project_dir, root, lambda: False, plugins=selected)

    def test_retained_build_verifies_only_its_original_generation(self):
        root = self.prepare()
        ready = self.source.verified_existing_installation(self.project_dir, root, lambda: False)
        self.assertEqual(Path(ready["root"]), root / "ue")
        with self.assertRaises(StorageError):
            self.source.verified_existing_installation(self.project_dir, root, lambda: True)
        for state in ("active", "quarantined", "unverified"):
            with self.subTest(state=state), patch.object(unreal_adapter, "_prepared_operation_state", return_value=state):
                with self.assertRaisesRegex(StorageError, state):
                    self.source.verified_existing_installation(self.project_dir, root, lambda: False)
        (root / "ue" / unreal_adapter.CMD_REL).write_bytes(b"modified")
        other = self.prepare()
        self.assertNotEqual(other, root)
        before = set(root.parent.iterdir())
        with self.assertRaisesRegex(StorageError, "cópia"):
            self.source.verified_existing_installation(self.project_dir, root, lambda: False)
        self.assertEqual(set(root.parent.iterdir()), before)

    def test_ordinary_installed_update_invalidates_reusable_copy(self):
        old = self.prepare()
        source = self.source.msvc / "include/header.h"
        source.write_bytes(b"new header")
        new = self.prepare()
        header = Path("sdk") / inputs._MSVC_DEST / "include/header.h"
        self.assertNotEqual(new, old)
        self.assertEqual((old / header).read_bytes(), b"header")
        self.assertEqual((new / header).read_bytes(), b"new header")

    def test_progress_counts_only_processed_input_files_and_bytes_for_copy_and_reuse(self):
        samples = []
        root = self.source.prepare(self.project_dir, lambda: False, progress=lambda *sample: samples.append(sample))
        manifest = json.loads((root / inputs._MANIFEST).read_bytes())["files"]
        files = len(manifest)
        size = sum(signature[3] for signature, _ in manifest.values())
        self.assertGreater(files, 0)
        self.assertGreater(size, 0)
        self.assertIn(("copying_inputs", 0, files, 0, size), samples)
        self.assertEqual(samples[-1], ("copying_inputs", files, files, size, size))
        samples.clear()
        self.assertEqual(self.source.prepare(self.project_dir, lambda: False, progress=lambda *sample: samples.append(sample)),
                         root)
        self.assertEqual(samples[-1], ("verifying_copy", files, files, size, size))
        self.assertFalse(any(sample[0] == "copying_inputs" for sample in samples))

    def test_cancelled_copy_never_publishes_and_is_retryable(self):
        cancelled = Event()
        original = inputs._stream

        def stream(path, signature, is_cancelled, output=None):
            if output is not None:
                cancelled.set()
            return original(path, signature, is_cancelled, output)

        with patch.object(inputs, "_stream", side_effect=stream):
            with self.assertRaisesRegex(StorageError, "cancelada"):
                self.source.prepare(self.project_dir, cancelled.is_set)
        parent = self.project_dir / "unreal_worker"
        self.assertEqual({entry.name for entry in parent.iterdir()}, {".inputs-lock"})
        self.assertTrue((self.prepare() / inputs._MANIFEST).is_file())

    def test_revocation_at_publication_discards_staging_and_preserves_an_existing_cache(self):
        def revoked():
            raise StorageError("autoridade revogada")

        with self.assertRaisesRegex(StorageError, "revogada"):
            self.source.prepare(self.project_dir, lambda: False, confirm_ready=revoked)
        parent = self.project_dir / "unreal_worker"
        self.assertEqual({entry.name for entry in parent.iterdir()}, {".inputs-lock"})
        ready = self.prepare()
        with self.assertRaisesRegex(StorageError, "revogada"):
            self.source.prepare(self.project_dir, lambda: False, confirm_ready=revoked)
        self.assertEqual(self.prepare(), ready)

    def test_cross_thread_preparations_share_one_publication(self):
        with ThreadPoolExecutor(max_workers=2) as workers:
            pending = [workers.submit(self.prepare) for _ in range(2)]
            roots = [item.result(timeout=20) for item in pending]
        self.assertEqual(roots[0], roots[1])
        self.assertEqual(list(roots[0].parent.glob("*/inputs.json")), [roots[0] / inputs._MANIFEST])

    def prepared_operation(self, root):
        project = root / "work/turn/revision/project/Game.uproject"
        self.write(project, b"{}")
        return unreal_adapter._prepared_editor_scope(root, self.source.installation(root), project, "fixture")

    @unittest.skipUnless(os.name == "nt", "lock da operação e ACLs da fixture Windows")
    def test_waits_for_the_active_generation_and_reuses_it_after_release(self):
        root = self.prepare()
        waiting = Event()

        def progress(stage, *_):
            if stage == "waiting_for_engine":
                waiting.set()

        with ThreadPoolExecutor(max_workers=1) as workers:
            with self.prepared_operation(root):
                pending = workers.submit(self.source.prepare, self.project_dir, lambda: False, progress=progress)
                self.assertTrue(waiting.wait(10))
                self.assertFalse(pending.done())
                self.assertEqual(list(root.parent.glob("*/inputs.json")), [root / inputs._MANIFEST])
            self.assertEqual(pending.result(timeout=10), root)
        self.assertEqual(unreal_adapter._prepared_operation_state(root), "ready")

    @unittest.skipUnless(os.name == "nt", "lock da operação e ACLs da fixture Windows")
    def test_waiting_is_cancelable_without_copying_or_disturbing_the_active_generation(self):
        root = self.prepare()
        cancelled = Event()

        def progress(stage, *_):
            if stage == "waiting_for_engine":
                cancelled.set()

        with self.prepared_operation(root):
            with self.assertRaisesRegex(StorageError, "cancelada"):
                self.source.prepare(self.project_dir, cancelled.is_set, progress=progress)
            self.assertEqual(unreal_adapter._prepared_operation_state(root), "active")
            self.assertEqual(list(root.parent.glob("*/inputs.json")), [root / inputs._MANIFEST])

    @unittest.skipUnless(os.name == "nt", "lock da operação e ACLs da fixture Windows")
    def test_republishes_after_uncertain_cleanup_and_keeps_historical_snapshot(self):
        original = self.prepare()
        self.addCleanup(unreal_adapter._prepared_roots.discard, original)
        artifact = original / "work/turn/revision/project/Saved/report.json"
        self.write(artifact, b'{"verified":true}')
        with self.prepared_operation(original) as (*_, quarantine):
            quarantine.set()
        self.assertEqual(unreal_adapter._prepared_operation_state(original), "quarantined")

        with unreal_adapter._lock:
            unreal_adapter._prepared_roots.discard(original)
        reopened = inputs.WorkerInputs(**vars(self.source))
        replacement = reopened.prepare(self.project_dir, lambda: False)
        self.assertNotEqual(replacement, original)
        self.assertEqual(reopened.prepare(self.project_dir, lambda: False), replacement)
        self.assertEqual(reopened.installation(original)["label"], "engine-fixture")
        self.assertEqual(artifact.read_bytes(), b'{"verified":true}')
        self.assertTrue((original / unreal_adapter._PREPARED_MARKER).is_file())
        self.assertEqual(len(list(original.parent.glob("*/inputs.json"))), 2)

    @unittest.skipUnless(os.name == "nt", "liberação do lock pelo Windows após saída abrupta")
    def test_process_exit_releases_the_lease_and_keeps_the_generation_quarantined(self):
        root = self.prepare()
        # Use the lease protocol without creating a profile that would need further cleanup.
        script = """
from pathlib import Path
import os
import sys
from app.lia import local_server, unreal_adapter

root = Path(sys.argv[1])
with unreal_adapter._prepared_operation_file(root, create=True) as operation:
    if not local_server._acquire(operation):
        sys.exit(87)
    unreal_adapter._publish_prepared_marker(root / unreal_adapter._PREPARED_MARKER)
    os._exit(23)
"""
        workspace = Path(__file__).resolve().parents[1]
        result = engine_process.run_command([sys.executable, "-B", "-c", script, str(root)], cwd=workspace,
                                            env=engine_process.build_env(), timeout=10)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(unreal_adapter._prepared_operation_state(root), "quarantined")
        self.assertNotEqual(self.prepare(), root)

    def test_legacy_activity_marker_does_not_authorize_a_replacement_copy(self):
        root = self.prepare()
        (root / unreal_adapter._PREPARED_MARKER).touch()
        with self.assertRaisesRegex(StorageError, "registro antigo ou inválido"):
            self.prepare()
        self.assertEqual(list(root.parent.glob("*/inputs.json")), [root / inputs._MANIFEST])

    @unittest.skipUnless(os.name == "nt", "identidade e retomada da preparação no Windows")
    def test_restart_reaps_only_the_abandoned_copy_with_its_recorded_identity(self):
        script = """
from pathlib import Path
import os, sys
from app.lia import unreal_worker_inputs as inputs, unreal_adapter

engine, msvc, kits, project = map(Path, sys.argv[1:])
tiny = inputs.WorkerInputs(engine, msvc, kits, "fixture", "5.9.0", 73)
inputs.WorkerInputs._plan = lambda self, plugins, identity: [(engine / unreal_adapter.CMD_REL, Path("ue/editor.exe"))]
def crash(stage, count, *_):
    if stage == "copying_inputs" and count:
        os._exit(23)
tiny.prepare(project, lambda: False, progress=crash)
"""
        parent = self.project_dir / "unreal_worker"
        other = parent / ".unreal-aaaaaaaa" / "owner.txt"
        self.write(other, b"controle")
        for replace in (False, True):
            with self.subTest(replace=replace):
                result = engine_process.run_command(
                    [sys.executable, "-B", "-c", script, str(self.source.engine), str(self.source.msvc),
                     str(self.source.kits), str(self.project_dir)], cwd=Path(__file__).resolve().parents[1],
                    env=engine_process.build_env(), timeout=10)
                self.assertEqual(result.returncode, 23, result.stderr)
                receipt = json.loads((parent / ".inputs-lock").read_bytes())
                abandoned = parent / receipt["stage"]
                self.assertEqual((abandoned / "ue/editor.exe").read_bytes(), b"cmd")
                if replace:
                    abandoned.rename(parent / "preserved")
                    self.write(abandoned / "replacement.txt", b"owner replacement")
                self.assertTrue((self.prepare() / inputs._MANIFEST).is_file())
                self.assertEqual(abandoned.exists(), replace)
                self.assertEqual((parent / ".inputs-lock").read_bytes(), b"")
                self.assertEqual(other.read_bytes(), b"controle")
                if replace:
                    self.assertEqual((abandoned / "replacement.txt").read_bytes(), b"owner replacement")
                    self.assertEqual((parent / "preserved/ue/editor.exe").read_bytes(), b"cmd")

    def test_checks_disk_space_and_source_scope_before_writing_bundle(self):
        with patch.object(inputs.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(StorageError, "espaço local insuficiente"):
                self.prepare()
        with self.assertRaisesRegex(StorageError, "separado"):
            self.source.prepare(self.source.engine, lambda: False)
        self.assertFalse((self.source.engine / "unreal_worker").exists())
        self.assertEqual(list((self.project_dir / "unreal_worker").glob("*/inputs.json")), [])

    def test_checks_space_for_inputs_and_pending_snapshot_before_copying(self):
        def active():
            return False

        identity = self.source._identity(active, {})
        _, _, copy_bytes = inputs._inventory(self.source._plan({}, identity), active)
        snapshot_bytes = 123456
        required = copy_bytes + snapshot_bytes + 10 * 1024**3
        parent = self.project_dir / "unreal_worker"
        with patch.object(inputs.shutil, "disk_usage", return_value=SimpleNamespace(free=required - 1)) as usage:
            with self.assertRaisesRegex(StorageError, rf"{required - 1} bytes, mínimo {required} bytes"):
                self.source.prepare(self.project_dir, active, snapshot_bytes=snapshot_bytes)
            usage.assert_called_once_with(parent)
        self.assertEqual(list(parent.glob(".unreal-*")), [])
        self.assertEqual(list(parent.glob("*/inputs.json")), [])

        with patch.object(inputs.shutil, "disk_usage", return_value=SimpleNamespace(free=required)):
            prepared = self.source.prepare(self.project_dir, active, snapshot_bytes=snapshot_bytes)
        with patch.object(inputs.shutil, "disk_usage") as usage:
            self.assertEqual(self.source.prepare(self.project_dir, active, snapshot_bytes=snapshot_bytes), prepared)
            usage.assert_not_called()

    def test_rejects_hardlinks_and_path_like_module_names(self):
        header = self.source.msvc / "include/header.h"
        link = header.with_name("linked.h")
        os.link(header, link)
        with self.assertRaisesRegex(StorageError, "hardlinks"):
            self.prepare()
        link.unlink()
        module_map = self.source.engine / unreal_adapter.EDITOR_MODULES_REL
        module_map.write_text(json.dumps({"BuildId": "73", "Modules": {"Core": "C:external.dll"}}), encoding="utf-8")
        with self.assertRaisesRegex(StorageError, "nome de módulo Unreal inválido"):
            self.prepare()


if __name__ == "__main__":
    unittest.main()
