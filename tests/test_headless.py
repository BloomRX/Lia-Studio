"""Headless API and service discovery, using temporary stores and no providers."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia.storage import Storage, storage_id
import run


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Storage(self.root / "studio")
        self.game = self.root / "game"
        self.game.mkdir()
        self.descriptor = self.game / "Fixture.uproject"
        self.descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        (self.game / "PROJECT_INDEX.md").write_text("Contexto original", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.game), "init", "-q"], check=True)
        self.http = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.http.shutdown)
        self.store_patch = self.enterContext(patch.object(server, "storage", self.store))

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=10)
        try:
            conn.request(method, path, json.dumps(body).encode() if body is not None else None,
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def link(self, path):
        return self.request("POST", "/api/headless/projects", {"path": str(path)})

    def test_folder_or_descriptor_reuses_same_project_and_preserves_external_files(self):
        status, first = self.link(self.game)
        self.assertEqual(status, 201, first)
        self.assertEqual(self.link(self.descriptor), (200, {**first, "created": False}))
        pid = first["project_id"]
        self.assertEqual(list(self.store.project_path(pid).iterdir()), [])
        url = f"/api/projects/{pid}/context"
        status, result = self.request("GET", url)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["git"]["root"], str(self.game))
        self.assertEqual(result["engine"]["id"], "unreal")
        self.assertEqual(result["documents"], [{"path": "PROJECT_INDEX.md", "bytes": 17, "selected": False}])
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            status, content = self.request("GET", url + "?doc=PROJECT_INDEX.md")
            self.assertEqual(status, 200, content)
            self.assertEqual(content["documents"][0]["content"], "Contexto original")
            self.assertEqual(len(content["documents"][0]["sha256"]), 64)
        self.assertEqual(self.request("GET", url + "?doc=.env")[0], 400)
        self.assertEqual((self.game / "PROJECT_INDEX.md").read_bytes(), b"Contexto original")
        self.assertEqual(self.descriptor.read_bytes(), b'{"FileVersion":3,"EngineAssociation":"5.9"}')

    def test_ambiguous_folder_requires_descriptor_without_creating_a_studio_project(self):
        (self.game / "project.godot").write_text("config_version=5", encoding="utf-8")
        status, response = self.link(self.game)
        self.assertEqual(status, 400, response)
        self.assertEqual(self.store.list_projects(), [])
        self.assertEqual(self.link(self.descriptor)[0], 201)

    def test_server_discovery_reuses_only_matching_storage(self):
        port = self.http.server_address[1]
        self.assertTrue(run._instance(port, storage_id(self.store.projects_dir)))
        with patch.object(run, "default_projects_dir", return_value=self.store.projects_dir):
            self.assertEqual(run.ensure(port), {"url": f"http://127.0.0.1:{port}", "state": "reused"})
        with self.assertRaisesRegex(ValueError, "outro armazenamento"):
            run._instance(port, storage_id(self.root / "other"))


if __name__ == "__main__":
    unittest.main()
