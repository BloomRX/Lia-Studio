"""Prova manual com o Storage histórico real. python -I -B tests/p05/compat_versions.py"""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

BASE = "c653bb5494a84b42bab8d6c1fcd2431370bbfff2"
REPO = Path(__file__).resolve().parents[2]


def load_legacy():
    from app.lia import engine_process
    from app.lia.env_contract import Profile, env_for

    env = env_for(Profile.GIT, os.environ, {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
                                            "GIT_ALLOW_PROTOCOL": "file"})
    package = ModuleType("legacy")
    package.__path__ = []
    sys.modules["legacy"] = package
    for name in ("storage", "start_routes"):
        result = engine_process.run_command(["git", "cat-file", "blob", f"{BASE}:app/lia/{name}.py"],
                                            cwd=REPO, env=env, timeout=15)
        result.check_returncode()
        module = ModuleType("legacy." + name)
        module.__package__ = "legacy"
        sys.modules[module.__name__] = module
        setattr(package, name, module)
        exec(compile(result.stdout, f"<{BASE}:{name}>", "exec"), vars(module))
    return package.storage.Storage


class Compatibility(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=os.environ["TEMP"])) / "root"

    def attach(self):
        with patch.object(storage, "_ROOT_STATES", {}):
            store = storage.Storage(self.root)
            store.kernel.attach()
            return store

    def test_old_new(self):
        old = Legacy(self.root)
        pid = old.create_project("Alfa")["id"]
        old.archive_project(pid)
        store = self.attach()
        self.assertEqual(store.kernel.current(pid)["state"], "archived")
        self.assertFalse(store.kernel.registry.path.exists())
        store.reopen_project(pid)
        self.assertEqual(json.loads(store.kernel.registry.path.read_bytes())["schema_version"], 2)

    def test_new_old_new(self):
        store = self.attach()
        a, b, c = [store.create_project(n, project_type="app")["id"] for n in ("Alfa", "Beta", "Gama")]
        store.save_general(a, "Alfa", "descricao", storage.project_revision(store.get_entry(a)))
        store.archive_project(a)
        reg = store.kernel.registry
        orphan = self.root / ".old.pending-delete-abcdef01"
        orphan.mkdir()
        (orphan / "data").write_bytes(b"keep")
        paths = [reg.path, reg.backup, reg.reference, orphan / "data"]
        before = [p.read_bytes() for p in paths]
        old = Legacy(self.root)
        old.reopen_project(a)
        old.archive_project(b)
        old.write_doc(c, "GDD.md", "texto")
        self.assertEqual([p.read_bytes() for p in paths], before)
        fresh = self.attach()
        self.assertEqual([fresh.kernel.current(p)["state"] for p in (a, b, c)], ["open", "archived", "open"])
        self.assertEqual(fresh.get_entry(a)["description"], "descricao")
        self.assertEqual(fresh.get_entry(a)["project_type"], "app")
        self.assertEqual(fresh.read_doc(c, "GDD.md"), "texto")
        fresh.write_doc(a, "GDD.md", "ok")
        fresh.reopen_project(b)
        self.assertEqual(fresh.lifecycle_issues()[0]["phase"], "untracked")
        Legacy(self.root).delete_project(b, confirm=True)
        again = self.attach()
        self.assertIsNone(again.get_entry(b))
        self.assertEqual(again.kernel.current(b)["state"], "diverged")
        self.assertEqual(again.read_doc(a, "GDD.md"), "ok")

    def test_schema_one_and_two(self):
        old = Legacy(self.root)
        pid = old.create_project("V1")["id"]
        path = self.root / "lia_lifecycle.json"
        record = {"schema_version": 1, "seq": 1, "sha_prev": None, "replay": {}, "tombstones": {},
                  "projects": {pid: dict(lineage="v1", epoch=1, state="open")}}
        path.write_text(json.dumps(record), encoding="utf-8")
        for schema in (1, 2):
            before = path.read_bytes()
            self.assertEqual(json.loads(before)["schema_version"], schema)
            old.write_doc(pid, "GDD.md", str(schema))
            self.assertEqual(path.read_bytes(), before)
            store = self.attach()
            self.assertEqual(store.read_doc(pid, "GDD.md"), str(schema))
            self.assertEqual(store.kernel.current(pid)["state"], "open")
            self.assertEqual(json.loads(path.read_bytes())["schema_version"], 2)

    def test_rollback_pair(self):
        store = self.attach()
        pid = store.create_project("Rollback")["id"]
        store.write_doc(pid, "GDD.md", "original")
        store.archive_project(pid)
        ref = store.kernel.registry.reference
        snapshot = self.root.with_name("snapshot")
        shutil.copytree(self.root, snapshot)
        saved = self.root.with_name("reference")
        shutil.copyfile(ref, saved)
        expected = sha256(store._index_path.read_bytes()).digest()
        store.reopen_project(pid)
        store.write_doc(pid, "GDD.md", "alterado")
        self.root.rename(self.root.with_name("later"))
        snapshot.rename(self.root)
        shutil.copyfile(saved, ref)
        self.assertEqual(sha256((self.root / storage.INDEX_FILE).read_bytes()).digest(), expected)
        old = Legacy(self.root)
        self.assertEqual(old.read_doc(pid, "GDD.md"), "original")
        old.reopen_project(pid)
        self.assertEqual(self.attach().kernel.current(pid)["state"], "open", "reabertura apos rollback")


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        os.environ.pop(key, None)
    with tempfile.TemporaryDirectory(dir=os.environ["TEMP"]) as temp:
        os.environ.update(USERPROFILE=temp, HOME=temp, LOCALAPPDATA=str(Path(temp) / "local"),
                          APPDATA=str(Path(temp) / "roaming"), LIA_PROJECTS_DIR=str(Path(temp) / "projects"),
                          TEMP=temp, TMP=temp)
        from app.lia import storage
        storage.owner_guard.arm(Path(temp) / "projects", (), {}, "")
        Legacy = load_legacy()
        unittest.main()
