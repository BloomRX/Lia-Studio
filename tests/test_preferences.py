"""Geral usa só o armazenamento descartável, sem abrir um servidor ou consultar agentes."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import preferences, storage


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="lia-preferences-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = storage.Storage(self.root)
        self.path = self.root / "preferences.json"
        self.backup = self.root / "preferences.json.bak"
        self.light = {"theme": "light", "scale": 125}
        self.defaults = {"theme": "dark", "scale": 100}

    def test_read_only_defaults_and_restart(self):
        self.assertEqual(preferences.read(self.store), self.defaults)
        self.assertEqual(list(self.root.iterdir()), [])
        for values in (self.light, {"theme": "auto", "scale": 90}, {"theme": "dark", "scale": 110}):
            preferences.save(self.store, values)
            expected = json.dumps({"schema_version": 2, "data": values}, indent=2).encode()
            self.assertEqual(self.path.read_bytes(), expected)
            self.assertEqual(preferences.read(storage.Storage(self.root)), values)

    def test_api_local_and_scoped_to_general(self):
        with patch.object(storage, "default_projects_dir", return_value=self.root):
            from app import server

        def request(method, body=None, host="127.0.0.1", path="/api/preferences"):
            handler = SimpleNamespace(path=path, command=method, _body=body,
                                      server=SimpleNamespace(server_address=(host, 0)),
                                      client_address=("127.0.0.1", 1))
            return server.Handler._dispatch_api(handler)

        other = self.root / "lia_settings.json"
        other.write_bytes(b'{"mode":"offline"}\r\n')
        with patch.object(server, "storage", self.store):
            self.assertEqual(request("GET"), (self.defaults, 200))
            self.assertEqual(request("PUT", self.light, "0.0.0.0")[1], 403)
            self.assertEqual(request("PUT", dict(self.light, language="en"))[1], 400)
            self.assertFalse(self.path.exists())
            self.assertEqual(request("PUT", self.light), (self.light, 200))
            self.assertEqual(request("GET"), (self.light, 200))
            self.assertEqual(request("PUT", self.defaults), (self.defaults, 200))
            self.assertEqual(request("GET"), (self.defaults, 200))
            self.assertEqual(request("POST", {"confirm": True}, path="/api/preferences/recover")[1], 400)
            self.assertEqual(request("POST", {"confirm": True, "name": self.path.name},
                                     "0.0.0.0", "/api/storage/recover")[1], 403)
            self.path.write_bytes(b"{}")
            self.assertEqual(request("GET")[1], 400)
            self.assertEqual(request("POST", {"confirm": True}, "0.0.0.0", "/api/preferences/recover")[1], 403)
            self.assertEqual(request("POST", {"confirm": True}, path="/api/preferences/recover"), (self.light, 200))
        self.assertEqual(other.read_bytes(), b'{"mode":"offline"}\r\n')
        preserved, = self.root.glob("preferences.json.corrupt-*")
        self.assertEqual(set(self.root.iterdir()), {self.path, self.backup, other, preserved})

    def test_validation_precedes_any_write(self):
        preferences.save(self.store, self.light)
        with patch.object(self.store, "_atomic_write") as write:
            for bad in (None, [], {}, {"theme": "dark"}, dict(self.light, theme="unknown"),
                        dict(self.light, theme=[]), dict(self.light, notifications=True),
                        *(dict(self.light, scale=s) for s in (True, "100", 100.0, 101, 0, None))):
                with self.subTest(bad=bad), self.assertRaises(storage.StorageError):
                    preferences.save(self.store, bad)
            write.assert_not_called()

    def test_backup_and_confirmed_recovery_preserve_exact_bytes(self):
        original = b'{\r\n "theme": "auto",\n "scale": 110\r\n}\n'
        self.path.write_bytes(original)
        preferences.save(self.store, self.light)
        self.assertEqual(self.backup.read_bytes(), original)
        for invalid in (b'\xff', b'{', b'{}', b'{"schema_version":2}', b'{"theme":"light","scale":false}'):
            self.path.write_bytes(invalid)
            with self.assertRaises(storage.StorageError):
                preferences.read(self.store)
            with self.assertRaises(storage.StorageError):
                preferences.save(self.store, self.defaults)
            issue, = self.store.inspect_json_issues()
            self.assertTrue(issue["backup_available"])
            with self.assertRaises(storage.StorageError):
                self.store.recover_json(issue["name"])
            self.assertEqual(self.path.read_bytes(), invalid)
            self.assertEqual(self.backup.read_bytes(), original)
            result = self.store.recover_json(issue["name"], confirm=True)
            self.assertEqual((self.root / result["preserved"]).read_bytes(), invalid)
            self.assertEqual(self.path.read_bytes(), original)
            self.assertEqual(preferences.read(self.store), {"theme": "auto", "scale": 110})

    def test_invalid_backup_or_future_version_is_never_restored(self):
        preferences.save(self.store, self.light)
        original = self.path.read_bytes()
        for bad, backup in ((b'{', b'{"theme":"unknown","scale":100}'),
                            (b'{"schema_version":999,"data":{}}', original)):
            self.path.write_bytes(bad)
            self.backup.write_bytes(backup)
            self.assertFalse(self.store.inspect_json_issues()[0]["backup_available"])
            with self.assertRaises(storage.StorageError):
                preferences.recover(self.store, {"confirm": True})
            self.assertEqual(self.path.read_bytes(), bad)

    def test_recovery_without_backup_requires_explicit_choice_and_preserves_original(self):
        self.path.write_bytes(b"\xff\r\n")
        with self.assertRaises(storage.StorageError):
            self.store.recover_json(self.path.name, confirm=True)
        for body in ({}, {"confirm": 1}, {"confirm": True, "name": "other.json"}):
            with self.assertRaises(storage.StorageError):
                preferences.recover(self.store, body)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(preferences.recover(self.store, {"confirm": True}), self.defaults)
        preserved, = self.root.glob("preferences.json.corrupt-*")
        self.assertEqual(preserved.read_bytes(), b"\xff\r\n")
        self.assertEqual(self.path.read_bytes(), self.backup.read_bytes())
        self.assertEqual(self.store.inspect_json_issues(), [])

    def test_divergent_temporary_bytes_are_rejected_before_replace(self):
        preferences.save(self.store, self.light)
        original = self.path.read_bytes()
        read = Path.read_bytes

        def divergent(path):
            content = read(path)
            return content + b" " if path.suffix == ".tmp" and b'"dark"' in content else content

        with patch.object(Path, "read_bytes", divergent), self.assertRaises(storage.StorageError):
            preferences.save(self.store, self.defaults)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.root.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
