"""Opt-in live smoke against an installed Unreal 5.9 editor and a disposable project."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import editor_runs, unreal_adapter, unreal_mcp
from app.lia.storage import Storage


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_MCP_ROOT"),
                     "Unreal MCP opt-in via LIA_TEST_UNREAL_MCP_ROOT")
class LiveUnrealMCP(unittest.TestCase):
    def _discover_through_studio(self, store, pid, rev, port, process, deadline):
        from app import server
        with patch.object(server, "storage", store), ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as api:
            worker = threading.Thread(target=api.serve_forever, daemon=True)
            worker.start()
            endpoint = f"http://127.0.0.1:{api.server_address[1]}/api/projects/{pid}/unreal/mcp/discover"
            request = Request(endpoint, data=json.dumps({"revision": rev, "port": port, "confirm": True}).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            try:
                while time.monotonic() < deadline and process.is_running():
                    try:
                        with urlopen(request, timeout=16) as response:
                            return json.load(response)
                    except HTTPError as exc:
                        with exc:
                            error = json.load(exc).get("error", "")
                        if "editor Unreal ainda está ocupado" not in error:
                            self.fail(f"HTTP {exc.code}: {error}")
                        time.sleep(2)
                self.fail("o editor Unreal não ficou disponível para listar toolsets antes do prazo")
            finally:
                api.shutdown()
                worker.join(3)

    def test_discovers_only_in_the_supervised_fixture_editor(self):
        engine = unreal_adapter.read_install(os.environ["LIA_TEST_UNREAL_MCP_ROOT"])
        self.assertTrue(engine["verified"] and engine["version"].startswith("5.9."), engine)
        with socket.socket() as reserved:
            reserved.bind((unreal_mcp.LOOPBACK, 0))
            port = reserved.getsockname()[1]
        root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-mcp-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
        game = root / "game"
        config_dir = game / "Config"
        config_dir.mkdir(parents=True)
        (game / "Content").mkdir()
        (game / editor_runs.UNREAL_FIXTURE_MARKER).touch()
        descriptor = game / "LiaMcpSmoke.uproject"
        enabled = ("ModelContextProtocol", "GameplayTagsToolset")
        disabled = ("Fab", "AllToolsets", "AIAssistant", "AndroidFileServer", "TcpMessaging", "UdpMessaging")
        descriptor.write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.9", "Plugins": [
            {"Name": name, "Enabled": name in enabled} for name in (*enabled, *disabled)
        ]}), encoding="utf-8")
        (config_dir / "DefaultEngine.ini").write_text(
            "[/Script/EngineSettings.GameMapsSettings]\nEditorStartupMap=/Engine/Maps/Entry\n"
            "[/Script/WindowsTargetPlatform.WindowsTargetSettings]\nDefaultGraphicsRHI=DefaultGraphicsRHI_DX11\n",
            encoding="utf-8",
        )
        (config_dir / "DefaultEditorPerProjectUserSettings.ini").write_text(
            "[/Script/ModelContextProtocol.ModelContextProtocolSettings]\n"
            f"bAutoStartServer=True\nServerPortNumber={port}\nServerUrlPath=/mcp\nbEnableToolSearch=True\n"
            "!AdditionalAllowedOrigins=ClearArray\n", encoding="utf-8",
        )
        store = Storage(root / "studio")
        pid = store.create_project("Unreal MCP smoke")["id"]
        config = editor_runs.save_config(store, pid, "unreal", {
            "executable": str(Path(engine["root"]) / unreal_adapter.EDITOR_REL),
            "project_path": str(descriptor), "confirm": True,
        })
        rev = config["revision"]
        run = editor_runs.launch(store, pid, "unreal", {
            "revision": rev, "module_id": "", "task_id": "", "action": "editor", "confirm": True,
        })
        self.assertEqual(run["status"], "running", run)
        rid, _, process = editor_runs.active_unreal_editor(store, pid, rev)
        try:
            deadline = time.monotonic() + 125
            while time.monotonic() < deadline and process.is_running():
                if (unreal_mcp.LOOPBACK, port, process.pid) in unreal_mcp._listeners(socket.AF_INET):
                    break
                time.sleep(.4)
            else:
                self.fail("porta MCP da fixture não apareceu\n" + process.tail_text()[-3000:])
            report = self._discover_through_studio(store, pid, rev, port, process, deadline)
            self.assertEqual(report["editor_run_id"], rid)
            self.assertIn("list_toolsets", report["tools"])
            self.assertTrue(any("gameplaytags" in name.replace("_", "").casefold() for name in report["toolsets"]), report)
            print(f"Unreal {engine['version']} CL {engine['changelist']}; editor {rid}; "
                  f"MCP {report['protocol']}; {len(report['tools'])} ferramentas, {len(report['toolsets'])} toolset(s)",
                  flush=True)
        finally:
            if process.is_running():
                editor_runs.cancel(store, pid, rid, {"confirm": True})
            deadline = time.monotonic() + 15
            while editor_runs.has_active(store, pid) and time.monotonic() < deadline:
                time.sleep(.1)
            self.assertFalse(editor_runs.has_active(store, pid))
            self.assertNotIn((unreal_mcp.LOOPBACK, port, process.pid), unreal_mcp._listeners(socket.AF_INET))


if __name__ == "__main__":
    unittest.main()
