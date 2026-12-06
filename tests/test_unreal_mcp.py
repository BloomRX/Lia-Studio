"""Loopback MCP contract tests without starting an engine or a model."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import unreal_mcp
from app.lia.storage import StorageError


class UnrealMCPTest(unittest.TestCase):
    def setUp(self):
        self.process = SimpleNamespace(pid=os.getpid(), is_running=lambda: True)

    def test_listener_must_belong_to_supervised_process_and_be_loopback_only(self):
        for bad in ([("127.0.0.1", 8000, self.process.pid + 1)],
                    [("0.0.0.0", 8000, self.process.pid)],
                    [("127.0.0.1", 8000, self.process.pid), ("::", 8000, self.process.pid)], []):
            with patch.object(unreal_mcp, "_listeners", side_effect=[bad, []]):
                with self.assertRaisesRegex(StorageError, "porta MCP"):
                    unreal_mcp._check_endpoint(self.process, 8000)
        self.process.is_running = lambda: False
        with patch.object(unreal_mcp, "_listeners") as listeners:
            with self.assertRaisesRegex(StorageError, "encerrada"):
                unreal_mcp._check_endpoint(self.process, 8000)
            listeners.assert_not_called()

    def test_preview_rejects_discovery_and_local_api_rejects_unscoped_calls(self):
        from app import server
        local = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 0)),
                                client_address=("127.0.0.1", 9000))
        remote = SimpleNamespace(server=local.server, client_address=("192.0.2.1", 9000))
        with patch.object(unreal_mcp, "discover") as discover:
            self.assertEqual(server.api_projects(remote, "p", ["unreal", "mcp", "discover"], "POST", {}, {})[1], 403)
            for path in (["unreal-mcp", "call"], ["unreal-mcp", "toolsets"], ["unreal-mcp", "describe"]):
                with self.assertRaisesRegex(StorageError, "autorização por ferramenta"):
                    server.api_projects(local, "p", path, "POST", {}, {})
            discover.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "tabela de sockets Windows")
    def test_discovers_with_fixed_methods_and_projects_only_names(self):
        calls = []
        expected_pid = self.process.pid

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = body["method"]
                calls.append((self.path, method, body.get("params"), self.headers.get("Mcp-Session-Id")))
                if method == "notifications/initialized":
                    self.send_response(202)
                    self.end_headers()
                    return
                results = {
                    "initialize": {"protocolVersion": "2025-03-26", "serverInfo": {"name": "unreal-mcp"},
                                   "instructions": "mensagem privada",
                                   "_meta": {"com.epicgames.unrealengine/instance": {
                                       "projectName": "LiaFixture", "processId": expected_pid}}},
                    "tools/list": {"tools": [{"name": "list_toolsets", "description": "schema privado"},
                                              {"name": "call_tool"}, {"name": "<script>"}],
                                   "nextCursor": "cursor privado"},
                    "tools/call": {"content": [{"type": "text", "text": "Toolsets:\n- game.tags: dados da fixture"}]},
                }
                result = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": results[method]}).encode()
                self.send_response(200)
                self.send_header("Mcp-Session-Id", "test-session")
                if method == "tools/list":
                    result = b"event: message\ndata: " + result + b"\n\n"
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(result)

            def do_DELETE(self):
                calls.append((self.path, "close", None, self.headers.get("Mcp-Session-Id")))
                self.send_response(204)
                self.end_headers()

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            payload = {"revision": "selected", "port": server.server_address[1], "confirm": True}
            try:
                with patch.object(unreal_mcp.editor_runs, "active_unreal_editor", return_value=("aabbcc112233", "LiaFixture", self.process)):
                    with self.assertRaises(StorageError):
                        unreal_mcp.discover(None, "p", {**payload, "url": "https://example.invalid"})
                    self.assertEqual(calls, [])
                    result = unreal_mcp.discover(None, "p", payload)
                    self.assertEqual(result["toolsets"], ["game.tags"])
                    self.assertEqual(result["tools"], ["call_tool", "list_toolsets"])
                    self.assertTrue(result["tools_truncated"])
                    self.assertNotIn("privad", json.dumps(result))
                    self.assertEqual([item[1] for item in calls], ["initialize", "notifications/initialized", "tools/list", "tools/call", "close"])
                    self.assertEqual(calls[3][2], {"name": "list_toolsets", "arguments": {}})
                    self.assertTrue(all(item[0] == "/mcp" for item in calls))
                calls.clear()
                with patch.object(unreal_mcp.editor_runs, "active_unreal_editor", return_value=("aabbcc112233", "OutroProjeto", self.process)):
                    with self.assertRaisesRegex(StorageError, "identidade"):
                        unreal_mcp.discover(None, "p", payload)
                    self.assertEqual([item[1] for item in calls], ["initialize", "close"])
            finally:
                server.shutdown()
                worker.join(3)


if __name__ == "__main__":
    unittest.main()
