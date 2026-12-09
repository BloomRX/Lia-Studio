"""Opt-in live smoke against an installed Unreal 5.9 editor and a disposable project."""
from http.server import ThreadingHTTPServer
import hashlib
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
from app.lia import editor_runs, planning, run_history, unreal_adapter, unreal_mcp, unreal_plugins, unreal_tag_authoring
from app.lia.storage import Storage


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_MCP_ROOT"),
                     "Unreal MCP opt-in via LIA_TEST_UNREAL_MCP_ROOT")
class LiveUnrealMCP(unittest.TestCase):
    def test_native_tag_authoring_copies_back_only_the_persisted_declaration(self):
        engine = unreal_adapter.read_install(os.environ["LIA_TEST_UNREAL_MCP_ROOT"])
        base = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-mcp-tags-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
        game = base / "worktree"
        target = game / unreal_tag_authoring.TAG_FILE
        target.parent.mkdir(parents=True)
        descriptor = game / "Game.uproject"
        descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        original = ((unreal_tag_authoring.SECTION + "\nImportTagsFromConfig=True\n").encode()
                    + b'+GameplayTagList=(Tag="Lia.Existing",DevComment="fixture")\n')
        target.write_bytes(original)
        store = Storage(base / "studio")
        pid = store.create_project("Native tag fixture")["id"]
        mid = planning.create_module(store, pid, {"name": "Gameplay"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Declarar Gameplay Tag"})["id"]
        record = {"id": "a" * 12, "cwd": str(game), "module_id": mid, "task_id": tid}
        with patch.object(unreal_adapter, "discover_installs", return_value=[engine]):
            result = unreal_tag_authoring.add_tag(store, pid, "Lia.Mcp.Native", lambda: (record, descriptor, target))
        self.assertEqual(result["status"], "applied")
        self.assertEqual(target.read_bytes(), original + b'+GameplayTagList=(Tag="Lia.Mcp.Native",DevComment="")\n')
        detail = run_history.run_detail(Storage(store.projects_dir), pid, result["run_id"])
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        self.assertEqual(list(store.project_path(pid).glob("mcp-tag-*")), [])
        print(f"AddTag via Editor oficial: {result['run_id']}; arquivo {detail['run']['result']['tag_write']['sha256_after']}",
              flush=True)

    def _request_through_studio(self, store, pid, route, data, process, deadline):
        from app import server
        with patch.object(server, "storage", store), ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as api:
            worker = threading.Thread(target=api.serve_forever, daemon=True)
            worker.start()
            endpoint = f"http://127.0.0.1:{api.server_address[1]}/api/projects/{pid}/unreal/mcp/{route}"
            request = Request(endpoint, data=json.dumps(data).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            try:
                while time.monotonic() < deadline and process.is_running():
                    try:
                        with urlopen(request, timeout=16) as response:
                            return json.load(response)
                    except HTTPError as exc:
                        with exc:
                            error = json.load(exc).get("error", "")
                        if error not in ("o editor Unreal ainda está ocupado; aguarde e consulte novamente",
                                         "não foi possível consultar o Unreal MCP da sessão vinculada"):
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
        disabled = ("Fab", "AllToolsets", "AIAssistant", "AndroidFileServer", "TcpMessaging", "UdpMessaging", "PluginToolset")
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
        tag_config = config_dir / "DefaultGameplayTags.ini"
        tag_config.write_text(
            "[/Script/GameplayTags.GameplayTagsSettings]\nImportTagsFromConfig=True\n"
            '+GameplayTagList=(Tag="LiaStudio.QA.One",DevComment="Fixture")\n'
            '+GameplayTagList=(Tag="LiaStudio.QA.Two",DevComment="Fixture")\n'
            '+GameplayTagList=(Tag="LiaStudio.Unrelated",DevComment="Fixture")\n', encoding="utf-8",
        )
        before = hashlib.sha256(tag_config.read_bytes()).hexdigest()
        store = Storage(root / "studio")
        pid = store.create_project("Unreal MCP smoke")["id"]
        mid = planning.create_module(store, pid, {"name": "Gameplay"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Conferir Gameplay Tags"})["id"]
        config = editor_runs.save_config(store, pid, "unreal", {
            "executable": str(Path(engine["root"]) / unreal_adapter.EDITOR_REL),
            "project_path": str(descriptor), "confirm": True,
        })
        rev = config["revision"]
        original_descriptor = descriptor.read_bytes()
        inventory = unreal_plugins.inventory(store, pid)
        request = {"binding_revision": rev, "inventory_revision": inventory["inventory_revision"],
                   "plugin_ids": ["PluginToolset"]}
        preview = unreal_plugins.plan(store, pid, request)
        self.assertTrue(preview["can_apply"], preview)
        applied = unreal_plugins.apply_plan(store, pid, {**request, "plan_revision": preview["plan_revision"], "confirm": True})
        self.assertEqual((store.project_path(pid) / applied["backup"]).read_bytes(), original_descriptor)
        self.assertEqual(hashlib.sha256(descriptor.read_bytes()).hexdigest(), applied["after_sha256"])
        post_inventory = {item["id"]: item for item in unreal_plugins.inventory(store, pid)["plugins"]}
        self.assertEqual(post_inventory["PluginToolset"]["editor"]["state"], "enabled")
        self.assertEqual(post_inventory["PluginToolset"]["shipping"]["state"], "excluded")
        print(f"PluginToolset aplicado pela prévia {applied['plan_revision']}; "
              f"SHA-256 antes {applied['before_sha256']}; depois {applied['after_sha256']}", flush=True)
        run = editor_runs.launch(store, pid, "unreal", {
            "revision": rev, "module_id": "", "task_id": "", "action": "editor", "confirm": True, "unattended": True,
        })
        self.assertEqual(run["status"], "running", run)
        rid, _, process = editor_runs.active_unreal_editor(store, pid, rev)
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline and process.is_running():
                if (unreal_mcp.LOOPBACK, port, process.pid) in unreal_mcp._listeners(socket.AF_INET):
                    break
                time.sleep(.4)
            else:
                log = game / "Saved" / "Logs" / "LiaMcpSmoke.log"
                if log.is_file():
                    with log.open("rb") as stream:
                        stream.seek(max(0, log.stat().st_size - 6000))
                        tail = stream.read(6000).decode(errors="replace")
                else:
                    tail = process.tail_text()[-3000:]
                self.fail("porta MCP da fixture não apareceu\n" + tail)
            payload = {"revision": rev, "port": port, "confirm": True}
            report = self._request_through_studio(store, pid, "discover", payload, process, deadline)
            self.assertEqual(report["editor_run_id"], rid)
            self.assertIn("list_toolsets", report["tools"])
            self.assertTrue(any("gameplaytags" in name.replace("_", "").casefold() for name in report["toolsets"]), report)
            print(f"Unreal {engine['version']} CL {engine['changelist']}; editor {rid}; "
                  f"MCP {report['protocol']}; {len(report['tools'])} ferramentas, {len(report['toolsets'])} toolset(s)",
                  flush=True)
            called = self._request_through_studio(store, pid, "tags", {
                **payload, "editor_run_id": rid, "module_id": mid, "task_id": tid, "parent_tag": "LiaStudio.QA",
            }, process, deadline)
            restarted = Storage(store.projects_dir)
            detail = run_history.run_detail(restarted, pid, called["id"])
            self.assertEqual(detail["run"]["kind"], "unreal-mcp-tags")
            self.assertEqual(detail["run"]["task_id"], tid)
            self.assertEqual(detail["run"]["result"]["tag_read"]["tags"], ["LiaStudio.QA.One", "LiaStudio.QA.Two"])
            self.assertEqual(detail["run"]["result"]["validation_status"], "not_run")
            self.assertEqual(detail["evidence"][0]["integrity"], "intact")
            self.assertEqual(hashlib.sha256(tag_config.read_bytes()).hexdigest(), before)
            review = run_history.add_review(restarted, pid, called["id"], {
                "reviewer": "Codex — verificação em fixture", "decision": "needs_review",
                "comment": "Leitura MCP conferida. Avaliação de gameplay pendente.",
            })
            self.assertEqual(run_history.run_detail(Storage(store.projects_dir), pid, called["id"])["reviews"], [review])
            self.assertEqual(planning.get_modules(restarted, pid)[0]["tasks"][0]["status"], "pendente")
            print(f"ListTags {called['id']}; 2 tags; evidência {detail['evidence'][0]['sha256']}; revisão {review['id']}", flush=True)
            self.assertIn(unreal_mcp.PLUGIN_TOOLSET, report["toolsets"])
            descriptor_before = descriptor.read_bytes()
            observed = self._request_through_studio(store, pid, "plugins", {
                **payload, "editor_run_id": rid, "module_id": mid, "task_id": tid,
            }, process, deadline)
            restored = run_history.run_detail(Storage(store.projects_dir), pid, observed["id"])
            observation = restored["run"]["result"]["plugin_observation"]
            self.assertEqual(restored["run"]["kind"], "unreal-mcp-plugins")
            self.assertEqual(restored["run"]["task_id"], tid)
            self.assertEqual(observation["editor_run_id"], rid)
            self.assertEqual(observation["count"], len(observation["enabled"]))
            self.assertIn("PluginToolset", observation["enabled"])
            self.assertNotIn("AllToolsets", observation["enabled"])
            self.assertEqual(restored["evidence"][0]["integrity"], "intact")
            self.assertEqual(restored["run"]["result"]["validation_status"], "not_run")
            self.assertEqual(descriptor.read_bytes(), descriptor_before)
            self.assertEqual(run_history.run_detail(Storage(store.projects_dir), pid, called["id"])["reviews"], [review])
            print(f"ListEnabledPlugins {observed['id']}; {observation['count']} plugins; "
                  f"evidência {restored['evidence'][0]['sha256']}; "
                  f"diferenças {[(key, len(values)) for key, values in observation['comparison'].items()]}", flush=True)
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
