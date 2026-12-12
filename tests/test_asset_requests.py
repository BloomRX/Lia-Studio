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
from subprocess import CompletedProcess
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.server as server
from app.lia import asset_gateway, local_server, planning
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

    def gateway_fixture(self, *, wrong_export=False, fail_call=False, fail_revoke=False):
        gateway = asset_gateway.Gateway(["fixture"], self.store.projects_dir, {})
        host = patch.object(asset_gateway.Gateway, "from_host", return_value=gateway)
        host.start()
        self.addCleanup(host.stop)
        envelope = self.shipment()["receipt"]
        if wrong_export:
            envelope["result"]["compat"]["derivativeSha256"] = "e" * 64
        grant_id = "b" * 32
        recorded = False
        calls = []

        def run(argv, *, input_data, **kwargs):
            nonlocal recorded
            action, *args = argv[1:]
            request = json.loads(input_data)
            if action in ("grant", "revoke"):
                self.assertEqual(request, {"operatorToken": "o" * 43})
            calls.append((action, args, request))
            if action == "call":
                self.assertEqual(request["token"], "c" * 43)
                op = request["op"]
                if fail_call:
                    return CompletedProcess(argv, 1, b'{"ok":false,"error":{"code":"forge_timeout"}}', b"")
                if op == "acquire":
                    result = {"ref": self.order["ref"], "sha256": self.order["expected_sha256"],
                              "bytes": 1135064, "state": "cached"}
                elif op == "recordConsumption":
                    recorded = True
                    result = {"sha256": self.order["expected_sha256"]}
                else:
                    result = copy.deepcopy(envelope["result"])
                    if not recorded:
                        del result["consumption"]
                        result["authority"]["scopesUsed"] = ["query"]
                reply = {"ok": True, "op": op, "result": result}
            elif action == "grant":
                reply = {"ok": True, "result": {"grantId": grant_id}}
            else:
                self.assertEqual(args, [grant_id])
                reply = {"ok": True, "result": {"grantId": grant_id, "revoked": not fail_revoke}}
            return CompletedProcess(argv, 0, json.dumps(reply).encode(), b"")

        runner = patch.object(asset_gateway.engine_process, "run_command", side_effect=run)
        runner.start()
        self.addCleanup(runner.stop)
        return calls

    def test_separate_owner_approvals_use_persisted_request_and_revoke_each_grant(self):
        calls = self.gateway_fixture()
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        base = f"{route}/{order['id']}"
        approve = {"confirm": True, "operator_token": "o" * 43, "consumer_token": "c" * 43}
        consumption = {**approve, "report_text": self.shipment()["report_text"]}
        self.call("POST", base + "/acquire", approve, owner=False, status=403)
        self.call("POST", base + "/acquire", {**approve, "confirm": 1}, status=400)
        self.call("POST", base + "/acquire", {**approve, "ref": "other:asset"}, status=400)
        self.call("POST", base + "/consumption", consumption, status=400)
        self.http.coordinator_only = True
        self.call("POST", base + "/acquire", approve, status=403)
        self.http.coordinator_only = False
        self.assertEqual(calls, [])

        acquired = self.call("POST", base + "/acquire", approve)
        self.assertEqual(acquired["status"], "acquired")
        self.assertIsNone(acquired["receipt"])
        self.assertEqual(self.call("POST", base + "/acquire", approve), acquired)
        self.assertEqual(calls[0][1], ["studio-m3", "--scope", "download", "--ttl", "120", "--remote", "free-game-assets"])
        self.assertEqual(calls[1][2]["op"], "acquire")
        self.assertEqual(calls[1][2]["req"], {"ref": self.order["ref"], "expectedSha256": self.order["expected_sha256"]})
        self.assertEqual([call[0] for call in calls], ["grant", "call", "revoke"])

        self.call("POST", base + "/consumption", consumption, owner=False, status=403)
        self.call("POST", base + "/consumption", {**consumption, "confirm": False}, status=400)
        self.call("POST", base + "/consumption", {**consumption, "report_text": "{}"}, status=400)
        receipt = self.call("POST", base + "/consumption", consumption)
        self.assertEqual(receipt["status"], "receipt_attached")
        self.assertEqual(self.call("POST", base + "/consumption", consumption), receipt)
        self.assertEqual(calls[3][1], ["studio-m3", "--scope", "query,import", "--ttl", "120"])
        self.assertEqual([call[0] for call in calls[3:]], ["grant", "call", "call", "call", "revoke"])
        self.assertEqual([call[2]["op"] for call in calls[4:7]], ["receipt", "recordConsumption", "receipt"])
        self.assertEqual(calls[5][2]["req"], {
            "sha256": self.order["expected_sha256"], "consumer": "unreal", "engineVersion": "5.9.0",
            "importConfig": {"summary": {"api": "AssetImportTask", "save": True},
                             "config": json.loads(consumption["report_text"])["config"]},
            "result": "imported", "counts": {"StaticMesh": 1},
            "evidenceSha256": hashlib.sha256(consumption["report_text"].encode()).hexdigest(),
        })
        task = planning.get_modules(Storage(self.store.projects_dir), self.pid)[0]["tasks"][0]
        self.assertEqual(task["asset_request"], receipt)
        self.assertEqual(task["status"], "pendente")
        self.assertNotIn("operator_token", json.dumps(task))
        self.assertNotIn("consumer_token", json.dumps(task))

    def test_divergent_report_never_records_and_grant_is_revoked(self):
        calls = self.gateway_fixture(wrong_export=True)
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        base = f"{route}/{order['id']}"
        approve = {"confirm": True, "operator_token": "o" * 43, "consumer_token": "c" * 43}
        acquired = self.call("POST", base + "/acquire", approve)
        self.call("POST", base + "/consumption", {**approve, "report_text": self.shipment()["report_text"]}, status=400)
        self.assertEqual([call[0] for call in calls[3:]], ["grant", "call", "revoke"])
        self.assertEqual(self.call("POST", route, self.order), acquired)

    def test_gateway_failure_still_revokes(self):
        calls = self.gateway_fixture(fail_call=True)
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        approve = {"confirm": True, "operator_token": "o" * 43, "consumer_token": "c" * 43}
        self.call("POST", f"{route}/{order['id']}/acquire", approve, status=400)
        self.assertEqual([call[0] for call in calls], ["grant", "call", "revoke"])
        self.assertEqual(self.call("POST", route, self.order), order)

    def test_unconfirmed_revocation_does_not_advance_request(self):
        self.gateway_fixture(fail_revoke=True)
        route = self.route()
        order = self.call("POST", route, self.order, status=201)
        approve = {"confirm": True, "operator_token": "o" * 43, "consumer_token": "c" * 43}
        error = self.call("POST", f"{route}/{order['id']}/acquire", approve, status=400)
        self.assertIn("120 segundos", error["error"])
        self.assertEqual(self.call("POST", route, self.order), order)


if __name__ == "__main__":
    unittest.main()
