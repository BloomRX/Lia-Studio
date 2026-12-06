"""Cliente do Unreal MCP: servidor HTTP falso (formato do servidor oficial da Epic), sem Unreal."""
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import agent_runtime as ar, unreal_mcp_client as um
from app.lia.storage import Storage, StorageError

TOOLS = {"Fake.LevelToolset": [("GetCurrentLevel", "read"), ("AddToSceneFromClass", "write"), ("Mystery", None)]}


def make_handler(project_dir, log):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, msg_id, result):
            raw = json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "s1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method, mid = body["method"], body.get("id")
            if method == "initialize":
                meta = {"projectName": "Fake", "projectDirectory": project_dir, "projectFile": project_dir + "Fake.uproject",
                        "engineVersion": "5.9.0-1"}
                return self.reply(mid, {"protocolVersion": "2025-11-25", "serverInfo": {"name": "unreal-mcp", "version": "5.9.0-1"},
                                        "_meta": {"com.epicgames.unrealengine/instance": meta}})
            if mid is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if method == "tools/list":
                return self.reply(mid, {"tools": [{"name": n} for n in um.META_TOOLS]})
            args = body["params"]["arguments"]
            name = body["params"]["name"]
            log.append((name, args))
            if name == "list_toolsets":
                text = "\n".join(f"- {k}: toolset falso" for k in TOOLS)
            elif name == "describe_toolsets":
                text = json.dumps({"toolsets": {k: {"tools": [
                    {"name": f"{k}.{t}", "description": "d", "annotations": ({"accessMode": a} if a else {})}
                    for t, a in v]} for k, v in TOOLS.items() if k in args["toolset_names"]}})
            else:
                text = json.dumps({"returnValue": "ok"})
            self.reply(mid, {"content": [{"type": "text", "text": text}]})
    return H


class UnrealMcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "fixture"
        self.ws.mkdir()
        self.log = []
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.ws.as_posix() + "/", self.log))
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.port = self.http.server_address[1]
        self.store = Storage(self.root / "studio")
        self.pid = self.store.create_project("t")["id"]

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.tmp.cleanup()

    def call(self, tool, confirm=None, ws=None, **extra):
        body = {"port": self.port, "workspace": str(ws or self.ws), "toolset": "Fake.LevelToolset", "tool": tool, **extra}
        if confirm is not None:
            body["confirm"] = confirm
        return um.call(self.store, self.pid, body)

    def test_probe_identity_and_selective_discovery(self):
        seen = um.probe(self.port, str(self.ws))
        self.assertTrue(seen["reachable"] and seen["tool_search"] and seen["official_epic_server"] and seen["matches_workspace"])
        self.assertFalse(um.probe(self.port, str(self.root))["matches_workspace"])
        self.assertFalse(um.probe(self.port + 1 if self.port < 65535 else 1500)["reachable"])
        self.assertEqual(um.list_toolsets(self.port, str(self.ws)), [{"name": "Fake.LevelToolset", "summary": "toolset falso"}])
        tools = um.describe(self.port, str(self.ws), ["Fake.LevelToolset"])
        self.assertEqual({t["tool"]: t["access"] for t in tools},
                         {"GetCurrentLevel": "read", "AddToSceneFromClass": "write", "Mystery": "unknown"})
        with self.assertRaises(StorageError):
            um.describe(self.port, str(self.ws), ["a"] * 6)
        with self.assertRaises(StorageError):
            um.list_toolsets(self.port, str(self.root))  # editor de outro projeto

    def test_write_policy_and_metadata_only_history(self):
        self.assertTrue(self.call("GetCurrentLevel")["ok"])
        for tool in ("AddToSceneFromClass", "Mystery"):
            with self.assertRaises(StorageError):  # sem confirmação
                self.call(tool)
            with self.assertRaises(StorageError):  # confirmado, mas workspace não descartável
                self.call(tool, confirm=True)
        (self.ws / ".lia-disposable").write_text("")
        done = self.call("AddToSceneFromClass", confirm=True, arguments={"name": "x"})
        self.assertEqual((done["ok"], done["access"]), (True, "write"))
        with self.assertRaises(StorageError):
            self.call("Inexistente", confirm=True)
        with self.assertRaises(StorageError):
            self.call("GetCurrentLevel", ws=self.root)
        calls = um.list_calls(self.store, self.pid)
        self.assertEqual([c["tool"] for c in calls], ["GetCurrentLevel", "AddToSceneFromClass"])
        self.assertNotIn("returnValue", json.dumps(calls))  # nenhum conteúdo retornado é persistido
        self.assertEqual(len(calls[0]["result_sha256"]), 64)

    def test_endpoint_must_be_loopback_and_official_path(self):
        for bad in ("http://example.com:8000/mcp", "http://127.0.0.1:8000/other", "https://127.0.0.1:8000/mcp"):
            with self.assertRaises(StorageError):
                um._Session(bad)
        for bad_port in (80, 70000, True, "8000"):
            with self.assertRaises(StorageError):
                um.endpoint_for(bad_port)

    def test_agent_argv_discovery_only_unless_edit(self):
        url = um.endpoint_for(8000)
        read = ar.build_argv("claude", "claude.exe", "p", "read_only", self.ws, budget=0.1, mcp_url=url)
        allowed = read[read.index("--allowedTools") + 1]
        self.assertIn("mcp__unreal-mcp__describe_tools", allowed)
        self.assertNotIn("call_tool", allowed)
        self.assertIn("--strict-mcp-config", read)
        self.assertEqual(json.loads(read[read.index("--mcp-config") + 1])["mcpServers"]["unreal-mcp"]["url"], url)
        edit = ar.build_argv("claude", "claude.exe", "p", "edit", self.ws, budget=0.1, mcp_url=url, mcp_write=True)
        self.assertIn("mcp__unreal-mcp__call_tool", edit[edit.index("--allowedTools") + 1])
        codex = ar.build_argv("codex", "codex.exe", "p", "read_only", self.ws, budget=0.1, mcp_url=url)
        enabled = codex[codex.index('mcp_servers.unreal-mcp.enabled_tools=["list_toolsets", "describe_toolsets", "describe_tools"]')]
        self.assertNotIn("call_tool", enabled)
        plain = ar.build_argv("claude", "claude.exe", "p", "read_only", self.ws, budget=0.1)
        self.assertNotIn("--mcp-config", plain)


if __name__ == "__main__":
    unittest.main()
