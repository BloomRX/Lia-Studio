"""Headless API and service discovery, using temporary stores and no providers."""
import http.client
from http.server import ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import select
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia import agent_accounts, agent_runtime, codex_transport, editor_runs, engine_process, headless, local_server, planning, resource_admission, run_history, sessions, unreal_adapter, windows_consent
from app.lia.storage import Storage, StorageError, storage_id
from app.lia import unreal_mcp, unreal_tag_authoring
import run
from test_agent_runtime import FakeProcess


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        if self._testMethodName != "test_headless_with_real_ubt_and_pie":
            self.enterContext(patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 8 * 1024**3, 8)))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-headless-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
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

    def coordinator(self):
        self.http.coordinator_only = True
        self.http.coordinator_mutation = threading.Lock()
        self.http.coordinator_stopping = False

    def request(self, method, path, body=None, *, authorization=None, forbidden=()):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=10)
        try:
            headers = {"Content-Type": "application/json"}
            if authorization is not None:
                headers["Authorization"] = authorization
            conn.request(method, path, json.dumps(body).encode() if body is not None else None,
                         headers)
            response = conn.getresponse()
            raw = response.read()
            for token in forbidden:
                self.assertFalse(token.encode() in raw or token in repr(response.getheaders()),
                                 "credencial na resposta HTTP")
            return response.status, json.loads(raw)
        finally:
            conn.close()

    def link(self, path):
        return self.request("POST", "/api/headless/projects", {"path": str(path)})

    def owner_credential(self):
        token = local_server.enroll_owner(self.store.projects_dir)
        self.http.owner_verifier = local_server.owner_verifier(self.store.projects_dir)
        self.assertFalse(token.encode() in (self.store.projects_dir / local_server.OWNER_VERIFIER).read_bytes(),
                         "credencial em texto claro no verificador")
        return f"Bearer {token}"

    def commit_fixture(self, message="fixture"):
        git = ["git", "-C", str(self.game)]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", message], check=True)
        return subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()

    def policy_fixture(self, *, coordinator=True):
        if coordinator:
            self.coordinator()
        credential = self.owner_credential()
        agents = {agent: str(self.root / f"{agent}.exe") for agent in ("codex", "claude")}
        names = ("Codex de edição", "Claude de revisão")
        for (agent, exe), name in zip(agents.items(), names):
            Path(exe).touch()
            aid = agent_accounts.create(self.store, {"name": name, "agent": agent})["id"]
            agent_accounts._remember_identity(self.store, aid, {"state": "connected", "_identity": "a" * 64})
            agent_accounts.update(self.store, aid, {"name": name, "enabled": True, "default": False, "subscription_only": True})
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value=agents))
        return credential, {"path": str(self.game), "accounts": list(names), "write_roots": ["Source"], "engine_actions": ["build", "test"]}

    def test_development_policy_installs_existing_contract_and_grant_with_one_confirmation(self):
        sentinel = "owner_credential_fixture_" + "x" * 18
        wrong = "z" * 43
        forbidden = (sentinel, wrong)
        stdout = self.enterContext(redirect_stdout(io.StringIO()))
        stderr = self.enterContext(redirect_stderr(io.StringIO()))
        with patch.object(local_server.secrets, "token_urlsafe", return_value=sentinel):
            owner, request = self.policy_fixture()
        self.commit_fixture()
        route = "/api/headless/development-policy"
        for auth in (None, f"Bearer {wrong}", f"Invalid {sentinel}"):
            code, error = self.request("POST", route, request, authorization=auth, forbidden=forbidden)
            self.assertEqual((code, error["validation"]["field"]), (403, "Authorization"))
        code, _ = self.request("POST", route, {}, authorization=owner, forbidden=forbidden)
        self.assertEqual(code, 400)
        code, preview = self.request("POST", route, request, authorization=owner, forbidden=forbidden)
        self.assertEqual(code, 200, preview)
        self.assertEqual(preview["state"], "preview")
        self.assertEqual(preview["additional_budget_usd"], 0)
        self.assertEqual(self.store.list_projects(), [])
        self.assertNotIn(".exe", json.dumps(preview))
        code, result = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]},
                                    authorization=owner, forbidden=forbidden)
        self.assertEqual(code, 200, result)
        pid = result["project_id"]
        authority = headless.approval_status(self.store, pid, result["authority_id"])
        self.assertEqual(authority["state"], "approved")
        self.assertEqual(authority["scope"]["write_roots"], ["Source"])
        self.assertEqual(authority["scope"]["agents"], ["claude", "codex"])
        self.assertEqual(authority["scope"]["engine_actions"], ["build", "test"])
        contract = agent_runtime.get_contract(self.store, pid)
        self.assertEqual({row["billing"] for row in contract["agents"].values()}, {"subscription"})
        self.assertEqual(len(authority["decisions"]), 1)
        delegate = f"/api/projects/{pid}/delegate"
        intent = {"request_id": "setup-fixture", "title": "Consulta fixture", "agent": "codex", "mode": "edit",
                  "instruction": "Faça a edição dentro da política."}
        with patch.object(agent_runtime, "run", return_value={"id": "fixture"}) as run_agent:
            code, blocked = self.request("POST", delegate, {**intent, "write_paths": ["Elsewhere.cpp"]})
            self.assertEqual(code, 409, blocked)
            code, result = self.request("POST", delegate, {**intent, "write_paths": ["Source/Game.cpp"]})
            self.assertEqual(code, 201, result)
            self.assertIn(run_agent.call_args.args[2]["account_id"], authority["scope"]["account_ids"])
            self.assertEqual(run_agent.call_args.kwargs["authority"]["id"], authority["id"])
            manual = {**intent, "agent": "claude", "request_id": "claude-manual", "unattended": True,
                      "write_paths": ["Source/Other.cpp"]}
            for _ in range(2):
                code, response = self.request("POST", delegate, manual)
                self.assertEqual((code, response["blocker"]["code"]), (409, "interactive_client_required"), response)
            self.assertEqual(run_agent.call_count, 1)
            matching = [task for module in planning.get_modules(Storage(self.store.projects_dir), pid)
                        for task in module["tasks"] if task.get("operational_request", {}).get("id") == "claude-manual"]
            self.assertEqual(len(matching), 1)
            with patch.object(agent_runtime, "run", return_value={"id": "d" * 12, "handoff": "fixture"}) as launch:
                code, resumed = self.request("POST", delegate, {**manual, "unattended": False})
                self.assertEqual(code, 201, resumed)
                self.assertEqual(resumed["task_id"], matching[0]["id"])
                launch.assert_called_once()
        output = stdout.getvalue() + stderr.getvalue()
        self.assertFalse(any(token in output for token in forbidden), "credencial nos logs do serviço")
        for path in self.root.rglob("*"):
            for token in forbidden:
                self.assertFalse(token in str(path.relative_to(self.root)), "credencial em nome de arquivo")
            if path.is_file():
                data = path.read_bytes()
                self.assertFalse(any(token.encode() in data for token in forbidden), f"credencial em {path.name}")

    def test_development_policy_conflicts_on_stale_review_and_preserves_existing_contract(self):
        owner, request = self.policy_fixture(coordinator=False)
        route = "/api/headless/development-policy"
        code, preview = self.request("POST", route, request, authorization=owner)
        self.assertEqual(code, 200, preview)
        self.descriptor.write_text('{"FileVersion":3,"Description":"fixture mudou"}', encoding="utf-8")
        code, blocked = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
        self.assertEqual(code, 409, blocked)
        self.assertEqual(self.store.list_projects(), [])
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        saved = agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(self.root / "codex.exe"), "max_budget_usd": .08, "timeout_s": 52, "billing": "subscription",
            "model": "fixture-model"}}, "edit_roots": [str(self.game)], "read_roots": [], "parallel_edits": False, "confirm": True})
        code, mismatch = self.request("POST", route, request, authorization=owner)
        self.assertEqual(code, 409, mismatch)
        request["accounts"].pop()
        code, preview = self.request("POST", route, request, authorization=owner)
        self.assertEqual(code, 200, preview)
        code, result = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["project_id"], pid)
        self.assertEqual(agent_runtime.get_contract(self.store, pid), saved)

    def test_development_policy_recovers_interrupted_bootstrap_without_enabling_partial_permissions(self):
        owner, request = self.policy_fixture()
        route = "/api/headless/development-policy"
        _, preview = self.request("POST", route, request, authorization=owner)
        persist = self.store.write_history

        def interrupt(pid, name, data):
            if name == agent_runtime.CONFIG:
                raise OSError("fixture interrupted")
            return persist(pid, name, data)

        with patch.object(self.store, "write_history", side_effect=interrupt):
            code, response = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
        self.assertEqual(code, 500, response)
        entry, = self.store.list_projects()
        pid = entry["id"]
        self.assertFalse(agent_runtime.get_contract(self.store, pid)["enabled"])
        history = headless.approval_status(self.store, pid)["requests"]
        grant, = history
        self.assertFalse(grant["contract_matches"])
        _, preview = self.request("POST", route, request, authorization=owner)
        code, result = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
        self.assertEqual(code, 200, result)
        self.assertEqual((pid, grant["id"]), (result["project_id"], result["authority_id"]))
        self.assertEqual(len(headless.approval_status(self.store, pid)["requests"]), 1)
        self.assertTrue(headless.approval_status(self.store, pid, grant["id"])["contract_matches"])

    def test_owner_cli_applies_policy_through_the_running_coordinator(self):
        owner, request = self.policy_fixture()
        self.http.owner_channel = "available"
        self.enterContext(local_server.claim(self.store.projects_dir, self.http.server_address))

        class Terminal(io.StringIO):
            def isatty(self):
                return True

        cmd = ["run.py", "--development-policy", str(self.game), "--port", str(self.http.server_port),
               "--account", request["accounts"][0], "--write-root", "Source", "--engine-action", "build"]
        token = owner.removeprefix("Bearer ")
        with (patch.object(run, "default_projects_dir", return_value=self.store.projects_dir),
              patch.object(sys, "argv", cmd), patch.object(sys, "stdin", Terminal()),
              patch.object(run.getpass, "getpass", return_value=token), patch("builtins.input", return_value="APLICAR"),
              redirect_stdout(Terminal()) as output, patch.object(run, "ensure") as launch):
            self.assertEqual(run.main(), 0)
        launch.assert_not_called()
        self.assertNotIn(token, output.getvalue())
        entry, = self.store.list_projects()
        self.assertTrue(agent_runtime.get_contract(self.store, entry["id"])["enabled"])
        grant, = headless.approval_status(self.store, entry["id"])["requests"]
        self.assertTrue(grant["contract_matches"])
        self.assertEqual(grant["scope"]["engine_actions"], ["build"])

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_development_policy_applies_to_reads_legacy_launches_and_revocation(self):
        owner, request = self.policy_fixture(coordinator=False)
        self.commit_fixture()
        policy_route = "/api/headless/development-policy"
        _, preview = self.request("POST", policy_route, request, authorization=owner)
        code, applied = self.request("POST", policy_route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
        self.assertEqual(code, 200, applied)
        pid = applied["project_id"]
        base = f"/api/projects/{pid}"
        outside = agent_accounts.create(self.store, {"name": "Outra conta", "agent": "codex"})["id"]
        for method, route in (("POST", "/unreal/run"), ("POST", "/unreal/plugins/apply"), ("PUT", "/agent-runtime")):
            code, denied = self.request(method, base + route, {"confirm": True})
            self.assertEqual((code, denied["validation"]["field"]), (403, "Authorization"))
        result = {"type": "thread.started", "thread_id": "fixture-readable-session"}
        with (patch.object(agent_accounts, "probe", return_value={"state": "connected", "_identity": "a" * 64,
                                                                   "limits": [{"used_percent": 15}]}),
              patch.object(engine_process, "start", return_value=FakeProcess(stdout=json.dumps(result))) as start):
            code, denied = self.request("POST", base + "/agent-runs", {"mode": "read_only", "agent": "codex",
                "module_id": "a" * 12, "task_id": "b" * 12, "prompt": "legado", "workspace": str(self.game),
                "confirm": True, "revision": agent_runtime.get_contract(self.store, pid)["revision"]})
            self.assertEqual((code, denied["blocker"]["code"]), (409, "development_policy_required"))
            task = {"request_id": "reading-fixture", "title": "Leitura autorizada", "agent": "codex", "mode": "read_only",
                    "instruction": "Leia a especificação."}
            code, blocked = self.request("POST", base + "/delegate", {**task, "account_id": outside})
            self.assertEqual(code, 409, blocked)
            code, admitted = self.request("POST", base + "/delegate", task)
            self.assertEqual(code, 201, admitted)
            for _ in range(100):
                run_record = agent_runtime.get_run(self.store, pid, admitted["run_id"])
                if run_record["finished_at"]:
                    break
                time.sleep(.05)
            self.assertTrue(run_record["finished_at"])
            self.assertEqual(run_record["execution_policy"]["authority_id"], applied["authority_id"])
            self.assertEqual(run_record["execution_policy"]["engine_actions"], [])
            _, preview = self.request("POST", policy_route, request, authorization=owner)
            code, _ = self.request("PUT", f"{base}/approvals/{applied['authority_id']}", {"decision": "revoke"}, authorization=owner)
            self.assertEqual(code, 200)
            code, stale = self.request("POST", policy_route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
            self.assertEqual(code, 409, stale)
            code, blocked = self.request("POST", base + "/delegate", {**task, "request_id": "revoked-fixture"})
            self.assertEqual(code, 409, blocked)
            code, blocked = self.request("POST", f"{base}/agent-runs/{run_record['id']}/continue", {"instruction": "Continue a leitura."})
            self.assertEqual(code, 409, blocked)
            start.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_editor_read_rechecks_owner_authority_in_active_run(self):
        owner, body = self.policy_fixture()
        body["engine_actions"] = ["mcp_read"]
        self.commit_fixture()
        policy_route = "/api/headless/development-policy"
        code, preview = self.request("POST", policy_route, body, authorization=owner)
        self.assertEqual(code, 200, preview)
        code, applied = self.request("POST", policy_route, {**body, "confirm": True, "revision": preview["revision"]},
                                     authorization=owner)
        self.assertEqual(code, 200, applied)
        pid, scope = applied["project_id"], applied["authority_id"]
        base = f"/api/projects/{pid}"
        stopped = threading.Event()
        fake = FakeProcess(stdout='{"type":"turn.completed"}')
        wait = fake.wait

        def finish(timeout=None):
            stopped.wait(10)
            return wait(timeout)

        fake.wait = finish
        intent = {"request_id": "scoped-editor", "title": "Consultar o Editor", "agent": "codex", "mode": "read_only",
                  "instruction": "Consulte as tags do projeto."}
        auth = {"state": "connected", "_identity": "a" * 64, "limits": [{"used_percent": 15}]}
        try:
            with (patch.object(agent_accounts, "probe", return_value=auth),
                  patch.object(engine_process, "start", return_value=fake)):
                code, run = self.request("POST", base + "/delegate", intent)
            self.assertEqual(code, 201, run)
            route = f"{base}/agent-runs/{run['run_id']}/editor"
            endpoint = {"revision": "editor-rev", "editor_run_id": "b" * 12, "port": 8000, "confirm": True}
            with (patch.object(unreal_mcp, "bound_endpoint", return_value=endpoint) as launch,
                  patch.object(unreal_mcp, "verified_reads", return_value=["list_tags"]) as verify):
                code, result = self.request("POST", route, {"operation": "discover"})
                self.assertEqual((code, result["operations"]), (200, ["list_tags"]))
                self.assertEqual(launch.call_args.args[2], self.descriptor)
                self.assertEqual(self.request("POST", route, {"operation": "tools/call"})[0], 400)
                verify.side_effect = lambda *_: (
                    headless.decide_approval(self.store, pid, scope, {"decision": "revoke"}) and ["list_tags"])
                code, refused = self.request("POST", route, {"operation": "discover"})
                self.assertEqual(code, 409, refused)
                code, refused = self.request("POST", route, {"operation": "discover"})
                self.assertEqual(code, 409, refused)
                self.assertEqual(verify.call_count, 2)
        finally:
            stopped.set()
            if "run_id" in run:
                for _ in range(60):
                    if agent_runtime.get_run(self.store, pid, run["run_id"])["finished_at"]:
                        break
                    time.sleep(.05)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_editor_tag_write_uses_the_granted_worktree_and_rechecks_revocation(self):
        owner, body = self.policy_fixture()
        body.update(engine_actions=["mcp_add_tag"], write_roots=["Config"])
        config = self.game / unreal_tag_authoring.TAG_FILE
        config.parent.mkdir()
        original = (unreal_tag_authoring.SECTION + "\nImportTagsFromConfig=True\n").encode()
        config.write_bytes(original)
        (self.game / ".gitattributes").write_text("*.ini text eol=lf\n", encoding="utf-8")
        self.commit_fixture()
        policy_route = "/api/headless/development-policy"
        code, preview = self.request("POST", policy_route, body, authorization=owner)
        self.assertEqual(code, 200, preview)
        code, applied = self.request("POST", policy_route, {**body, "confirm": True, "revision": preview["revision"]},
                                     authorization=owner)
        self.assertEqual(code, 200, applied)
        pid, scope = applied["project_id"], applied["authority_id"]
        replies, tools = [], []
        auth = {"state": "connected", "_identity": "a" * 64, "limits": [{"used_percent": 15}]}

        def native_add(_, engine, tag, authorize, is_cancelled):
            if tag.endswith(".Revoked"):
                headless.decide_approval(self.store, pid, scope, {"decision": "revoke"})
            return "2025-11-25"

        def start(*args, dynamic_tools, tool_handler, **kwargs):
            tools.extend(tool["name"] for tool in dynamic_tools)
            fake = FakeProcess(stdout='{"type":"turn.completed"}')
            wait = fake.wait

            def finish(timeout=None):
                for tag in ("Lia.Tag.Allowed", "Lia.Tag.Allowed", "Lia.Tag.Revoked"):
                    replies.append(tool_handler("lia_unreal_add_tag", {"tag": tag}, lambda: False))
                return wait(timeout)

            fake.wait = finish
            return fake

        request = {"request_id": "mcp-tag-fixture", "title": "Declarar Gameplay Tag", "mode": "edit",
                   "agent": "codex", "transport": "app_server", "write_paths": [unreal_tag_authoring.TAG_FILE.as_posix()],
                   "instruction": "Declare a tag autorizada."}
        with (patch.object(agent_accounts, "probe", return_value=auth),
              patch.object(codex_transport, "start", side_effect=start),
              patch.object(unreal_tag_authoring, "installation", return_value={"version": "5.9.0"}),
              patch.object(unreal_tag_authoring, "_native_add", side_effect=native_add) as native):
            base = f"/api/projects/{pid}"
            code, run = self.request("POST", base + "/delegate", request)
            self.assertEqual(code, 201, run)
            route = f"{base}/agent-runs/{run['run_id']}/editor"
            self.assertEqual(self.request("POST", route, {"operation": "add_tag", "tag": "Lia.Tag.Direct"})[0], 400)
            for _ in range(160):
                run_record = agent_runtime.get_run(self.store, pid, run["run_id"])
                if run_record["finished_at"]:
                    break
                time.sleep(.05)
            self.assertEqual(run_record["status"], "completed")
            self.assertEqual(native.call_count, 2)
        self.assertEqual(tools, ["lia_unreal_add_tag"])
        self.assertEqual(replies[0]["status"], "applied")
        self.assertEqual(replies[1], {"ok": True, "status": "already_present"})
        self.assertFalse(replies[2]["ok"])
        self.assertEqual(config.read_bytes(), original)
        edited = Path(run_record["cwd"]) / unreal_tag_authoring.TAG_FILE
        self.assertEqual(edited.read_bytes(), original + b'+GameplayTagList=(Tag="Lia.Tag.Allowed",DevComment="")\n')
        link, = run_record["result"]["unreal_runs"]
        self.assertEqual((link["unreal_run_id"], link["action"]), (replies[0]["run_id"], "mcp-add-tag"))
        self.assertEqual(run_record["result"]["diff"]["files"], [unreal_tag_authoring.TAG_FILE.as_posix()])

    def test_development_policy_rejects_a_git_root_containing_the_studio_store(self):
        owner, request = self.policy_fixture()
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        siblings = self.root / "another-game"
        siblings.mkdir()
        (siblings / "Fixture.uproject").write_bytes(self.descriptor.read_bytes())
        code, response = self.request("POST", "/api/headless/development-policy", {**request, "path": str(siblings)}, authorization=owner)
        self.assertEqual(code, 400, response)
        self.assertIn("raiz Git e o armazenamento", response["error"])
        self.assertEqual(self.store.list_projects(), [])

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_read_session_created_before_policy_resumes_with_the_same_authorized_account(self):
        owner, request = self.policy_fixture()
        self.commit_fixture()
        request["accounts"] = request["accounts"][:1]
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(self.root / "codex.exe"), "max_budget_usd": .05, "timeout_s": 20, "billing": "subscription",
            "model": ""}}, "edit_roots": [str(self.game)], "read_roots": [], "confirm": True})
        aid, _ = agent_accounts.policy_accounts(self.store, request["accounts"])[0]
        base = f"/api/projects/{pid}"
        stream = json.dumps({"type": "thread.started", "thread_id": "pre-policy-read"})

        def finished(rid):
            for _ in range(100):
                run_record = agent_runtime.get_run(self.store, pid, rid)
                if run_record["finished_at"]:
                    return run_record
                time.sleep(.05)
            self.fail("o processo controlado não concluiu")

        with (patch.object(agent_accounts, "probe", return_value={"state": "connected", "_identity": "a" * 64,
                                                                   "limits": [{"used_percent": 15}]}),
              patch.object(engine_process, "start", side_effect=lambda *_a, **_k: FakeProcess(stdout=stream)) as start):
            code, result = self.request("POST", base + "/delegate", {"request_id": "legacy-policy-read",
                "title": "Leitura prévia", "agent": "codex", "mode": "read_only", "instruction": "Leia a especificação.",
                "account_id": aid})
            self.assertEqual(code, 201, result)
            previous = finished(result["run_id"])
            self.assertNotIn("authority_id", previous["execution_policy"])
            route = "/api/headless/development-policy"
            _, preview = self.request("POST", route, request, authorization=owner)
            code, applied = self.request("POST", route, {**request, "confirm": True, "revision": preview["revision"]}, authorization=owner)
            self.assertEqual(code, 200, applied)
            resume = f"{base}/agent-runs/{previous['id']}/continue"
            code, response = self.request("POST", resume, {"instruction": "Continue."})
            self.assertEqual(code, 201, response)
            resumed = finished(response["run_id"])
            self.assertEqual(resumed["resume_of"], previous["id"])
            self.assertEqual(resumed["account"], previous["account"])
            self.assertEqual(resumed["execution_policy"]["authority_id"], applied["authority_id"])
            self.assertIn("pre-policy-read", start.call_args.args[0])
            self.assertEqual(agent_runtime.get_run(self.store, pid, previous["id"]), previous)
            code, _ = self.request("PUT", f"{base}/approvals/{applied['authority_id']}", {"decision": "revoke"}, authorization=owner)
            self.assertEqual(code, 200)
            self.assertEqual(self.request("POST", resume, {"instruction": "Continue."})[0], 409)
            self.assertEqual(start.call_count, 2)

    def test_health_exposes_started_revision_in_coordinator_mode_after_checkout_changes(self):
        self.coordinator()
        at_start = self.commit_fixture()
        self.http.running_revision = local_server.source_revision(self.game)
        self.descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.8"}', encoding="utf-8")
        updated = self.commit_fixture("update")
        self.assertNotEqual(updated, at_start)
        self.assertEqual(local_server.source_revision(self.game)["revision"], updated)
        status, health = self.request("GET", "/api/health")
        self.assertEqual((status, health["revision"], health["revision_dirty"]), (200, at_start, False))

    def test_owner_can_set_parallel_edits_with_stale_revision_protection_and_validation(self):
        auth = self.owner_credential()
        _, linked = self.link(self.game)
        base = f"/api/projects/{linked['project_id']}"
        old = self.request("GET", base + "/capabilities")[1]["runtime_revision"]
        endpoint = base + "/agent-runtime/parallel-edits"
        self.coordinator()
        update = {"parallel_edits": False, "revision": old}
        for credential in (None, "Bearer " + "z" * 43):
            status, error = self.request("PUT", endpoint, update, authorization=credential)
            self.assertEqual((status, error["validation"]["field"]), (403, "Authorization"))
        invalid, error = self.request("PUT", endpoint, {**update, "revision": "private-string"}, authorization=auth)
        self.assertEqual((invalid, error["validation"]["field"]), (400, "revision"))
        self.assertNotIn("private-string", json.dumps(error))
        status, serial = self.request("PUT", endpoint, update, authorization=auth)
        self.assertEqual((status, serial["parallel_edits"]), (200, False))
        invalid, stale = self.request("PUT", endpoint, {**update, "parallel_edits": True}, authorization=auth)
        self.assertEqual((invalid, stale["validation"]["field"]), (409, "revision"))
        self.assertEqual(self.request("PUT", base + "/agent-runtime", {}, authorization=auth)[0], 403)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            code, caps = self.request("GET", base + "/capabilities")
            self.assertEqual((code, caps["parallel_edits"], caps["parallelism_per_project"]), (200, False, 1))
            self.assertEqual(caps["runtime_revision"], serial["revision"])

    @unittest.skipUnless(os.name == "nt", "Redefinição exige Windows Hello")
    def test_owner_reset_requires_interaction_windows_verification_and_idle_storage(self):
        self.owner_credential()
        root = self.store.projects_dir
        path = root / local_server.OWNER_VERIFIER
        before = path.read_bytes()
        env = dict(os.environ, LIA_PROJECTS_DIR=str(root))
        blocked = subprocess.run([sys.executable, str(Path(run.__file__).resolve()), "--reset-owner"],
                                 input="REDEFINIR CREDENCIAL\n", text=True, capture_output=True, env=env, timeout=15)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("terminal privado", blocked.stderr)
        self.assertEqual(path.read_bytes(), before)
        with patch.object(windows_consent, "verify_at_desktop", side_effect=StorageError("Windows Hello recusado")) as verify:
            with local_server.claim(root, ("127.0.0.1", 8080)):
                with self.assertRaisesRegex(StorageError, "Studio ativo"):
                    local_server.reset_owner(root, confirm=lambda: self.fail("fez confirmação com serviço ativo"))
            with self.assertRaisesRegex(StorageError, "cancelada"):
                local_server.reset_owner(root, confirm=lambda: False)
            verify.assert_not_called()
            with self.assertRaisesRegex(StorageError, "Windows Hello recusado"):
                local_server.reset_owner(root, confirm=lambda: True)
            verify.assert_called_once()
        self.assertEqual(path.read_bytes(), before)
        with (patch.object(windows_consent, "verify_at_desktop"),
              patch.object(local_server.os, "replace", side_effect=OSError("falha da fixture"))):
            with self.assertRaisesRegex(OSError, "falha da fixture"):
                local_server.reset_owner(root, confirm=lambda: True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(root.glob(".lia-owner-*")), [path])

    @unittest.skipUnless(os.name == "nt", "Redefinição exige Windows Hello")
    def test_owner_reset_rotates_verifier_and_suspends_grants_without_rewriting_history(self):
        old_auth = self.owner_credential()
        self.coordinator()
        self.commit_fixture()
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        url = f"/api/projects/{pid}"
        exe = self.root / "codex.exe"
        exe.touch()
        config = agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(exe), "max_budget_usd": .05, "timeout_s": 20, "billing": "local_model", "model": ""}},
            "edit_roots": [str(self.game)], "read_roots": [], "confirm": True})
        fixture_account = agent_accounts.create(self.store, {"agent": "codex", "name": "Conta da fixture"})
        module = planning.create_module(self.store, pid, {"name": "Módulo da fixture"})
        task = planning.create_task(self.store, pid, module["id"], {"name": "Tarefa da fixture"})
        now = "2026-12-07T12:00:00+00:00"
        session = sessions.record_simulated(self.store, pid, module["id"], task["id"], "mvp", now)
        evidence = self.store.project_path(pid) / "fixture-evidence.log"
        evidence.write_bytes(b"evidencia original")
        scope = {"action": "development_scope", "scope": {"agents": ["codex"], "account_ids": [],
                 "write_roots": ["Source"], "engine_actions": []}, "revision": config["revision"]}
        status, grant = self.request("POST", url + "/approvals", scope, authorization=old_auth)
        self.assertEqual(status, 201, grant)
        pending_id, approved_id = "b" * 12, "c" * 12
        pending = {"id": pending_id, "action": "technical_review", "run_id": "a" * 12,
                   "diff_sha256": "d" * 64, "write_paths": ["Source/B.cpp"], "state": "pending",
                   "requested_at": now, "decisions": []}
        event = {"decision": "approve", "actor": "owner", "recorded_at": now}
        self.store.write_history(pid, headless.APPROVALS, {grant["id"]: grant, pending_id: pending,
                                 approved_id: {**pending, "id": approved_id, "state": "approved", "decisions": [event]}})
        root = self.store.projects_dir
        excluded = {root / local_server.OWNER_VERIFIER, root / local_server.LOCK_NAME}

        def protected_files():
            return {file: file.read_bytes() for file in root.rglob("*") if file.is_file() and file not in excluded}

        before = protected_files()
        with patch.object(windows_consent, "verify_at_desktop") as verify:
            token = local_server.reset_owner(root, confirm=lambda: True)
            verify.assert_called_once()
        self.assertEqual(protected_files(), before)
        new_auth = f"Bearer {token}"
        self.assertNotIn(token.encode("ascii"), (root / local_server.OWNER_VERIFIER).read_bytes())
        self.http.owner_verifier = local_server.owner_verifier(root)  # New server startup, with the same data.
        with patch.object(server, "storage", Storage(root)):
            self.assertEqual(sessions.list_sessions(server.storage, pid), [session])
            self.assertEqual(agent_accounts.get_selection(server.storage, fixture_account["id"], "codex")["name"], "Conta da fixture")
            for record_id, state in ((grant["id"], "approved"), (pending_id, "pending"), (approved_id, "approved")):
                status, stale = self.request("GET", f"{url}/approvals/{record_id}")
                self.assertEqual((status, stale["state"], stale["recorded_state"]), (200, "stale", state))
            self.assertEqual(self.request("PUT", f"{url}/approvals/{pending_id}", {"decision": "approve"}, authorization=new_auth)[0], 409)
            self.assertEqual(self.request("POST", url + "/approvals", scope, authorization=old_auth)[0], 403)
            status, blocked = self.request("POST", url + "/delegate", {"request_id": "old-grant-fixture", "title": "Editar fixture",
                "agent": "codex", "mode": "edit", "instruction": "Edição", "authority_id": grant["id"], "write_paths": ["Source/A.cpp"]})
            self.assertEqual((status, blocked["blocker"]["code"]), (409, "development_authority_required"))
            created, fresh = self.request("POST", url + "/approvals", scope, authorization=new_auth)
            self.assertEqual(created, 201, fresh)
            self.assertNotEqual(fresh["id"], grant["id"])
            self.assertEqual(self.request("GET", f"{url}/approvals/{fresh['id']}")[1]["state"], "approved")
            self.assertEqual(server.storage.read_structured(pid, headless.APPROVALS)[approved_id]["decisions"], [event])

        with patch.object(windows_consent, "verify_at_desktop"):
            next_token = local_server.reset_owner(root, confirm=lambda: True)
        verifier = local_server.owner_verifier(root)
        self.assertFalse(local_server.owner_authorized(new_auth, verifier))
        self.assertTrue(local_server.owner_authorized(f"Bearer {next_token}", verifier))
        self.assertEqual(self.request("GET", f"{url}/approvals/{fresh['id']}")[1]["state"], "stale")

    def test_api_validation_identifies_fields_without_echoing_values(self):
        _, linked = self.link(self.game)
        base = f"/api/projects/{linked['project_id']}"
        secret = "private-fixture-value"

        def check(method, route, body, field):
            status, error = self.request(method, base + route, body)
            self.assertEqual(status, 400, error)
            self.assertEqual(error["validation"]["field"], field)
            self.assertTrue(all(error["validation"][key] for key in ("reason", "expected", "action")))
            self.assertNotIn(secret, json.dumps(error))

        cfg = {"enabled": True, "agents": {"codex": {"executable": "codex.exe", "max_budget_usd": 0.5,
               "timeout_s": secret, "billing": "subscription", "model": ""}},
               "read_roots": [], "edit_roots": [], "confirm": True}
        check("PUT", "/agent-runtime", cfg, "agents.codex.timeout_s")
        cfg["agents"]["codex"].update(timeout_s=30, max_budget_usd=secret)
        check("PUT", "/agent-runtime", cfg, "agents.codex.max_budget_usd")
        req = {"request_id": "fixture-invalid", "title": "Validação de payload", "instruction": "validar",
               "agent": "codex", "mode": "read_only"}
        self.coordinator()
        check("POST", "/delegate", {**req, "budget": {"maxCalls": secret}}, "budget.maxCalls")
        check("POST", "/delegate", {**req, "account_id": secret}, "account_id")
        blocked, error = self.request("PUT", base + "/agent-runtime", cfg)
        self.assertEqual((blocked, error["validation"]["field"]), (403, "permissions"))

    def test_coordinator_delivers_403_after_draining_a_denied_request(self):
        self.coordinator()
        with socket.create_connection(self.http.server_address, timeout=10) as conn:
            payload = b'{"unused":"' + b'x' * 512 * 1024 + b'"}'
            path = "/api/projects/" + "a" * 12 + "/agent-runtime"
            headers = (f"PUT {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                       f"Content-Length: {len(payload)}\r\n\r\n").encode("ascii")
            conn.sendall(headers + payload[:128])
            self.assertFalse(select.select([conn], [], [], .3)[0], "o servidor respondeu antes do corpo completo")
            conn.sendall(payload[128:])
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                self.assertEqual(response.status, 403)
                self.assertEqual(json.load(response)["blocker"]["code"], "owner_action_required")

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_development_authority_covers_two_edits_validation_correction_and_reconciliation(self):
        owner = self.owner_credential()
        self.coordinator()
        (self.game / ".gitignore").write_text("/Saved/\n", encoding="utf-8")
        (self.game / "Source").mkdir()
        (self.game / "Source" / "FixtureEditor.Target.cs").write_text("// fixture", encoding="utf-8")
        spec = "Requisito versionado\n" * 1000 + "Último requisito da fixture.\n"
        (self.game / "Spec.md").write_text(spec, encoding="utf-8")
        original = self.commit_fixture()
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        fake = self.root / "codex.exe"
        fake.touch()
        config = agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(fake), "max_budget_usd": .05, "timeout_s": 20, "billing": "local_model", "model": ""}},
            "edit_roots": [str(self.game)], "read_roots": [], "confirm": True})

        def ok(method, route, body=None, status=200, *, auth=None):
            code, response = self.request(method, base + route, body, authorization=auth)
            self.assertEqual(code, status, response)
            return response

        grant = {"action": "development_scope", "revision": config["revision"], "scope": {
            "agents": ["codex"], "account_ids": [], "write_roots": ["Source"], "engine_actions": ["build", "test"]}}
        ok("POST", "/approvals", grant, 403)
        authority = ok("POST", "/approvals", grant, 201, auth=owner)
        self.assertEqual(len(authority["decisions"]), 1)
        aid = authority["id"]
        delegate = {"title": "Edição autorizada", "agent": "codex", "mode": "edit", "authority_id": aid,
                    "specs": [{"path": "Spec.md", "revision": original}]}
        denied = ok("POST", "/delegate", {**delegate, "request_id": "outside-scope", "write_paths": ["Spec.md"]}, 409)
        self.assertEqual(denied["blocker"]["code"], "development_scope_denied")
        self.assertEqual(planning.get_modules(self.store, pid), [])
        self.assertEqual(ok("POST", "/delegate", {**delegate, "request_id": "missing-scope", "authority_id": None,
                                                   "write_paths": ["Source/A.cpp"]}, 409)["blocker"]["code"],
                         "development_authority_required")

        engine = {"root": str(self.root / "UE"), "label": "5.9", "version": "5.9.0", "changelist": 1, "verified": True}
        launches = []

        def start(argv, cwd, env):
            if argv[0] == str(fake):
                prompt = argv[-1]
                self.assertIn(f"Spec.md @ {original}", prompt)
                self.assertNotIn("Último requisito", prompt)
                self.assertNotIn(owner, prompt)
                self.assertNotIn(owner, env.values())
                self.assertEqual((cwd / "Spec.md").read_text(encoding="utf-8"), spec)
                name = "A" if "Source/A.cpp" in prompt else "B"
                content = "// corrigido\n" if "correção" in prompt else "// entrega\n"
                (cwd / "Source" / f"{name}.cpp").write_text(content, encoding="utf-8")
                requests = [{"action": "build", "target": "FixtureEditor"}, {"action": "test", "test_filter": "Fixture.PIE"}]
                (cwd / agent_runtime.ENGINE_REQUEST_FILE).write_text(json.dumps(requests), encoding="utf-8")
                return FakeProcess(stdout=json.dumps({"type": "thread.started", "thread_id": f"fixture-{name}"}))
            launches.append((argv[0], cwd))
            report = next((value.split("=", 1)[1] for value in argv if value.startswith("-ReportExportPath=")), None)
            if report:
                path = Path(report)
                path.mkdir(parents=True)
                (path / "index.json").write_text('{"succeeded":1,"tests":[{"state":"Success"}]}', encoding="utf-8")
            return FakeProcess(stdout="fixture engine")

        def finish(route):
            for _ in range(120):
                result = ok("GET", route)
                if result["finished_at"]:
                    return result
                time.sleep(.05)
            self.fail("a fixture não concluiu")

        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(unreal_adapter, "discover_installs", return_value=[engine]),
              patch("app.lia.unreal_preflight.check"), patch.object(engine_process, "start", side_effect=start)):
            runs = []
            automatic = {key: value for key, value in delegate.items() if key != "authority_id"}
            for name in ("A", "B"):
                task = ok("POST", "/delegate", {**automatic, "request_id": f"task-{name}-scope", "write_paths": [f"Source/{name}.cpp"]}, 201)
                route = "/agent-runs/" + task["run_id"]
                initial = finish(route)
                self.assertEqual(initial["execution_policy"]["authority_id"], aid)
                if name == "A":
                    correction = ok("POST", route + "/review", {"decision": "changes_requested", "confirm": True,
                                                               "instruction": "Aplique a correção pedida."})
                    route = "/agent-runs/" + correction["run_id"]
                    self.assertEqual(finish(route)["resume_of"], initial["id"])
                runs.append((name, route))
            with patch.object(server, "storage", Storage(self.store.projects_dir)):
                accepted = []
                for name, route in runs:
                    run = ok("GET", route)
                    cwd = Path(run["cwd"])
                    self.assertEqual(run["result"]["diff"]["files"], [f"Source/{name}.cpp"])
                    self.assertEqual(len(run["result"]["worker_engine_requests"]), 2)
                    outside_engine = ok("POST", route + "/unreal", {"action": "package", "confirm": True}, 409)
                    self.assertEqual(outside_engine["blocker"]["code"], "engine_scope_denied")
                    build = ok("POST", route + "/unreal", {"worker_request": 1, "confirm": True}, 201)
                    self.assertEqual(finish("/unreal/runs/" + build["unreal_run_id"])["result"]["exit_code"], 0)
                    automation = ok("POST", route + "/unreal", {"worker_request": 2, "confirm": True,
                                                               "build_run_id": build["unreal_run_id"]}, 201)
                    evidence = finish("/unreal/runs/" + automation["unreal_run_id"])["result"]
                    self.assertEqual((evidence["validation_status"], evidence["technical_approval"]), ("passed", aid))
                    result = ok("POST", route + "/review", {"decision": "accept", "confirm": True})
                    self.assertEqual((result["review"], result["technical_review"]["grant_id"]), ("pending", aid))
                    self.assertFalse((self.game / "Source" / f"{name}.cpp").exists())
                    self.assertTrue(all(item[1] == cwd for item in launches[-2:]))
                    accepted.append(result["technical_review"]["commit"])
                route = runs[0][1]
                ok("POST", route + "/reconcile", {"commit": original}, 400)
                git = ["git", "-C", str(self.game)]
                subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                "cherry-pick", "--no-commit", accepted[0]], check=True)
                external = self.commit_fixture("integração externa")
                integrated = ok("POST", route + "/reconcile", {"commit": external})
                self.assertEqual((integrated["commit"], integrated["source_head"]), (external, external))
                self.assertEqual(ok("POST", route + "/reconcile", {"commit": external}), integrated)
                self.assertEqual(ok("GET", route)["review"], "pending")
                ok("POST", route + "/review", {"decision": "accept", "confirm": True}, 400)
                self.assertEqual(subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(), external)
                ok("PUT", "/approvals/" + aid, {"decision": "revoke"}, auth=owner)
                blocked = ok("POST", runs[1][1] + "/unreal", {"worker_request": 1, "confirm": True}, 409)
                self.assertEqual(blocked["blocker"]["code"], "development_authority_required")

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_owner_approves_exact_diff_while_coordinator_stays_up_and_records_technical_commit(self):
        auth = self.owner_credential()
        (self.game / "Source").mkdir()
        (self.game / "Source" / "FixtureEditor.Target.cs").write_text("// fixture", encoding="utf-8")
        head = self.commit_fixture()
        self.coordinator()
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        fake = self.root / "codex.exe"
        fake.touch()
        agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(fake), "max_budget_usd": 0.05, "timeout_s": 20, "billing": "local_model", "model": ""}},
            "edit_roots": [str(self.game)], "read_roots": [], "confirm": True})
        billing = {"mode": "local_model", "plan": None}
        def launch(argv, cwd, env):
            (cwd / "Handoff.md").write_text("Edição revisável", encoding="utf-8")
            return FakeProcess(stdout="")

        delegate = {"request_id": "approval-fixture", "title": "Editar fixture", "instruction": "Editar Handoff.md",
                    "agent": "codex", "mode": "edit", "write_paths": ["Handoff.md"]}
        with (patch.object(agent_runtime, "classify_auth", return_value=billing),
              patch.object(engine_process, "start", side_effect=launch)):
            status, started = self.request("POST", base + "/delegate", delegate)
            self.assertEqual(status, 201, started)
            url = base + "/agent-runs/" + started["run_id"]
            for _ in range(100):
                _, run = self.request("GET", url)
                if run["finished_at"]:
                    break
                time.sleep(.05)
        self.assertEqual(run["review"], "pending")
        request = {"action": "technical_review", "run_id": run["id"]}
        status, pending = self.request("POST", base + "/approvals", request)
        self.assertEqual((status, pending["state"], pending["diff_sha256"]),
                         (201, "pending", run["result"]["diff"]["diff_sha256"]))
        self.assertEqual(self.request("POST", base + "/approvals", request), (200, pending))
        route = base + "/approvals/" + pending["id"]
        review = {"decision": "accept", "confirm": True, "approval_id": pending["id"]}
        self.assertEqual(self.request("PUT", route, {"decision": "approve"})[0], 403)
        self.assertEqual(self.request("POST", url + "/review", review)[0], 409)
        worktree = Path(run["cwd"])
        (worktree / "extra.txt").write_text("fora do escopo", encoding="utf-8")
        self.assertEqual(self.request("PUT", route, {"decision": "approve"}, authorization=auth)[0], 400)
        (worktree / "extra.txt").unlink()
        status, approved = self.request("PUT", route, {"decision": "approve"}, authorization=auth)
        self.assertEqual((status, approved["state"]), (200, "approved"))
        self.assertNotIn(auth, json.dumps(approved))
        engine = {"root": str(self.root / "UE"), "label": "5.9", "version": "5.9.0", "changelist": 1, "verified": True}
        build = {"action": "build", "target": "FixtureEditor", "confirm": True}
        with (patch.object(unreal_adapter, "discover_installs", return_value=[engine]),
              patch("app.lia.unreal_preflight.check"),
              patch.object(engine_process, "start", return_value=FakeProcess(stdout="fixture build")) as build_start):
            self.assertEqual(self.request("POST", url + "/unreal", build)[0], 400)
            build_start.assert_not_called()
            status, reply = self.request("POST", url + "/unreal", {**build, "approval_id": pending["id"]})
            self.assertEqual(status, 201, reply)
            self.assertEqual(build_start.call_args.args[1], worktree)
            for _ in range(100):
                _, result = self.request("GET", base + "/unreal/runs/" + reply["unreal_run_id"])
                if result["finished_at"]:
                    break
                time.sleep(.05)
            self.assertEqual((result["status"], result["result"]["technical_approval"]), ("completed", pending["id"]))
        original_update = agent_runtime._update

        def fail_on_accept(*args, **changes):
            if changes.get("technical_review", {}).get("state") == "accepted":
                raise OSError("fixture falha ao gravar após atualizar a referência Git")
            return original_update(*args, **changes)

        with patch.object(agent_runtime, "_update", side_effect=fail_on_accept):
            self.assertEqual(self.request("POST", url + "/review", review)[0], 500)
        prepared = self.request("GET", url)[1]["technical_review"]
        self.assertEqual(prepared["state"], "prepared")
        with patch.object(windows_consent, "verify_at_desktop"):
            recovered = local_server.reset_owner(self.store.projects_dir, confirm=lambda: True)
        self.http.owner_verifier = local_server.owner_verifier(self.store.projects_dir)
        auth = f"Bearer {recovered}"
        self.assertEqual(self.request("POST", url + "/review", review)[0], 409)
        status, renewed = self.request("POST", base + "/approvals", request)
        self.assertEqual(status, 201, renewed)
        route = base + "/approvals/" + renewed["id"]
        self.assertEqual(self.request("PUT", route, {"decision": "approve"}, authorization=auth)[0], 200)
        review = {**review, "approval_id": renewed["id"]}
        status, technical = self.request("POST", url + "/review", review)
        self.assertEqual(status, 200, technical)
        self.assertEqual((technical["review"], technical["technical_review"]["state"]), ("pending", "accepted"))
        self.assertEqual(technical["technical_review"]["commit"], prepared["commit"])
        self.assertEqual(technical["technical_review"]["grant_id"], pending["id"])
        self.assertEqual(technical["technical_review"]["completion_grant_id"], renewed["id"])
        self.assertEqual(self.request("POST", url + "/review", review), (200, technical))
        commit = subprocess.check_output(["git", "-C", str(worktree), "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(commit, technical["technical_review"]["commit"])
        self.assertEqual(subprocess.check_output(["git", "-C", str(self.game), "rev-parse", "HEAD"], text=True).strip(), head)
        self.assertFalse((self.game / "Handoff.md").exists())
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertEqual(self.request("GET", url)[1]["technical_review"], technical["technical_review"])
            self.assertEqual(self.request("PUT", route, {"decision": "revoke"}, authorization=auth)[1]["state"], "revoked")
            self.assertEqual([event["decision"] for event in self.request("GET", route)[1]["decisions"]], ["approve", "revoke"])
            self.assertEqual(self.request("POST", url + "/review", review)[0], 409)
        administrative = {"decision": "accept", "confirm": True}
        owner_url = url + "/owner-review"
        self.assertEqual(self.request("PUT", owner_url, administrative)[0], 403)
        status, owner_review = self.request("PUT", owner_url, administrative, authorization=auth)
        self.assertEqual(status, 200, owner_review)
        self.assertEqual((owner_review["commit"], owner_review["review"]), (commit, "accepted"))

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
        self.assertEqual(self.request("GET", url + "?doc=../studio/lia_index.json")[0], 400)
        (self.game / "decisions").mkdir()
        (self.game / "decisions" / "DR-01.md").write_text("Decisão original", encoding="utf-8")
        code, decisions = self.request("GET", url + "?doc=decisions/DR-01.md")
        self.assertEqual(code, 200, decisions)
        selected = next(item for item in decisions["documents"] if item["selected"])
        self.assertEqual(selected["content"], "Decisão original")
        self.assertEqual((self.game / "PROJECT_INDEX.md").read_bytes(), b"Contexto original")
        self.assertEqual(self.descriptor.read_bytes(), b'{"FileVersion":3,"EngineAssociation":"5.9"}')

    def test_existing_editor_binding_reuses_project_planning_and_configuration(self):
        pid = self.store.create_project("Trabalho existente")["id"]
        module = planning.create_module(self.store, pid, {"name": "Módulo do proprietário"})
        exe = self.root / "UnrealEditor.exe"
        exe.touch(mode=0o700)
        binding = editor_runs.save_config(self.store, pid, "unreal", {
            "executable": str(exe), "project_path": str(self.descriptor), "confirm": True})
        self.assertEqual(self.link(self.game), (200, {"project_id": pid, "created": False, "archived": False}))
        self.assertEqual(planning.get_modules(self.store, pid), [module])
        self.assertEqual(editor_runs.get_config(self.store, pid)["unreal"]["revision"], binding["revision"])
        self.assertEqual(len(self.store.list_projects()), 1)

    def test_ambiguous_folder_requires_descriptor_without_creating_a_studio_project(self):
        (self.game / "project.godot").write_text("config_version=5", encoding="utf-8")
        status, response = self.link(self.game)
        self.assertEqual(status, 400, response)
        self.assertEqual(self.store.list_projects(), [])
        self.assertEqual(self.link(self.descriptor)[0], 201)

    def test_tool_capability_access_and_selective_plugin_inventory(self):
        self.coordinator()
        _, link = self.link(self.game)
        pid = link["project_id"]
        project = f"/api/projects/{pid}"
        root = self.root / "UE"
        for name in (unreal_adapter.EDITOR_REL, unreal_adapter.CMD_REL, unreal_adapter.UBT_REL, unreal_adapter.UAT_REL):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        version = root / unreal_adapter.VERSION_REL
        version.parent.mkdir(parents=True, exist_ok=True)
        version.write_text('{"MajorVersion":5,"MinorVersion":9,"PatchVersion":0}', encoding="utf-8")
        engine = unreal_adapter.read_install(root, "5.9")
        snapshot = self.descriptor.read_bytes()
        inventory = project + "/unreal/plugins"
        missing, detail = self.request("GET", inventory + "?plugin=Acquired")
        self.assertEqual((missing, detail["blocker"]["code"]), (409, "unreal_editor_binding_required"))
        editor_runs.save_config(self.store, pid, "unreal", {
            "executable": str(root / unreal_adapter.EDITOR_REL), "project_path": str(self.descriptor), "confirm": True})
        plugin_root = root / "Engine" / "Plugins" / "Marketplace"
        for name in ("Acquired", "Other"):
            path = plugin_root / name / (name + ".uplugin")
            path.parent.mkdir(parents=True)
            path.write_text('{"FileVersion":3,"Installed":true}', encoding="utf-8")
        with patch.object(unreal_adapter, "discover_installs", return_value=[engine]):
            status, caps = self.request("GET", project + "/capabilities")
        self.assertEqual(status, 200, caps)
        operations = {item["action"]: item for item in caps["engine_operations"]}
        self.assertEqual((operations["build"]["tool"], operations["build"]["access"]), ("ubt", "coordinator_worktree"))
        self.assertEqual((operations["package"]["available"], operations["package"]["access"]), (True, "owner"))
        mcp = next(item for item in caps["engine_tools"] if item["tool"] == "unreal_mcp")
        self.assertEqual((mcp["access"], mcp["verification"]), ("development_scope", "supervised_editor_per_operation"))
        with patch.object(unreal_adapter, "discover_installs", return_value=[engine]):
            code, readiness = self.request("GET", project + "/engine-readiness")
        self.assertEqual(code, 200, readiness)
        self.assertEqual(readiness["server"], "unchecked")
        self.assertEqual(readiness["clients"]["codex"]["state"], "absent")
        self.assertEqual(self.request("GET", inventory)[0], 400)
        code, selected = self.request("GET", inventory + "?plugin=acquired&plugin=Missing")
        self.assertEqual(code, 200, selected)
        self.assertEqual([(row["id"], row["source"]) for row in selected["plugins"]], [("Acquired", "marketplace")])
        self.assertEqual(selected["not_listed"], ["Missing"])
        for route in ("unreal/run", "unreal/plugins/apply", "unreal/mcp/discover"):
            code, denied = self.request("POST", project + "/" + route, {})
            self.assertEqual((code, denied["blocker"]["code"]), (403, "owner_action_required"))
        self.assertEqual(self.descriptor.read_bytes(), snapshot)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_delegate_recovers_after_grant_and_needs_no_manual_module_or_task(self):
        self.coordinator()
        subprocess.run(["git", "-C", str(self.game), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.game), "-c", "user.name=Fixture", "-c",
                        "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        body = {"request_id": "leitura-123", "title": "Consultar contexto", "instruction": "Confira o descritor",
                "agent": "codex", "mode": "read_only"}
        status, blocked = self.request("POST", base + "/delegate", body)
        self.assertEqual((status, blocked["blocker"]["code"]), (409, "contract_required"))
        self.assertEqual(planning.get_modules(self.store, pid), [])

        exe = self.root / "codex.exe"
        exe.touch()
        cfg = {"enabled": True, "agents": {"codex": {"executable": str(exe), "max_budget_usd": 0.05,
            "timeout_s": 25, "billing": "local_model", "model": ""}}, "edit_roots": [],
            "read_roots": [str(self.game)], "confirm": True}
        status, excluded = self.request("PUT", base + "/agent-runtime", cfg)
        self.assertEqual((status, excluded["blocker"]["code"]), (403, "owner_action_required"))
        self.assertFalse(agent_runtime.get_config(self.store, pid)["enabled"])
        agent_runtime.save_config(self.store, pid, cfg)
        stream = '\n'.join((json.dumps({"type": "thread.started", "thread_id": "fixture-session"}),
                             json.dumps({"type": "turn.completed"})))

        def fake_start(argv, cwd, env):
            edit = 'sandbox_mode="workspace-write"' in argv
            def run_fixture():
                if edit:
                    (cwd / "HANDOFF.md").write_text("Alteração na fixture", encoding="utf-8")
            return FakeProcess(stdout=stream, on_run=run_fixture)

        def wait_for(rid):
            for _ in range(100):
                status, record = self.request("GET", f"{base}/agent-runs/{rid}")
                self.assertEqual(status, 200, record)
                if record["finished_at"] is not None:
                    return record
                time.sleep(.05)
            self.fail("processo de teste não terminou")

        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(engine_process, "start", side_effect=fake_start) as start):
            status, first = self.request("POST", base + "/delegate", body)
            self.assertEqual(status, 201, first)
            first_record = wait_for(first["run_id"])
            self.assertEqual((first_record["status"], first_record["review"]), ("completed", None))
            with patch.object(server, "storage", Storage(self.store.projects_dir)):
                self.assertEqual(self.request("POST", base + "/delegate", body), (200, {**first, "reused": True}))
                self.assertEqual(self.request("POST", base + "/delegate", {**body, "title": "Diferente"})[0], 400)
                resume_url = f"{base}/agent-runs/{first['run_id']}/continue"
                status, resumed = self.request("POST", resume_url, {"instruction": "Continue a consulta"})
                self.assertEqual(status, 201, resumed)
                self.assertEqual(wait_for(resumed["run_id"])["resume_of"], first["run_id"])
                self.assertIn("fixture-session", start.call_args.args[0])
            second = {**body, "request_id": "editar-123", "title": "Editar fixture", "mode": "edit"}
            status, blocked = self.request("POST", base + "/delegate", second)
            self.assertEqual((status, blocked["blocker"]["code"]), (409, "workspace_not_approved"))
            agent_runtime.save_config(self.store, pid, {**cfg, "edit_roots": [str(self.game)]})
            status, result = self.request("POST", base + "/delegate", second)
            self.assertEqual(status, 201, result)
            edit = wait_for(result["run_id"])
            self.assertEqual((edit["status"], edit["review"]), ("completed", "pending"))
            status, diff = self.request("GET", f"{base}/agent-runs/{edit['id']}/diff")
            self.assertEqual(status, 200, diff)
            self.assertIn("Alteração na fixture", diff["diff"])
            self.assertEqual(start.call_count, 3)
        status, excluded = self.request("POST", f"{base}/agent-runs/{edit['id']}/review",
                                        {"decision": "accept", "confirm": True})
        self.assertEqual((status, excluded["blocker"]["code"]), (403, "owner_action_required"))
        self.assertEqual(agent_runtime.get_run(self.store, pid, edit["id"])["review"], "pending")
        self.assertFalse((self.game / "HANDOFF.md").exists())
        modules = planning.get_modules(self.store, pid)
        self.assertEqual([task["status"] for task in modules[0]["tasks"]], ["pendente", "pendente"])

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_alethe_budget_preserves_overrun_and_blocks_next_turn_after_reopening(self):
        self.coordinator()
        git = ["git", "-C", str(self.game)]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "fixture"], check=True)
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        exe = self.root / "codex.exe"
        exe.touch()
        agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(exe), "max_budget_usd": 0.05, "timeout_s": 25, "billing": "local_model", "model": ""}},
            "edit_roots": [], "read_roots": [str(self.game)], "confirm": True})
        stream = "\n".join(json.dumps(event) for event in (
            {"type": "thread.started", "thread_id": "bounded-fixture"},
            {"type": "turn.started"},
            {"type": "turn.completed", "usage": {
                "input_tokens": 1700, "cached_input_tokens": 400, "output_tokens": 200,
                "reasoning_output_tokens": 70}},
        ))
        work = {"request_id": "budget-fixture", "title": "Analisar fixture", "agent": "codex",
                "mode": "read_only", "instruction": "Confira o descritor", "tier": "T2",
                "budget": {"maxCalls": 3, "maxReportedTokens": 1400, "maxEstimatedPromptTokens": 1000}}
        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(engine_process, "start", return_value=FakeProcess(stdout=stream)) as start):
            rejected, blocked = self.request("POST", base + "/delegate",
                                            {**work, "request_id": "prompt-too-small",
                                             "budget": {"maxEstimatedPromptTokens": 1}})
            self.assertEqual((rejected, blocked["blocker"]["code"]), (409, "agent_budget_prompt"))
            status, delegated = self.request("POST", base + "/delegate", work)
            self.assertEqual(status, 201, delegated)
            url = base + "/agent-runs/" + delegated["run_id"]
            for _ in range(100):
                _, finished = self.request("GET", url)
                if finished["finished_at"]:
                    break
                time.sleep(.05)
            self.assertEqual(finished["status"], "completed")
            policy = finished["execution_policy"]
            self.assertEqual((policy["tier"], policy["effort"]), ("T2", "medium"))
            self.assertGreater(policy["estimated_prompt_tokens"], 0)
            result = finished["result"]
            self.assertEqual(result["session_id"], "bounded-fixture")
            self.assertEqual(result["observation"]["usage"]["cache_read_tokens"], 400)
            self.assertEqual(result["observation"]["counted_tokens"], 1500)
            self.assertEqual(result["budget_observation"]["observed_excess"], 100)
            with patch.object(server, "storage", Storage(self.store.projects_dir)):
                status, blocked = self.request("POST", url + "/continue", {"instruction": "Continue"})
                self.assertEqual((status, blocked["blocker"]["code"]), (409, "agent_budget_reported"))
                self.assertEqual(self.request("GET", url), (200, finished))
            self.assertEqual(start.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_app_server_cancel_preserves_edit_and_resume_uses_same_session_in_api(self):
        from test_codex_transport import SERVER

        self.coordinator()
        git = ["git", "-C", str(self.game)]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "fixture"], check=True)
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        exe = self.root / "codex.exe"
        exe.touch()
        agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(exe), "max_budget_usd": 0.05, "timeout_s": 20, "billing": "subscription", "model": ""}},
            "edit_roots": [str(self.game)], "read_roots": [], "confirm": True})
        created = agent_accounts.create(self.store, {"agent": "codex", "name": "Fixture"})
        aid = created["id"]
        status = {"state": "connected", "_identity": "a" * 64, "limits": [{"used_percent": 5}]}
        agent_accounts._remember_identity(self.store, aid, dict(status))
        agent_accounts.update(self.store, aid, {"name": "Fixture", "enabled": True,
                                              "default": True, "subscription_only": True})
        launches = []
        transports = []

        def launch(executable, workspace, cwd, env, mode, prompt, **options):
            protocol = "manual" if not launches else "complete"
            launches.append((options["resume"], env["CODEX_HOME"], cwd))
            process = engine_process.start([sys.executable, "-I", "-S", "-B", "-c",
                                            SERVER, str(cwd), protocol], cwd, engine_process.minimal_env(), stdin_pipe=True)
            session = codex_transport.Session(process, cwd, mode, prompt, **options)
            transports.append(session)
            return session

        def wait_run(url, predicate):
            for _ in range(180):
                status, active = self.request("GET", url)
                self.assertEqual(status, 200, active)
                if predicate(active):
                    return active
                time.sleep(.025)
            self.fail("API da fixture não alcançou o estado esperado")

        with (patch.object(agent_accounts, "probe", return_value=status),
              patch.object(codex_transport, "start", side_effect=launch)):
            try:
                request = {"request_id": "codex-rpc-001", "title": "Editar pela fixture RPC", "instruction": "Teste",
                           "agent": "codex", "mode": "edit", "transport": "app_server",
                           "write_paths": ["turn-started.txt"]}
                local_config = self.game / ".codex"
                local_config.mkdir()
                try:
                    rejected, detail = self.request("POST", base + "/delegate", request)
                    self.assertEqual((rejected, detail["blocker"]["code"]), (409, "app_server_local_config"))
                    self.assertEqual(launches, [])
                finally:
                    local_config.rmdir()
                status_code, started = self.request("POST", base + "/delegate", request)
                self.assertEqual(status_code, 201, started)
                url = base + "/agent-runs/" + started["run_id"]
                working = wait_run(url, lambda item: item.get("progress", {}).get("observation", {}).get("context_window_limit_tokens") == 128)
                self.assertEqual(working["transport"], "app_server")
                self.assertEqual(self.request("POST", url + "/cancel", {"confirm": True})[0], 200)
                stopped = wait_run(url, lambda item: item["finished_at"] is not None)
                self.assertEqual((stopped["status"], stopped["review"]), ("cancelled", "pending"))
                self.assertTrue(stopped["result"]["observation"]["interrupt_confirmed"])
                self.assertEqual(stopped["result"]["session_id"], "thread-fixture")
                self.assertIn("turn-started.txt", self.request("GET", url + "/diff")[1]["diff"])
                with patch.object(server, "storage", Storage(self.store.projects_dir)):
                    status_code, resumed = self.request("POST", url + "/continue", {"instruction": "Retome a fixture"})
                    self.assertEqual(status_code, 201, resumed)
                    finished = wait_run(base + "/agent-runs/" + resumed["run_id"], lambda item: item["finished_at"] is not None)
                self.assertEqual(finished["status"], "completed")
                self.assertEqual(finished["execution_policy"]["write_paths"], ["turn-started.txt"])
                self.assertEqual(launches[1], ("thread-fixture", *launches[0][1:]))
                self.assertFalse((self.game / "turn-started.txt").exists())
            finally:
                for session in transports:
                    session.cancel()

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_adaptive_admission_uses_host_pressure_and_admits_readers_during_build(self):
        (self.game / ".lia-disposable").touch()
        (self.game / "Source").mkdir()
        (self.game / "Source" / "FixtureEditor.Target.cs").write_text("// fixture", encoding="utf-8")
        self.commit_fixture()
        _, link = self.link(self.game)
        pid = link["project_id"]
        base = f"/api/projects/{pid}"
        exe = self.root / "codex.exe"
        exe.touch()
        agent_runtime.save_config(self.store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(exe), "max_budget_usd": .05, "timeout_s": 60, "billing": "local_model", "model": ""}},
            "edit_roots": [], "read_roots": [str(self.game)], "confirm": True})
        self.coordinator()
        fixture_engine = {"root": str(self.root / "UE"), "label": "5.9", "version": "5.9.0", "changelist": 1, "verified": True}
        processes = []

        def start(argv, cwd, env=None):
            process = FakeProcess(stdout="", hold=True)
            processes.append(process)
            return process

        def delegate(index):
            return self.request("POST", base + "/delegate", {"request_id": f"adaptive-{index}", "title": "Leitura local",
                "instruction": "Analise a especificação", "agent": "codex", "mode": "read_only"})

        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(engine_process, "start", side_effect=start)):
            try:
                status, first = delegate(1)
                self.assertEqual(status, 201, first)
                build = unreal_adapter.run(self.store, pid, {"action": "build", "target": "FixtureEditor",
                    "confirm": True, "uproject": str(self.descriptor)}, installs=[fixture_engine])
                runs = [first["run_id"]]
                for index in range(2, 11):
                    status, reply = delegate(index)
                    self.assertEqual(status, 201, reply)
                    runs.append(reply["run_id"])
                    if index in (4, 10):
                        caps = self.request("GET", base + "/capabilities")[1]
                        self.assertIsNone(caps["parallelism_per_project"])
                        self.assertEqual(caps["resource_admission"]["active_by_kind"], {"read_only": index, "build": 1})
                with patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 1024**3, 80)):
                    status, refused = delegate(11)
                self.assertEqual((status, refused["blocker"]["code"]), (409, "resource_pressure"))
                self.assertEqual(len(processes), 11)
                status, retry = delegate(11)
                self.assertEqual(status, 201, retry)
                runs.append(retry["run_id"])
            finally:
                for process in processes:
                    process.done.set()
                deadline = time.monotonic() + 10
                while resource_admission.status()["active_by_kind"] and time.monotonic() < deadline:
                    time.sleep(.05)
        self.assertFalse(resource_admission.status()["active_by_kind"])
        self.assertTrue(all(agent_runtime.get_run(self.store, pid, rid)["finished_at"] for rid in runs))
        self.assertEqual(unreal_adapter.get_run(self.store, pid, build["id"])["result"]["exit_code"], 0)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime exige Windows")
    def test_scoped_edits_share_project_without_sharing_worktree_or_account(self):
        git = ["git", "-C", str(self.game)]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "fixture"], check=True)
        _, linked = self.link(self.game)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        exe = self.root / "codex.exe"
        exe.touch()
        contract = {"enabled": True, "agents": {"codex": {"executable": str(exe), "max_budget_usd": .05,
                    "timeout_s": 25, "billing": "subscription", "model": ""}},
                    "edit_roots": [str(self.game)], "read_roots": [], "confirm": True}
        self.assertEqual(self.request("PUT", base + "/agent-runtime", {**contract, "parallel_edits": False})[0], 200)
        self.assertEqual(self.request("GET", base + "/capabilities")[1]["parallelism_per_project"], 1)
        accounts = []
        profiles = []
        def probe(storage, account, executable):
            return {"state": "connected", "_identity": account["identity"], "limits": [{"used_percent": 5}]}

        for index in range(4):
            name = f"Fixture {index}"
            account = agent_accounts.create(self.store, {"agent": "codex", "name": name})["id"]
            agent_accounts._remember_identity(self.store, account, {"state": "connected", "_identity": str(index % 3) * 64})
            agent_accounts.update(self.store, account, {"name": name, "enabled": True,
                                                       "default": False, "subscription_only": True})
            accounts.append(account)

        processes = []

        def launch(argv, cwd, env):
            profiles.append(env["CODEX_HOME"])
            path = ["A.txt", "B.txt"][len(processes)]
            self.assertIn(path, argv[-1])
            (cwd / path).write_text("Edição controlada", encoding="utf-8")
            if path == "B.txt":
                (cwd / "outside.txt").write_text("Fora do escopo", encoding="utf-8")
            process = FakeProcess(stdout='{"type":"thread.started","thread_id":"fixture-session"}', hold=True)
            processes.append(process)
            return process

        def delegate(index, *paths):
            suffix = "-".join(path.replace(".", "-") for path in paths)
            return self.request("POST", base + "/delegate", {"request_id": f"parallel-{index}-{suffix}",
                "title": "Editar fixture", "instruction": "Execute a mudança local", "agent": "codex", "mode": "edit",
                "account_id": accounts[index], "write_paths": list(paths)})

        def finish(run_id):
            for _ in range(100):
                _, record = self.request("GET", base + "/agent-runs/" + run_id)
                if record["finished_at"]:
                    return record
                time.sleep(.05)
            self.fail("a edição não concluiu")

        with (patch.object(agent_accounts, "probe", side_effect=probe),
              patch.object(engine_process, "start", side_effect=launch)):
            try:
                code, first = delegate(0, "A.txt")
                self.assertEqual(code, 201, first)
                blocked, detail = delegate(1, "B.txt")
                self.assertEqual((blocked, detail["blocker"]["code"]), (409, "project_busy"))
                code, config = self.request("PUT", base + "/agent-runtime", {**contract, "parallel_edits": True})
                self.assertEqual(code, 200, config)
                code, config = self.request("PUT", base + "/agent-runtime", contract)
                self.assertEqual((code, config["parallel_edits"]), (200, True))
                self.coordinator()
                self.assertIsNone(self.request("GET", base + "/capabilities")[1]["parallelism_per_project"])
                blocked, detail = delegate(1, "a.TXT")
                self.assertEqual((blocked, detail["blocker"]["code"]), (409, "project_busy"))
                self.assertIn("sobrepõem", detail["error"])
                blocked, detail = delegate(3, "B.txt")
                self.assertEqual((blocked, detail["blocker"]["code"]), (409, "project_busy"))
                self.assertIn("identidade do provedor", detail["error"])
                with self.assertRaisesRegex(agent_runtime.ProjectBusy, "Task já tem"):
                    agent_runtime.run(self.store, pid, {"agent": "codex", "mode": "edit", "confirm": True,
                        "prompt": "Outra edição", "module_id": first["module_id"], "task_id": first["task_id"],
                        "workspace": str(self.game), "revision": config["revision"], "account_id": accounts[1],
                        "write_paths": ["B.txt"]})
                code, second = delegate(1, "B.txt")
                self.assertEqual(code, 201, second)
                with patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 1024**3, 20)):
                    blocked, detail = delegate(2, "C.txt")
                self.assertEqual((blocked, detail["blocker"]["code"]), (409, "resource_pressure"))
                self.assertEqual(len(set(profiles)), 2)
                url = base + "/agent-runs/" + first["run_id"]
                self.assertEqual(self.request("POST", url + "/cancel", {"confirm": True})[0], 200)
                a = finish(first["run_id"])
                self.assertFalse(processes[1].done.is_set())
                processes[1].done.set()
                b = finish(second["run_id"])
            finally:
                for process in processes:
                    process.done.set()
        self.assertEqual((a["status"], a["result"]["diff"]["files"]), ("cancelled", ["A.txt"]))
        self.assertEqual((b["status"], b["review"]), ("failed", "pending"))
        self.assertEqual(b["result"]["scope_violation"]["outside_scope"], ["outside.txt"])
        self.assertNotEqual(a["cwd"], b["cwd"])
        self.assertNotEqual(a["branch"], b["branch"])
        self.assertFalse(any((self.game / name).exists() for name in ("A.txt", "B.txt", "outside.txt")))
        reopened = Storage(self.store.projects_dir)
        self.assertEqual(agent_runtime.get_run(reopened, pid, a["id"])["account"]["id"], accounts[0])
        self.assertEqual(agent_runtime.get_run(reopened, pid, b["id"])["account"]["id"], accounts[1])
        approve = {"decision": "accept", "confirm": True}
        self.assertEqual(agent_runtime.review(reopened, pid, a["id"], approve)["review"], "accepted")
        with self.assertRaisesRegex(StorageError, "saiu do escopo"):
            agent_runtime.review(reopened, pid, b["id"], approve)

    @unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_ROOT"),
                         "Unreal real opt-in via LIA_TEST_UNREAL_ROOT")
    def test_headless_with_real_ubt_and_pie(self):
        from test_unreal_pie import PIE_TEST, PROJECT, create_fixture
        self.coordinator()

        engine = unreal_adapter.read_install(os.environ["LIA_TEST_UNREAL_ROOT"], label="5.9")
        self.assertTrue(engine["verified"], engine)
        fixture = self.root / "pie"
        descriptor = create_fixture(fixture, engine["label"])
        (fixture / "PROJECT_INDEX.md").write_text("Contexto de teste original.", encoding="utf-8")
        (fixture / ".gitignore").write_text("/Binaries/\n/DerivedDataCache/\n/Intermediate/\n/Saved/\n")
        git = ["git", "-C", str(fixture)]
        subprocess.run([*git, "init", "-qb", "fixture"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "fixture"], check=True)
        source_head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        created, linked = self.link(fixture)
        self.assertEqual(created, 201, linked)
        pid = linked["project_id"]
        base = f"/api/projects/{pid}"
        status, context = self.request("GET", base + "/context?doc=PROJECT_INDEX.md")
        self.assertEqual(status, 200, context)
        self.assertEqual(context["documents"][0]["content"], "Contexto de teste original.")

        codex = self.root / "codex.exe"
        codex.touch()
        contract = {"enabled": True, "agents": {"codex": {"executable": str(codex),
                    "max_budget_usd": 0.05, "timeout_s": 40, "billing": "local_model", "model": ""}},
                    "edit_roots": [str(fixture)], "read_roots": [], "confirm": True}
        work = {"request_id": "pie-edit-001", "title": "Preparar prova em fixture", "agent": "codex",
                "mode": "edit", "instruction": "Registre a execução em HANDOFF.md",
                "verify": "Confirmar BeginPlay com PlayerController", "write_paths": ["HANDOFF.md"]}
        refused, blocker = self.request("POST", base + "/delegate", work)
        self.assertEqual((refused, blocker["blocker"]["code"]), (409, "contract_required"))
        agent_runtime.save_config(self.store, pid, contract)
        child = [sys.executable, "-I", "-S", "-B", "-c",
                 "from pathlib import Path; Path('HANDOFF.md').write_text('PIE fixture', encoding='utf-8')"]

        def post(endpoint, body):
            status, reply = self.request("POST", base + endpoint, body)
            self.assertEqual(status, 201, reply)
            return reply

        def get(endpoint):
            status, reply = self.request("GET", base + endpoint)
            self.assertEqual(status, 200, reply)
            return reply

        def finish(endpoint, cancel, timeout):
            deadline = time.monotonic() + timeout
            try:
                while time.monotonic() < deadline:
                    run = get(endpoint)
                    if run["status"] not in {"running", "cancellation_pending"}:
                        return run
                    time.sleep(.5)
                self.fail("a operação excedeu o prazo da fixture")
            finally:
                if get(endpoint)["status"] == "running":
                    self.request("POST", base + cancel, {"confirm": True})
                    for _ in range(45):
                        time.sleep(.5)
                        if get(endpoint)["status"] not in {"running", "cancellation_pending"}:
                            break

        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(agent_runtime, "build_argv", return_value=child)):
            edit = post("/delegate", work)
            edit_url = "/agent-runs/" + edit["run_id"]
            completed = finish(edit_url, edit_url + "/cancel", 55)
            self.assertEqual((completed["status"], completed["review"]), ("completed", "pending"))
        self.assertIn("+PIE fixture", get(edit_url + "/diff")["diff"])
        status, _ = self.request("POST", base + edit_url + "/review", {"decision": "accept", "confirm": True})
        self.assertEqual(status, 403)
        approved = agent_runtime.review(self.store, pid, edit["run_id"], {"decision": "accept", "confirm": True})
        self.assertEqual(approved["review"], "accepted")

        def engine_run(action, timeout, **options):
            rid = post(edit_url + "/unreal", {"action": action, "confirm": True, **options})["unreal_run_id"]
            print(f"Headless {action} {rid}", flush=True)
            return finish("/unreal/runs/" + rid, "/unreal/cancel/" + rid, timeout)

        with patch.object(unreal_adapter, "discover_installs", return_value=[engine]):
            build = engine_run("build", 360, target=PROJECT + "Editor")
            self.assertEqual((build["status"], build["result"]["exit_code"]), ("completed", 0))
            self.assertTrue(build["result"]["source_provenance"]["start"]["git"]["commit"].startswith(approved["commit"]))
            pie = engine_run("test", 240, test_filter=PIE_TEST, build_run_id=build["id"])
        self.assertEqual(pie["result"]["validation_status"], "passed", pie["result"]["code"])
        self.assertEqual(pie["result"]["automation"]["succeeded"], 1)
        path = "/runs/" + pie["id"]
        detail = get(path)
        evidence, = detail["evidence"]
        self.assertEqual(evidence["integrity"], "intact")
        assessment = {"decision": "needs_review", "reviewer": "Fixture de homologação",
                      "comment": "Evidência olhada na fixture",
                      "criterion": {"id": "task-verify", "revision": detail["review_context"]["revision"]}}
        self.assertEqual(self.request("POST", base + path + "/reviews", assessment)[0], 403)
        review = run_history.add_review(self.store, pid, pie["id"], assessment)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertEqual(get(path)["reviews"], [review])
            self.assertEqual(get(edit_url)["result"]["unreal_runs"][-1]["unreal_run_id"], pie["id"])
            self.assertEqual(get(path)["evidence"][0]["integrity"], "intact")
        self.assertEqual(pie["result"]["build_prerequisite"]["id"], build["id"])
        self.assertEqual(subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(), source_head)
        self.assertFalse((descriptor.parent / "HANDOFF.md").exists())
        print(f"PIE {pie['id']} · evidência {evidence['sha256']} · revisão {review['id']} recuperada", flush=True)

    def test_coordinator_rejects_legacy_mutations_and_shutdown_with_active_job(self):
        self.coordinator()
        base = "/api/projects/" + "a" * 12
        for path in ("/api/agent-accounts", base + "/agent-runs", base + "/unreal/run",
                     base + "/runs/" + "b" * 12 + "/reviews", "/api/animation/forge-v1/inspect"):
            status, blocked = self.request("POST", path, {"confirm": True})
            self.assertEqual((status, blocked["blocker"]["code"]), (403, "owner_action_required"), path)
        with patch.object(server.headless, "has_jobs", return_value=True):
            status, blocked = self.request("POST", "/api/headless/stop", {"confirm": True})
        self.assertEqual((status, blocked["blocker"]["code"]), (409, "jobs_active"))
        self.assertFalse(self.http.coordinator_stopping)
        status, state = self.request("POST", "/api/headless/stop", {"confirm": True})
        self.assertEqual((status, state), (202, {"state": "stopping"}))

    def test_preparing_validation_allows_independent_mutations_and_prevents_stop(self):
        self.coordinator()
        status, project = self.link(self.game)
        self.assertEqual(status, 201)
        started, release = threading.Event(), threading.Event()

        def prepare(*args):
            started.set()
            if not release.wait(8):
                raise StorageError("fixture de validação expirou")
            raise StorageError("preparação cancelada na fixture")

        route = f"/api/projects/{project['project_id']}/agent-runs/{'a' * 12}/unreal"
        with ThreadPoolExecutor(1) as pool, patch.object(headless, "validate_edit", side_effect=prepare):
            blocked_request = pool.submit(self.request, "POST", route, {"action": "test", "confirm": True})
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.link(self.game)[0], 200)
                status, stopped = self.request("POST", "/api/headless/stop", {"confirm": True})
                self.assertEqual((status, stopped["blocker"]["code"]), (409, "jobs_active"))
            finally:
                release.set()
            self.assertEqual(blocked_request.result(timeout=3)[0], 400)
        self.assertEqual(self.request("POST", "/api/headless/stop", {"confirm": True})[0], 202)

    def test_launcher_reuses_store_on_a_different_port_and_stops_only_its_role(self):
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", 0))
            second.bind(("127.0.0.1", 0))
            port, alternate = first.getsockname()[1], second.getsockname()[1]
            if "p05.sandbox" in sys.modules:
                sandbox = sys.modules["p05.sandbox"]
                self.enterContext(sandbox.port(port))
                self.enterContext(sandbox.reserve_bind(second))
        env = run.coordinator_environment(dict(os.environ, LIA_PROJECTS_DIR=str(self.store.projects_dir)), None, port)
        launcher = str(Path(run.__file__).resolve())
        local_server.enroll_owner(self.store.projects_dir)

        def cli(*args):
            return subprocess.run([sys.executable, launcher, *args], env=env, capture_output=True,
                                  text=True, timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        bootstrap = None
        if os.name == "nt":
            # Hold a separate Job around the persistent handoff while this disposable test owns it.
            driver = (
                "import os,runpy,sys\n"
                "os.environ['LIA_PROJECTS_DIR'] = sys.argv.pop(1)\n"
                "try:\n"
                "    runpy.run_path(sys.argv.pop(1), run_name='__main__')\n"
                "except SystemExit as result:\n"
                "    if result.code: raise\n"
                "sys.stdin.read()\n"
            )
            bootstrap = run.engine_process.start([sys.executable, "-u", "-c", driver, str(self.store.projects_dir), launcher,
                                                   "--ensure", "--port", str(port)], Path(launcher).parent, env,
                                                  stdin_pipe=True)
            self.addCleanup(bootstrap.close)
        try:
            if bootstrap is None:
                started = cli("--ensure", "--port", str(port))
                self.assertEqual(started.returncode, 0, started)
                status = json.loads(started.stdout)
            else:
                ready = bytearray()

                def stdout(chunk):
                    ready.extend(chunk)
                    if b"\n" in ready:
                        readiness.set()

                readiness = threading.Event()
                with ThreadPoolExecutor(1) as pool:
                    waiting = pool.submit(bootstrap.wait, 30, on_stdout=stdout)
                    try:
                        self.assertTrue(readiness.wait(15), "bootstrap da fixture não sinalizou prontidão")
                        status = json.loads(bytes(ready).splitlines()[0])
                        self._assert_launcher_reuses_service(cli, status, port, alternate, launcher)
                    finally:
                        bootstrap.close_stdin()
                        waiting.result(timeout=20)
                        if "p05.sandbox" in sys.modules:
                            sys.modules["p05.sandbox"].bench.check_job(bootstrap)
                self.assertEqual(local_server.active(self.store.projects_dir), (False, None))
                return
            self._assert_launcher_reuses_service(cli, status, port, alternate, launcher)
        finally:
            if bootstrap is None and local_server.active(self.store.projects_dir)[0]:
                cli("--stop", "--port", str(alternate))
        self.assertEqual(local_server.active(self.store.projects_dir), (False, None))

    def _assert_launcher_reuses_service(self, cli, status, port, alternate, launcher):
        try:
            self.assertEqual(status, {"state": "ready", "url": f"http://127.0.0.1:{port}"})
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
            try:
                connection.request("GET", "/api/health")
                self.assertEqual(json.loads(connection.getresponse().read())["revision"],
                                 local_server.source_revision(Path(launcher).parent)["revision"])
                connection.request("GET", "/api/headless/status")
                self.assertEqual(json.loads(connection.getresponse().read())["owner_channel"], "available")
            finally:
                connection.close()
            reused = cli("--ensure", "--port", str(alternate))
            self.assertEqual(json.loads(reused.stdout), {**status, "state": "reused"})
            second_service = cli("--port", str(alternate))
            self.assertEqual(second_service.returncode, 1, second_service)
            self.assertIn("armazenamento", json.loads(second_service.stderr)["error"])
        finally:
            stopped = cli("--stop", "--port", str(alternate))
            self.assertEqual(stopped.returncode, 0, stopped)
            self.assertEqual(json.loads(stopped.stdout), {"state": "stopped"})

    def test_interrupted_launcher_only_reaps_its_new_process(self):
        from unittest.mock import Mock, call

        launcher = Mock()
        launcher.poll.return_value = None
        launcher.wait.side_effect = [subprocess.TimeoutExpired("fixture", 4), 0]
        with (patch.object(run, "default_projects_dir", return_value=self.store.projects_dir),
              patch.object(run, "_service_port", return_value=8081),
              patch.object(run, "_instance", side_effect=[False, KeyboardInterrupt]),
              patch.object(run.subprocess, "Popen", return_value=launcher) as start,
              patch.object(run.engine_process, "start", return_value=launcher) as start_job):
            with self.assertRaises(KeyboardInterrupt):
                run.ensure(8081)
        if os.name == "nt":
            start.assert_not_called()
            start_job.assert_called_once()
            self.assertEqual(launcher.method_calls, [call.close()])
        else:
            start_job.assert_not_called()
            start.assert_called_once()
            self.assertEqual(launcher.method_calls, [call.poll(), call.terminate(), call.wait(timeout=4),
                                                      call.kill(), call.wait(timeout=4)])

    def test_server_discovery_reuses_only_matching_storage(self):
        port = self.http.server_address[1]
        with self.assertRaisesRegex(ValueError, "modo do proprietário"):
            run._instance(port, storage_id(self.store.projects_dir))
        self.coordinator()
        self.assertTrue(run._instance(port, storage_id(self.store.projects_dir)))
        with patch.object(run, "default_projects_dir", return_value=self.store.projects_dir):
            self.assertEqual(run.ensure(port), {"url": f"http://127.0.0.1:{port}", "state": "reused"})
        with self.assertRaisesRegex(ValueError, "outro armazenamento"):
            run._instance(port, storage_id(self.root / "other"))


if __name__ == "__main__":
    unittest.main()
