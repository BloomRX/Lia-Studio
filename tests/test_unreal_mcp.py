"""Loopback MCP contract tests without starting an engine or a model."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import editor_runs, planning, run_history, unreal_adapter, unreal_mcp, unreal_tag_authoring
from app.lia.storage import Storage, StorageError


class UnrealMCPTest(unittest.TestCase):
    def setUp(self):
        self.process = SimpleNamespace(pid=os.getpid(), is_running=lambda: True)

    def test_write_retries_only_when_epic_explicitly_refused_dispatch(self):
        busy = "Not run: the Unreal Editor is running a slow task, which blocks editor tools. This call made no changes."
        modal = "Not run: the Unreal Editor is showing a modal dialog, which blocks editor tools. This call made no changes."
        for messages, error in (([busy, None], None), ([modal], unreal_mcp.EditorModal),
                                (["Not run: the Unreal Editor is running a slow task"], StorageError),
                                ([TimeoutError()], TimeoutError)):
            with self.subTest(messages=messages):
                session = Mock()
                def response(message):
                    if isinstance(message, Exception):
                        return message
                    return {"isError": bool(message), "content": [{"type": "text", "text": message or "ok"}]}
                session.request.side_effect = [response(msg) for msg in messages]
                waiting, authorize = Mock(), Mock()
                waiting.done.return_value = False
                @contextmanager
                def verified(*args):
                    yield "protocol", session
                with (patch.object(unreal_mcp, "verified_process_session", verified),
                      patch.object(unreal_tag_authoring, "_verify_add_contract") as verify,
                      patch.object(unreal_tag_authoring.time, "sleep")):
                    args = (Path("Fixture.uproject"), self.process, 4096, "Lia.A", authorize, waiting,
                            time.monotonic() + 5, lambda: False)
                    if error:
                        with self.assertRaises(error):
                            unreal_tag_authoring._declare_when_ready(*args)
                    else:
                        self.assertEqual(unreal_tag_authoring._declare_when_ready(*args), "protocol")
                    self.assertEqual(session.request.call_count, len(messages))
                    self.assertEqual(verify.call_count, len(messages))
                    self.assertEqual(authorize.call_count, len(messages))

    def test_cancellation_during_editor_startup_prevents_next_dispatch(self):
        waiting = Mock()
        waiting.done.return_value = False
        cancelled = threading.Event()
        with (patch.object(unreal_tag_authoring, "_declare_tag", side_effect=unreal_mcp.EditorStarting()) as dispatch,
              patch.object(unreal_tag_authoring.time, "sleep", side_effect=lambda _: cancelled.set())):
            with self.assertRaisesRegex(StorageError, "turno do worker encerrou"):
                unreal_tag_authoring._declare_when_ready(Path("Fixture.uproject"), self.process, 4096, "Lia.A", Mock(),
                                                         waiting, time.monotonic() + 5, cancelled.is_set)
            dispatch.assert_called_once()

    def test_tag_declaration_records_the_worktree_change_and_refuses_stale_bytes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, worktree = root / "source", root / "worktree"
        config = b"\xef\xbb\xbf" + (
            unreal_tag_authoring.SECTION + "\r\nImportTagsFromConfig=True\r\n; comentario\r\n"
            "[AnotherSection]\r\nKeep=True\r\n").encode()
        for folder in (source, worktree):
            file = folder / unreal_tag_authoring.TAG_FILE
            file.parent.mkdir(parents=True)
            file.write_bytes(config)
        descriptor = worktree / "Fixture.uproject"
        tags = worktree / unreal_tag_authoring.TAG_FILE
        store = Storage(root / "studio")
        pid = store.create_project("Tag fixture")["id"]
        mid = planning.create_module(store, pid, {"name": "Gameplay"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Tags autorizadas"})["id"]
        record = {"id": "c" * 12, "cwd": str(worktree), "module_id": mid, "task_id": tid}
        authorize = lambda: (record, descriptor, tags)
        with (patch.object(unreal_tag_authoring, "installation", return_value={"version": "5.9.0"}),
              patch.object(unreal_tag_authoring, "_native_add", return_value="2025-11-25") as engine):
            result = unreal_tag_authoring.add_tag(store, pid, "Lia.Test.Local", authorize)
            again = unreal_tag_authoring.add_tag(store, pid, "Lia.Test.Local", authorize)
            self.assertEqual(again, {"status": "already_present"})
            engine.assert_called_once()
            self.assertEqual(result["status"], "applied")
            changed = tags.read_bytes()
            self.assertEqual(changed.replace(b'+GameplayTagList=(Tag="Lia.Test.Local",DevComment="")\r\n', b""), config)
            detail = run_history.run_detail(Storage(store.projects_dir), pid, result["run_id"])
            self.assertEqual(detail["run"]["result"]["agent_run_id"], record["id"])
            self.assertEqual(detail["evidence"][0]["integrity"], "intact")

            def competing_edit(*args):
                tags.write_bytes(config)
                return "2025-11-25"

            engine.side_effect = competing_edit
            with self.assertRaisesRegex(StorageError, "mudou durante a operação"):
                unreal_tag_authoring.add_tag(store, pid, "Lia.Test.Second", authorize)
        self.assertEqual(tags.read_bytes(), config)
        self.assertEqual((source / unreal_tag_authoring.TAG_FILE).read_bytes(), config)

    def test_tag_declaration_refuses_disabled_import_and_unverified_tool_contract(self):
        config = (unreal_tag_authoring.SECTION + '\n+GameplayTagList=(Tag="Lia.Test.Blocked",DevComment="")'
                  "\nImportTagsFromConfig=False\n").encode()
        with self.assertRaisesRegex(StorageError, "desabilitado"):
            unreal_tag_authoring._insert_tag(config, "Lia.Test.Blocked")
        session = Mock()
        schema = {"name": unreal_tag_authoring.ADD_TOOL, "annotations": {"accessMode": "read"},
                  "inputSchema": {"type": "object", "additionalProperties": False,
                                  "properties": {key: {"type": "string"}
                                                 for key in ("tagName", "devComment", "tagSource")}}}
        session.request.return_value = {"tools": [schema]}
        with self.assertRaisesRegex(StorageError, "contrato de escrita"):
            unreal_tag_authoring._verify_add_contract(session)
        schema["annotations"]["accessMode"] = "write"
        unreal_tag_authoring._verify_add_contract(session)
        session.request.return_value["tools"].append({"name": "Unrelated"})
        with self.assertRaisesRegex(StorageError, "contrato de escrita"):
            unreal_tag_authoring._verify_add_contract(session)

    def test_client_readiness_records_divergence_without_credentials_or_writes(self):
        from app.lia import codex_transport
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        main, work, profile = root / "main", root / "work", root / "profile"
        for folder in (main, work):
            folder.mkdir()
            (folder / "Game.uproject").write_text('{"FileVersion":3}', encoding="utf-8")
        profile.mkdir()
        config = work / ".codex/config.toml"
        config.parent.mkdir()
        config.write_text('[mcp_servers.unreal-mcp]\nurl="http://127.0.0.1:7322/mcp"\n', encoding="utf-8")
        stamp = config.read_bytes()
        (work / ".mcp.json").write_text(json.dumps({"mcpServers": {"unreal-mcp": {"url": "http://127.0.0.1:7333/mcp",
                                                    "headers": {"X-Test": "private-fixture-text"}}}}), encoding="utf-8")
        report = unreal_mcp.project_readiness(work / "Game.uproject", None, source_descriptor=main / "Game.uproject")
        self.assertEqual(report["clients"]["claude"]["state"], "custom_configuration")
        self.assertEqual(report["clients"]["codex"]["port"], 7322)
        self.assertEqual(set(report["different_from_source"]), {".mcp.json", ".codex/config.toml"})
        self.assertNotIn("private-fixture-text", json.dumps(report))
        self.assertEqual(config.read_bytes(), stamp)
        self.assertEqual(codex_transport.check_local_config(main, work, profile), 7322)
        config.write_bytes(stamp + b"enabled=false\n")
        self.assertEqual(unreal_mcp._project_client(work, "codex")["state"], "disabled")
        self.assertEqual(codex_transport.check_local_config(main, work, profile), 7322)
        with patch.object(unreal_mcp, "tomllib", None):
            self.assertEqual(unreal_mcp._project_client(work, "codex")["state"], "toml_parser_unavailable")
        config.write_bytes(stamp)
        (work / ".codex/hooks.json").touch()
        with self.assertRaises(codex_transport.LocalConfigBlocked):
            codex_transport.check_local_config(main, work, profile)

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
        with (patch.object(unreal_mcp, "discover") as discover,
              patch.object(unreal_mcp, "read_tags") as read_tags,
              patch.object(unreal_mcp, "read_plugins") as read_plugins):
            self.assertEqual(server.api_projects(remote, "p", ["unreal", "mcp", "discover"], "POST", {}, {})[1], 403)
            self.assertEqual(server.api_projects(remote, "p", ["unreal", "mcp", "tags"], "POST", {}, {})[1], 403)
            self.assertEqual(server.api_projects(remote, "p", ["unreal", "mcp", "plugins"], "POST", {}, {})[1], 403)
            for path in (["unreal-mcp", "call"], ["unreal-mcp", "toolsets"], ["unreal-mcp", "describe"]):
                self.assertEqual(server.api_projects(remote, "p", path, "POST", {}, {})[1], 403)
                with self.assertRaisesRegex(StorageError, "autorização por ferramenta"):
                    server.api_projects(local, "p", path, "POST", {}, {})
            discover.assert_not_called()
            read_tags.assert_not_called()
            read_plugins.assert_not_called()

    def test_confirmed_editor_id_must_match_before_connecting(self):
        with (patch.object(unreal_mcp.editor_runs, "active_unreal_editor",
                           return_value=("112233aabbcc", "Fixture", self.process)),
              patch.object(unreal_mcp, "_DiscoverySession") as connection):
            with self.assertRaisesRegex(StorageError, "editor Unreal mudou"):
                with unreal_mcp._verified_session(None, "p", {
                    "revision": "selected", "port": 8000, "editor_run_id": "112233aabbdd",
                }):
                    self.fail("a sessão antiga não pode iniciar uma conexão")
            connection.assert_not_called()

    def test_plugin_tool_refuses_other_schema_and_other_tools(self):
        tool_id = f"{unreal_mcp.PLUGIN_TOOLSET}.{unreal_mcp.PLUGIN_TOOL}"
        input_schema = {"type": "object", "additionalProperties": False, "properties": {}}
        contract = {"name": tool_id, "inputSchema": input_schema,
                    "outputSchema": {"type": "object", "required": ["returnValue"],
                                     "properties": {"returnValue": {"type": "array", "items": {"type": "string"}}}},
                    "annotations": {"accessMode": "read", "readOnlyHint": True}}
        def advertised():
            return {"content": [{"type": "text", "text": json.dumps({"tools": {tool_id: contract}})}]}

        unreal_mcp._require_read_contract(advertised(), tool_id, {})
        for mismatch in ({"accessMode": "write", "readOnlyHint": True}, {"accessMode": "read", "readOnlyHint": False}):
            with patch.dict(contract, {"annotations": mismatch}):
                with self.assertRaisesRegex(StorageError, "contrato de leitura"):
                    unreal_mcp._require_read_contract(advertised(), tool_id, {})
        with patch.dict(input_schema, {"properties": {"command": {"type": "string"}}}):
            with self.assertRaisesRegex(StorageError, "contrato de leitura"):
                unreal_mcp._require_read_contract(advertised(), tool_id, {})

    @unittest.skipUnless(os.name == "nt", "vínculo Unreal de Windows")
    def test_plugin_observation_rejects_invalid_results_and_stale_snapshot(self):
        session = SimpleNamespace(process=self.process)
        rid = "aabbcc112233"
        config = {"project_path": "Fixture.uproject"}
        engine = {"version": "5.9.0"}
        snapshot = {"status": "available", "binding_revision": "stale", "project": {"mode": "fixture"},
                    "installation": engine, "inventory_revision": "digest", "plugins": []}
        payload = {"revision": "current"}

        @contextmanager
        def fake_session(*args):
            yield rid, "2025-11-25", session

        with (patch.object(unreal_mcp, "_read_context", return_value=(config, engine, "module", "task")),
              patch.object(unreal_mcp, "_verified_session", fake_session),
              patch.object(unreal_mcp, "_read_array") as read,
              patch.object(unreal_mcp.unreal_plugins, "inventory", return_value=snapshot) as inventory,
              patch.object(unreal_adapter, "record_mcp_observation") as record):
            for names in ([], ["OnlyOther"], ["PluginToolset", "plugintoolset"], ["PluginToolset", "../../../other"]):
                read.return_value = names
                with self.assertRaisesRegex(StorageError, "lista inválida"):
                    unreal_mcp.read_plugins(None, "p", payload)
            inventory.assert_not_called()
            read.return_value = ["PluginToolset"]
            with self.assertRaisesRegex(StorageError, "vínculo ou instalação mudou"):
                unreal_mcp.read_plugins(None, "p", payload)
            record.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "vínculo Unreal de Windows")
    def test_list_tags_requires_read_schema_and_holds_task_evidence(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = Storage(root / "studio")
        pid = store.create_project("Gameplay Tags")["id"]
        mid = planning.create_module(store, pid, {"name": "Gameplay"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Revisar tags"})["id"]
        descriptor = root / "Smoke.uproject"
        descriptor.write_text('{"FileVersion":3}')
        executable = root / unreal_adapter.EDITOR_REL
        executable.parent.mkdir(parents=True)
        executable.touch()
        selection = editor_runs.save_config(store, pid, "unreal", {
            "executable": str(executable), "project_path": str(descriptor), "confirm": True,
        })
        rid = "aabbcc112233"
        session = SimpleNamespace(process=self.process, request=Mock())
        tool_id = f"{unreal_mcp.TAG_TOOLSET}.{unreal_mcp.TAG_TOOL}"
        contract = {"name": tool_id,
                    "inputSchema": {"type": "object", "required": ["parentTag"], "additionalProperties": False,
                                    "properties": {"parentTag": {"type": "string"}}},
                    "outputSchema": {"type": "object", "required": ["returnValue"],
                                     "properties": {"returnValue": {"type": "array", "items": {"type": "string"}}}},
                    "annotations": {"accessMode": "write", "readOnlyHint": True}}
        payload = {"revision": selection["revision"], "port": 8000, "confirm": True,
                   "editor_run_id": rid, "module_id": mid, "task_id": tid, "parent_tag": "Smoke.QA"}

        @contextmanager
        def fake_session(*args):
            yield rid, "2025-11-25", session

        def tool_description():
            return {"content": [{"type": "text", "text": json.dumps({"tools": {tool_id: contract}})}]}

        with (patch.object(unreal_mcp, "_verified_session", fake_session),
              patch.object(editor_runs, "active_unreal_editor", return_value=(rid, "Smoke", self.process)),
              patch.object(unreal_adapter, "read_install", return_value={"version": "5.9.0", "verified": True})):
            with self.assertRaises(StorageError):
                unreal_mcp.read_tags(store, pid, {**payload, "tool_name": "AddTag"})
            with self.assertRaises(StorageError):
                unreal_mcp.read_tags(store, pid, {**payload, "task_id": ""})
            session.request.assert_not_called()
            session.request.return_value = tool_description()
            with self.assertRaisesRegex(StorageError, "contrato de leitura"):
                unreal_mcp.read_tags(store, pid, payload)
            self.assertEqual(session.request.call_count, 1)
            self.assertEqual(unreal_adapter.list_runs(store, pid), [])
            contract["annotations"]["accessMode"] = "read"
            session.request.reset_mock()
            session.request.side_effect = [tool_description(), {"structuredContent": {"returnValue": ["Smoke.QA.Verified"]}}]
            read = unreal_mcp.read_tags(store, pid, payload)
            self.assertEqual(session.request.call_args.args[1], {"name": "call_tool", "arguments": {
                "toolset_name": unreal_mcp.TAG_TOOLSET, "tool_name": "ListTags", "arguments": {"parentTag": "Smoke.QA"},
            }})
        detail = run_history.run_detail(Storage(store.projects_dir), pid, read["id"])
        self.assertEqual(detail["run"]["task_id"], tid)
        self.assertEqual(detail["run"]["result"]["validation_status"], "not_run")
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        Path(detail["evidence"][0]["path"]).write_bytes(b'{"changed":true}')
        self.assertEqual(run_history.run_detail(store, pid, read["id"])["evidence"][0]["integrity"], "changed")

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
                                       "projectName": "LiaFixture", "projectDirectory": str(Path.cwd()), "processId": expected_pid}}},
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
                with patch.object(unreal_mcp.editor_runs, "active_unreal_editor",
                                  return_value=("aabbcc112233", Path.cwd() / "LiaFixture.uproject", self.process)):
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
                for other in (Path.cwd() / "OutroProjeto.uproject", Path.cwd() / "worktree" / "LiaFixture.uproject"):
                    with patch.object(unreal_mcp.editor_runs, "active_unreal_editor",
                                      return_value=("aabbcc112233", other, self.process)):
                        with self.assertRaisesRegex(StorageError, "identidade"):
                            unreal_mcp.discover(None, "p", payload)
                        self.assertEqual([item[1] for item in calls], ["initialize", "close"])
                        calls.clear()
            finally:
                server.shutdown()
                worker.join(3)


if __name__ == "__main__":
    unittest.main()
