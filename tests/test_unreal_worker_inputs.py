"""Exercise Studio's reusable Unreal inputs with small disposable file trees."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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

from app.lia import unreal_adapter, unreal_worker_inputs as inputs
from app.lia.storage import StorageError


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
        self.write(msvc / inputs._MSVC_BIN / "cl.exe", b"compiler")
        self.write(msvc / inputs._MSVC_BIN / "link.exe", b"linker")
        self.write(msvc / "include/header.h", b"header")
        self.write(msvc / "lib/x64/library.lib", b"library")
        self.write(kits / inputs._SDK_BIN / "rc.exe", b"resources")
        self.write(kits / "Include" / inputs._SDK_VERSION / "header.h", b"sdk header")
        self.write(kits / "Lib" / inputs._SDK_VERSION / "um/x64/sdk.lib", b"sdk library")
        self.write(kits / "Lib" / inputs._SDK_VERSION / "ucrt/x64/sdk.lib", b"ucrt library")
        self.enterContext(patch.object(inputs, "_ENGINE_INPUTS", tuple(ue)))

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def prepare(self):
        return self.source.prepare(self.project_dir, lambda: False)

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

    def test_cross_thread_preparations_share_one_publication(self):
        with ThreadPoolExecutor(max_workers=2) as workers:
            pending = [workers.submit(self.prepare) for _ in range(2)]
            roots = [item.result(timeout=20) for item in pending]
        self.assertEqual(roots[0], roots[1])
        self.assertEqual(list(roots[0].parent.glob("*/inputs.json")), [roots[0] / inputs._MANIFEST])

    def test_checks_disk_space_and_source_scope_before_writing_bundle(self):
        with patch.object(inputs.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(StorageError, "espaço local insuficiente"):
                self.prepare()
        with self.assertRaisesRegex(StorageError, "separado"):
            self.source.prepare(self.source.engine, lambda: False)
        self.assertFalse((self.source.engine / "unreal_worker").exists())
        self.assertEqual(list((self.project_dir / "unreal_worker").glob("*/inputs.json")), [])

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
