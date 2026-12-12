"""Pedido e recibo por tarefa pela API local, com artefatos sintéticos."""
import copy
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.server as server
from app.lia import local_server, planning
from app.lia.storage import Storage


class TestAssetRequests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Storage(Path(tmp.name))
        self.pid = self.store.create_project("Pedido de asset")["id"]
        self.mid = planning.create_module(self.store, self.pid, {"name": "Cenário"})["id"]
        self.task = self.new_task()
        self.owner = "a" * 43  # Credencial sintética da fixture.
        patcher = patch.object(server, "storage", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.http.owner_verifier = local_server._digest_owner_token(self.owner)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.http.shutdown)
        self.base = f"http://127.0.0.1:{self.http.server_address[1]}/api/projects/{self.pid}"
        self.order = {"ref": "free-game-assets:3d:props/barrel#glb", "expected_sha256": "c" * 64, "confirm": True}

    def new_task(self):
        return planning.create_task(self.store, self.pid, self.mid, {"name": "Importar barril"})["id"]

    def route(self, task=None):
        return f"/tasks/{self.mid}/{task or self.task}/asset-request"

    def call(self, method, route, body=None, *, owner=True, status=200):
        headers = {"Content-Type": "application/json"}
        if owner:
            headers["Authorization"] = f"Bearer {self.owner}"
        req = Request(self.base + route, method=method, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            payload = json.load(response)
            self.assertEqual(response.code, status, payload)
            return payload

    def shipment(self, *, derivative=True):
        original = self.order["expected_sha256"]
        export = "d" * 64 if derivative else original
        destination = "/Game/ForgeDemo_" + "f" * 32
        report = {
            "schema": 1, "ok": True, "exportSha256": export, "destination": destination,
            "engine": "5.9.0-1+++UE5+Release-5.9", "counts": {"StaticMesh": 1},
            "assets": [[destination + "/Barrel", "StaticMesh"]],
            "config": {"api": "AssetImportTask", "options": {"automated": True, "replace_existing": False, "save": True},
                       "projectDefaults": True, "commandlet": True, "nullrhi": True},
        }
        raw = json.dumps(report, indent=2)
        config = ('{"api":"AssetImportTask","commandlet":true,"nullrhi":true,"options":'
                  '{"automated":true,"replace_existing":false,"save":true},"projectDefaults":true}')
        compat = {"profile": "unreal-5.9-interchange-v1"}
        if derivative:
            compat["derivativeSha256"] = export
        result = {
            "v": 1, "schema": "lia.asset-bank.receipt/1",
            "origin": {"provider": "free-game-assets", "ref": self.order["ref"]},
            "content": {"sha256": original, "format": "glb", "bytes": 1135064},
            "license": {"id": "CC0-1.0"}, "validation": {"state": "validated"}, "compat": compat,
            "authority": {"source": "local-host", "grantedBy": "host", "scopesUsed": ["query", "import"]},
            "consumption": {"consumer": "unreal", "engineVersion": "5.9.0", "confirmedBy": "studio",
                            "result": "imported", "counts": report["counts"],
                            "evidenceSha256": hashlib.sha256(raw.encode()).hexdigest(),
                            "importConfig": {"summary": {"api": "AssetImportTask", "save": True},
                                             "sha256": hashlib.sha256(config.encode()).hexdigest()}},
        }
        return {"confirm": True, "report_text": raw, "receipt": {"ok": True, "op": "receipt", "result": result}}

    def test_request_and_receipt_persist_on_task_with_idempotent_retry(self):
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        self.assertEqual(order["task_id"], self.task)
        self.assertEqual(order["status"], "awaiting_receipt")
        self.assertEqual(self.call("POST", route, self.order), order)
        receipt_route = f"{route}/{order['id']}/receipt"
        shipment = self.shipment()
        shipment["receipt"]["result"]["private_extra"] = "omit-this"
        attached = self.call("PUT", receipt_route, shipment)
        self.assertEqual(self.call("PUT", receipt_route, shipment), attached)
        self.assertEqual(attached["status"], "receipt_attached")
        self.assertEqual(attached["export_sha256"], "d" * 64)
        self.assertEqual(attached["receipt"]["content"]["sha256"], self.order["expected_sha256"])
        self.assertEqual(attached["receipt"]["consumption"]["result"], "imported")
        self.assertNotIn("omit-this", json.dumps(attached))
        reopened = Storage(self.store.projects_dir)
        task = planning.get_modules(reopened, self.pid)[0]["tasks"][0]
        self.assertEqual(task["asset_request"], attached)
        self.assertEqual(self.call("GET", "/modules", owner=False)["modules"][0]["tasks"][0], task)
        self.assertEqual((task["status"], task["execution_status"], task["approval_status"], task["permissions"]),
                         ("pendente", "not_run", "required", []))

    def test_requires_owner_and_confirmation_and_denies_coordinator(self):
        route = self.route()
        self.call("POST", route, self.order, owner=False, status=403)
        self.call("POST", route, {**self.order, "confirm": 1}, status=400)
        self.http.coordinator_only = True
        self.call("POST", route, self.order, status=403)
        self.http.coordinator_only = False
        self.assertNotIn("asset_request", planning.get_modules(self.store, self.pid)[0]["tasks"][0])
        order = self.call("POST", route, self.order, status=201)
        receipt_route = f"{route}/{order['id']}/receipt"
        self.call("PUT", receipt_route, self.shipment(), owner=False, status=403)
        self.call("PUT", receipt_route, {**self.shipment(), "confirm": False}, status=400)
        self.assertIsNone(self.call("POST", route, self.order)["receipt"])

    def test_rejects_mismatches_wrong_task_and_replay(self):
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        self.call("POST", route, {**self.order, "expected_sha256": "f" * 64}, status=400)
        receipt_route = f"{route}/{order['id']}/receipt"
        shipment = self.shipment(derivative=False)
        for section, field, wrong in (("content", "sha256", "e" * 64), ("origin", "ref", "other:item"),
                                      ("compat", "derivativeSha256", "e" * 64), ("consumption", "result", "failed"),
                                      ("consumption", "evidenceSha256", "e" * 64), ("consumption", "counts", {"StaticMesh": True}),
                                      ("consumption", "importConfig", {"sha256": "e" * 64})):
            with self.subTest(field=field):
                bad = copy.deepcopy(shipment)
                bad["receipt"]["result"][section][field] = wrong
                self.call("PUT", receipt_route, bad, status=400)
        self.call("PUT", receipt_route, {**shipment, "report_text": shipment["report_text"] + "\n"}, status=400)
        other_route = self.route(self.new_task())
        other = self.call("POST", other_route, self.order, status=201)
        self.call("PUT", f"{other_route}/{order['id']}/receipt", shipment, status=400)
        attached = self.call("PUT", receipt_route, shipment)
        self.assertEqual(attached["export_sha256"], self.order["expected_sha256"])
        self.call("PUT", receipt_route, self.shipment(), status=400)
        self.call("PUT", f"{other_route}/{other['id']}/receipt", shipment, status=400)


if __name__ == "__main__":
    unittest.main()
