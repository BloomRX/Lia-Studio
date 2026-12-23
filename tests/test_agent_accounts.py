"""Multi-account persistence and independent official CLI context with controlled fixtures."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import agent_accounts as accounts, agent_runtime, planning
from app.lia.storage import Storage, StorageError


CODEX_METADATA_FIXTURE = """
import json, os, subprocess, sys, time
from pathlib import Path

mode = sys.argv[1]
child = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW)
Path("child-pid").write_text(str(child.pid), encoding="ascii")
if mode in ("closed_input", "no_response"):
    time.sleep(60)
    sys.exit()

def respond(request, result):
    frame = json.dumps({"id": request["id"], "result": result}) + "\\n"
    sys.stdout.write(frame[:5])
    sys.stdout.flush()
    time.sleep(.03)
    sys.stdout.write(frame[5:])
    sys.stdout.flush()

assert Path(os.environ["CODEX_HOME"]) == Path.cwd()
with Path("rpc-methods").open("w", encoding="ascii") as log:
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        log.write(method + "\\n")
        log.flush()
        if method == "initialize":
            if mode == "bad_bootstrap":
                print("invalid JSON", flush=True)
                time.sleep(60)
            respond(request, {"userAgent": "local metadata fixture"})
        elif method == "initialized":
            continue
        elif method == "account/read":
            assert request["params"] == {"refreshToken": False}
            respond(request, {"account": {"type": "chatgpt", "email": "local-fixture@example.invalid",
                                          "planType": "pro"}, "requiresOpenaiAuth": True})
        elif method == "model/list":
            if mode == "broken_catalog":
                print("invalid catalog response", flush=True)
            else:
                respond(request, {"data": [{"model": "fixture-provider-model",
                                            "supportedReasoningEfforts": [{"reasoningEffort": "xhigh"}]}]})
        elif method == "account/rateLimits/read":
            respond(request, {"rateLimits": {"primary": {"usedPercent": 24}}})
        else:
            raise AssertionError(method)
"""


class TestAgentAccounts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Storage(self.root / "registry")
        self.profiles = self.root / "isolated" / "Profiles"
        self.enterContext(patch.object(accounts, "_local_profile_base", return_value=self.profiles))

    def add(self, agent, name):
        return accounts.create(self.store, {"agent": agent, "name": name})["id"]

    def row(self, account_id):
        return accounts._row(accounts._load(self.store), account_id)

    def action(self, account_id, action):
        return accounts.operate(self.store, account_id, action, {"confirm": True}, {})

    def test_unique_names_and_private_executable_path(self):
        self.add("codex", "Equipe")
        with self.assertRaisesRegex(StorageError, "outro nome"):
            self.add("claude", "  EQUIPE  ")
        aid = self.add("codex", "Segunda")
        with self.assertRaisesRegex(StorageError, "outro nome"):
            accounts.update(self.store, aid, dict(name="equipe", enabled=True, default=False, subscription_only=False))
        self.assertEqual(self.row(aid)["name"], "Segunda")
        info = accounts.cli_info("codex", str(self.root / "codex.exe"), inspect_version=False)
        self.assertEqual(info["path"], "codex.exe")

    def test_inventory_is_passive_and_version_checks_require_explicit_local_post(self):
        with patch.dict(os.environ, {"LIA_PROJECTS_DIR": str(self.store.projects_dir)}):
            from app import server

        self.add("codex", "Local")
        binary = self.root / "codex.exe"
        binary.write_bytes(b"fixture")
        binary.chmod(0o700)
        candidates = {"codex": str(binary)}
        handler = Mock(client_address=("127.0.0.1", 0))
        handler.server.server_address = ("127.0.0.1", 0)

        def request(method="GET", suffix="", body=None):
            handler.path = "/api/agent-accounts" + suffix
            handler.command = method
            handler._body = body
            return server.Handler._dispatch_api(handler)

        self.enterContext(patch.object(server, "storage", self.store))
        self.assertEqual(request("POST", body={"name": "Outra", "agent": "codex"})[1], 403)
        self.assertEqual(len(accounts._load(self.store)["accounts"]), 1)
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value=candidates))
        self.enterContext(patch.object(accounts.shutil, "which", return_value=None))
        version = subprocess.CompletedProcess([], 0, b"codex-cli 0.164.0")
        capture = self.enterContext(patch.object(accounts, "_capture", return_value=version))
        forbidden = [self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
                     for module, name in ((accounts, "probe"), (accounts, "profile_path"),
                                          (agent_runtime, "reconcile"), (server.hygiene_report, "get_report"),
                                          (self.store, "_write_json"))]
        data, code = request()
        self.assertEqual(code, 200)
        self.assertEqual(data, accounts.list_accounts(self.store, candidates, include_execution=True))
        cli = data["agents"][0]["cli"]
        self.assertTrue(cli["available"])
        self.assertIsNone(cli["version"])
        self.assertIsNone(cli["outdated"])
        self.assertEqual(data["accounts"][0]["state"], "unchecked")
        for window in data["accounts"][0]["quota_windows"]:
            self.assertEqual(window["source"], "unavailable")
            self.assertIsNone(window["used_percent"])
        self.assertIsNone(data["accounts"][0]["tokens"])
        self.assertEqual(request("GET", "/versions")[1], 400)
        for body in (None, {}, {"confirm": 1}, {"confirm": False}, {"confirm": True, "path": "other"}):
            self.assertEqual(request("POST", "/versions", body)[1], 400)
        handler.client_address = ("192.0.2.1", 0)
        self.assertEqual(request("POST", "/versions", {"confirm": True})[1], 403)
        self.assertEqual(request()[1], 403)
        capture.assert_not_called()
        handler.client_address = ("127.0.0.1", 0)
        result, code = request("POST", "/versions", {"confirm": True})
        self.assertEqual(code, 200)
        self.assertEqual(set(result), {"agents"})
        self.assertEqual(result["agents"][0]["cli"]["version"], "0.164.0")
        self.assertTrue(result["agents"][0]["cli"]["outdated"])
        capture.assert_called_once()
        self.assertEqual(capture.call_args.args[0], [str(binary), "--version"])
        self.assertIsNone(request()[0]["agents"][0]["cli"]["version"])
        for operation in forbidden:
            operation.assert_not_called()

    def test_quota_sources_age_renewal_and_failed_probe(self):
        aid = self.add("codex", "Codex")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        sample = now - timedelta(minutes=12)
        reset = int((now - timedelta(minutes=2)).timestamp())
        weekly_reset = int((now + timedelta(days=2)).timestamp())
        limits = [{"label": "codex", "used_percent": 25, "window_minutes": 300, "resets_at": reset},
                  {"label": "codex", "used_percent": 4, "window_minutes": 10080, "resets_at": weekly_reset},
                  {"label": "modelo-extra", "used_percent": 0, "window_minutes": 60, "resets_at": None}]
        key = accounts._key(self.store, aid)
        with (patch.object(accounts, "_AUTH", {}), patch.object(accounts, "find_executable", return_value=None),
              patch.object(accounts, "datetime", wraps=datetime) as clock):
            def quota():
                account, = accounts.list_accounts(self.store, {}, inspect_cli_versions=False)["accounts"]
                return account["quota_windows"]

            clock.now.return_value = now
            missing = quota()
            self.assertEqual([window["kind"] for window in missing], ["five_hour", "weekly"])
            self.assertTrue(all(window["source"] == "unavailable" and window["age_seconds"] is None
                                and window["renews_at"] is None for window in missing))
            clock.now.return_value = sample
            accounts._remember_identity(self.store, aid, {"state": "connected", "limits": limits, "_identity": "a" * 64})
            clock.now.return_value = now
            current = quota()
            self.assertEqual(current[0], {**limits[0], "kind": "five_hour", "source": "current",
                                         "sample_at": sample.isoformat(), "age_seconds": 720,
                                         "renews_at": reset, "renewed_since_sample": True})
            self.assertEqual(current[1]["renews_at"], weekly_reset)
            self.assertFalse(current[1]["renewed_since_sample"])
            self.assertEqual((current[2]["kind"], current[2]["label"]), ("other", "modelo-extra"))
            accounts._AUTH.clear()
            self.assertEqual(quota(), [{**window, "source": "history"} for window in current])
            self.assertEqual(self.action(aid, "status")["state"], "unavailable")
            self.assertEqual(quota(), missing)
            self.assertEqual(accounts._AUTH[key]["state"], "unavailable")

    def test_execution_details_reuse_studio_history_and_live_observation(self):
        from app import server

        aid = self.add("codex", "Codex")
        other = self.add("codex", "Sem execuções")
        identity = "a" * 64
        with patch.object(accounts, "_AUTH", {}):
            accounts._remember_identity(self.store, aid, {"state": "connected", "_identity": identity})
        pid = self.store.create_project("Projeto de teste")["id"]
        mid = planning.create_module(self.store, pid, {"name": "Módulo"})["id"]
        old_task = planning.create_task(self.store, pid, mid, {"name": "Missão anterior"})["id"]
        new_task = planning.create_task(self.store, pid, mid, {"name": "Missão ativa"})["id"]
        profile = self.row(aid)["profile"]
        old = {"id": "1" * 12, "agent": "codex", "mode": "read_only", "module_id": mid, "task_id": old_task,
               "workspace": str(self.root), "cwd": str(self.root), "branch": None, "resume_of": None,
               "prompt_sha256": "b" * 64, "state": "completed", "review": None,
               "started_at": "2026-12-10T10:00:00+00:00", "finished_at": "2026-12-10T10:10:00+00:00",
               "account": {"id": aid, "profile": profile, "identity": identity, "name": "Codex"},
               "model": "fixture", "effort": "", "transport": "app_server",
               "result": {"session_id": "thread-old", "observation": {"usage": {
                   "fresh_input_tokens": 15, "cache_read_tokens": 0, "output_tokens": 4, "reasoning_output_tokens": 2}}}}
        foreign = {**old, "id": "2" * 12, "started_at": "2026-12-10T11:00:00+00:00",
                   "account": {**old["account"], "profile": "f" * 32}, "result": {"session_id": "thread-foreign"}}
        current = {**old, "id": "3" * 12, "task_id": new_task, "started_at": "2026-12-10T12:00:00+00:00",
                   "state": "running", "finished_at": None, "result": None}

        handler = Mock(path="/api/agent-accounts", command="GET", _body={}, client_address=("127.0.0.1", 0))
        handler.server.server_address = ("127.0.0.1", 0)
        self.enterContext(patch.object(server, "storage", self.store))
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value={}))
        self.enterContext(patch.object(accounts, "find_executable", return_value=None))

        def listed():
            data, status = server.Handler._dispatch_api(handler)
            self.assertEqual(status, 200, data)
            return {row["id"]: row for row in data["accounts"]}

        self.store.write_history(pid, agent_runtime.NAME, [foreign, old])
        rows = listed()
        self.assertEqual(rows[aid]["tokens"], {"input": 15, "cached": 0, "output": 4, "reasoning": 2})
        self.assertEqual(rows[aid]["sessions"], 1)
        self.assertEqual(rows[aid]["last_session"]["id"], "thread-old")
        self.assertEqual(rows[aid]["last_mission"]["name"], "Missão anterior")
        self.assertIsNone(rows[aid]["active_session"])
        for field in ("tokens", "last_mission", "last_session", "active_session"):
            self.assertIsNone(rows[other][field])

        process = agent_runtime.codex_transport.Session(Mock(), self.root, "read_only", "")
        process._thread = "thread-live"
        process._emit({"type": "thread.started", "thread_id": "thread-live"})
        process._turn = "turn-live"
        process._started_turn = True
        process._handle({"method": "account/rateLimits/updated", "params": {"rateLimits": {
            "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 2_000_000_000}}}})
        process._handle({"method": "thread/tokenUsage/updated", "params": {"threadId": "thread-live", "turnId": "turn-live", "tokenUsage": {
            "total": {"inputTokens": 20, "cachedInputTokens": 8, "outputTokens": 3}}}})
        self.store.write_history(pid, agent_runtime.NAME, [foreign, current, old])
        process_key = agent_runtime._key(self.store, pid, current["id"])
        with patch.dict(agent_runtime._active, {process_key: process}):
            active = listed()[aid]
        self.assertEqual(active["tokens"], {"input": 12, "cached": 8, "output": 3, "reasoning": None})
        self.assertEqual(active["active_session"]["id"], "thread-live")
        self.assertEqual(active["active_session"]["mission"]["task_id"], new_task)
        self.assertEqual(active["last_session"]["id"], "thread-old")
        self.assertEqual(active["last_mission"]["name"], "Missão ativa")
        self.assertEqual([(w["kind"], w["source"]) for w in active["quota_windows"]],
                         [("five_hour", "current"), ("weekly", "unavailable")])
        self.assertEqual(active["quota_windows"][0]["sample_at"], process.observation()["quota_windows"][0]["sample_at"])
        for private in (profile, identity, str(self.root), "thread-foreign"):
            self.assertNotIn(private, json.dumps(active))
        self.assertIsNone(listed()[aid]["active_session"])
        self.assertIsNone(listed()[aid]["tokens"])

    def test_catalog_has_independent_ids_without_provider_slots_and_persists(self):
        codex = [self.add("codex", f"Codex {i}") for i in range(12)]
        claude = [self.add("claude", f"Claude {i}") for i in range(4)]
        for i, account_id in enumerate((codex[0], codex[-1], claude[0])):
            accounts.update(self.store, account_id, {"name": f"Preferida {i}", "enabled": True, "default": True,
                                                     "subscription_only": True})
        restarted = Storage(self.store.projects_dir)
        result = accounts.list_accounts(restarted, {})["accounts"]
        self.assertEqual(len(result), 16)
        self.assertEqual({row["id"] for row in result if row["default"]}, {codex[-1], claude[0]})
        self.assertTrue(all("profile" not in row for row in result))
        with self.assertRaises(StorageError):
            accounts.update(self.store, codex[-1], {"name": "Inválida", "enabled": False, "default": True,
                                                    "subscription_only": False})
        accounts.update(self.store, codex[-1], {"name": "Pausada", "enabled": False, "default": False,
                                                "subscription_only": False})
        with self.assertRaises(StorageError):
            accounts.acquire(self.store, codex[-1], "codex")
        self.assertFalse(self.profiles.exists())  # cadastro e preferências não iniciam um CLI
        self.assertEqual(self.action(codex[-1], "remove"), {"removed": True})
        self.assertEqual(len(accounts.list_accounts(restarted, {})["accounts"]), 15)

    def test_verification_summary_survives_restart_without_cli_output_or_secrets(self):
        codex = self.add("codex", "Codex")
        claude = self.add("claude", "Claude")
        for aid in (codex, claude):
            accounts.profile_path(self.store, self.row(aid)["profile"], create=True)
        email = "private@example.invalid"
        token = "private-token-fixture"
        expiry = "2040-02-03T04:05:06+00:00"
        replies = {
            "initialize": {"userAgent": "fixture"},
            "account/read": {"requiresOpenaiAuth": True, "account": {
                "type": "chatgpt", "email": email, "planType": "pro", "token": token}},
            "model/list": {"data": [{"model": "fixture-model", "displayName": "Fixture Model"}]},
            "account/rateLimits/read": {"rateLimits": {"primary": {"usedPercent": 25, "windowDurationMins": 300,
                "resetsAt": 1800000000, "raw": token}, "limitName": email, "credits": {"balance": token}}},
        }
        claude_output = {"configDirectory": str(accounts.profile_path(self.store, self.row(claude)["profile"])),
                         "loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                         "subscriptionType": "max", "loginExpiresAt": expiry, "email": email, "token": token}
        rpc = Mock()
        rpc.request.side_effect = lambda method, params=None: replies[method]
        started = datetime.now(timezone.utc)
        with (patch.object(accounts, "find_executable", side_effect=lambda agent, _: f"{agent}.exe"),
              patch.object(accounts, "_codex_status", side_effect=lambda *_: accounts._read_codex_status(rpc)),
              patch.object(accounts, "_capture", return_value=subprocess.CompletedProcess(
                  [], 0, json.dumps(claude_output).encode(), b"raw stderr fixture")),
              patch.object(accounts, "_AUTH", {})):
            fresh = self.action(codex, "status")
            self.assertEqual(fresh["models"][0]["id"], "fixture-model")
            self.assertEqual(self.action(claude, "status")["login_expires_at"], expiry)
        registry = self.store.projects_dir / accounts.NAME
        for path in (registry, registry.with_suffix(".json.bak")):
            payload = path.read_text(encoding="utf-8")
            for private in (email, token, "fixture-model", "raw stderr fixture", "configDirectory", "_cli_stamp"):
                self.assertNotIn(private, payload)
        with (patch.object(accounts, "_AUTH", {}), patch.object(accounts, "probe") as probe):
            restarted = Storage(self.store.projects_dir)
            entries = accounts.list_accounts(restarted, {}, inspect_cli_versions=False)["accounts"]
            public = {entry["id"]: entry for entry in entries}
            probe.assert_not_called()
        self.assertEqual(public[codex]["state"], "unchecked")
        self.assertIsNone(public[codex]["models"])
        summary = public[codex]["last_verification"]
        self.assertEqual(summary, {
            "state": "connected", "plan": "pro", "login_expires_at": None, "model_count": 1,
            "limits": [{"label": "codex", "used_percent": 25, "window_minutes": 300, "resets_at": 1800000000}],
            "verified_at": fresh["last_verification"]["verified_at"],
        })
        self.assertLessEqual(started, datetime.fromisoformat(summary["verified_at"]))
        self.assertEqual(public[claude]["last_verification"]["login_expires_at"], expiry)
        self.assertIsNone(public[claude]["last_verification"]["model_count"])
        self.assertEqual(summary, self.row(codex)["last_verification"])
        with (patch.object(accounts, "_AUTH", {}),
              patch.object(accounts, "probe", return_value={"state": "expired"}) as probe):
            record = self.row(codex)
            with self.assertRaises(accounts.ExecutionBlocked) as error:
                accounts.check_execution(restarted, codex, record, "codex.exe")
            self.assertEqual(error.exception.code, "account_authentication")
            probe.assert_called_once_with(restarted, record, "codex.exe")
        self.assertEqual(self.row(codex)["last_verification"]["state"], "expired")

    def test_legacy_registry_without_verification_loads_and_can_be_verified(self):
        aid = "a" * 32
        legacy = {"accounts": {aid: {"agent": "codex", "name": "Legada", "profile": "b" * 32,
                                    "identity": None, "enabled": True, "default": True, "subscription_only": False}}}
        self.store.write_structured_global(accounts.NAME, legacy)
        entry, = accounts.list_accounts(self.store, {}, inspect_cli_versions=False)["accounts"]
        self.assertEqual(entry["state"], "unchecked")
        self.assertIsNone(entry["last_verification"])
        self.assertEqual(self.store.read_structured_global(accounts.NAME), legacy)
        with patch.object(accounts, "find_executable", return_value="codex.exe"):
            self.assertEqual(self.action(aid, "status")["last_verification"]["state"], "disconnected")
            self.assertEqual(self.action(aid, "remove"), {"removed": True})
        self.assertEqual(self.store.read_structured_global(accounts.NAME), {"accounts": {}})

    def test_native_auth_actions_bind_only_the_selected_profile(self):
        first = self.add("claude", "Privada")
        second = self.add("claude", "Estúdio")
        accounts.update(self.store, first, {"name": "Privada", "enabled": True, "default": False,
                                           "subscription_only": True})
        uses = {}
        terminated = threading.Event()
        finished = threading.Event()

        class Console:
            def wait(self, timeout):
                terminated.wait(3)
                finished.set()

            def close(self):
                pass

        def capture(cmd, cwd, env):
            self.assertEqual(env.get("CLAUDE_CONFIG_DIR"), str(cwd))
            self.assertNotIn("CODEX_HOME", env)
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            if cmd[-1] == "logout":
                uses[cwd] = False
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            info = {"configDirectory": str(cwd), "loggedIn": uses.get(cwd, False),
                    "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "pro",
                    "email": "sensitive@example.invalid", "oauth_token": "should not be emitted"}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(info).encode(), b"")

        with (patch.object(accounts, "find_executable", return_value="claude.exe"),
              patch.object(accounts, "_capture", side_effect=capture),
              patch.object(accounts, "_native", return_value=Console()) as native,
              patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret-fixture", "CODEX_HOME": str(self.root / "wrong")})):
            other_path = accounts.profile_path(self.store, self.row(second)["profile"], create=True)
            uses[other_path] = True
            try:
                entry = self.action(first, "login")
                self.assertEqual(entry["state"], "connecting")
                self.assertFalse(entry["subscription_only"])
                self.assertEqual(native.call_args.args[0], ["claude.exe", "auth", "login"])
                path = native.call_args.args[1]
                self.assertNotEqual(path, other_path)
                self.assertNotIn(self.store.projects_dir, path.parents)
                self.assertTrue(accounts.overlaps_profiles(path))
                self.assertTrue(accounts.overlaps_profiles(self.profiles.parent))
                with self.assertRaises(StorageError):
                    self.action(first, "logout")
                uses[path] = True
            finally:
                terminated.set()
                self.assertTrue(finished.wait(3))
            for _ in range(100):
                if not accounts._busy(accounts._key(self.store, first)):
                    break
                threading.Event().wait(0.01)
            self.assertEqual(self.action(first, "status")["state"], "connected")
            self.assertIn("last_verification", self.row(first))
            previous = self.row(first)["profile"]
            self.assertEqual(self.action(first, "logout")["state"], "disconnected")
            self.assertNotEqual(self.row(first)["profile"], previous)
            with patch.object(accounts, "_AUTH", {}):
                restarted = Storage(self.store.projects_dir)
                entry = next(item for item in accounts.list_accounts(restarted, {})["accounts"] if item["id"] == first)
                self.assertIsNone(entry["last_verification"])
                self.assertEqual(entry["state"], "unchecked")
            self.assertEqual(self.action(second, "status")["state"], "connected")
            self.assertTrue(uses[other_path])
            self.assertFalse(uses[path])
            self.assertIn("last_verification", self.row(second))
            self.action(second, "login")
            self.assertNotIn("last_verification", self.row(second))
            self.assertEqual(self.action(first, "remove"), {"removed": True})
            serialized = json.dumps(accounts.list_accounts(self.store, {}))
            self.assertNotIn("sensitive@example", serialized)
            self.assertNotIn("oauth_token", serialized)

    def test_claude_status_rejects_wrong_directory_and_exposes_expiration(self):
        cwd = self.root / "managed"
        result = {"configDirectory": str(cwd), "loggedIn": True, "authMethod": "claude.ai",
                  "apiProvider": "firstParty", "loginExpiresAt": "2001-01-01T00:00:00Z"}
        with patch.object(accounts, "_capture", return_value=subprocess.CompletedProcess([], 0, json.dumps(result).encode())):
            self.assertEqual(accounts._claude_status("claude.exe", cwd, {})["state"], "expired")
            self.assertEqual(accounts._claude_status("claude.exe", self.profiles, {})["state"], "unavailable")

    def test_claude_native_inspection_uses_the_verified_profile_without_sending_a_prompt(self):
        account_id = self.add("claude", "Conta de consulta")
        other = self.add("claude", "Outra conta")
        codex = self.add("codex", "Codex")
        identity = "b" * 64
        accounts._remember_identity(self.store, account_id, {"state": "connected", "_identity": identity})
        record = self.row(account_id)
        expected = accounts.profile_path(self.store, record["profile"], create=True)
        other_path = accounts.profile_path(self.store, self.row(other)["profile"], create=True)
        before = (self.store.projects_dir / accounts.NAME).read_bytes()
        close = threading.Event()

        class Console:
            def wait(self, timeout):
                self.time = timeout
                close.wait(5)

            def close(self):
                pass

        with (patch.object(accounts, "find_executable", return_value="claude.exe"),
              patch.object(accounts, "probe", return_value={"state": "connected", "_identity": identity}),
              patch.object(accounts, "_native", return_value=Console()) as launch):
            try:
                self.assertEqual(self.action(account_id, "inspect"), {"opened": True})
                argv, cwd, env = launch.call_args.args
                self.assertEqual(cwd, expected)
                self.assertNotEqual(cwd, other_path)
                self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(expected))
                self.assertNotIn("ANTHROPIC_API_KEY", env)
                self.assertNotIn("-p", argv)
                self.assertNotIn("/usage", argv)
                self.assertNotIn("/model", argv)
                self.assertNotIn("--disable-slash-commands", argv)
                self.assertEqual(argv[argv.index("--tools") + 1], "")
                self.assertFalse(json.loads(argv[argv.index("--settings") + 1])["autoContinueAtUsageLimit"])
                active = next(item for item in accounts.list_accounts(self.store, {})["accounts"] if item["id"] == account_id)
                self.assertTrue(active["client_open"])
                self.assertEqual(active["activity"], "account_operation")
                self.assertEqual(active["state"], "connected")
                with self.assertRaises(StorageError):
                    self.action(account_id, "logout")
                with self.assertRaises(StorageError):
                    self.action(codex, "inspect")
                self.assertEqual(launch.call_count, 1)
            finally:
                close.set()
            for _ in range(100):
                if not accounts._busy(accounts._key(self.store, account_id)):
                    break
                threading.Event().wait(0.01)
            self.assertFalse(accounts._busy(accounts._key(self.store, account_id)))
        self.assertEqual((self.store.projects_dir / accounts.NAME).read_bytes(), before)

    def test_claude_inspection_refuses_a_changed_or_unverified_identity(self):
        account_id = self.add("claude", "Sem confirmação")
        with (patch.object(accounts, "find_executable", return_value="claude.exe"),
              patch.object(accounts, "probe", return_value={"state": "connected", "_identity": "d" * 64}),
              patch.object(accounts, "_native") as launch):
            with self.assertRaisesRegex(StorageError, "verifique a autenticação"):
                self.action(account_id, "inspect")
            accounts._remember_identity(self.store, account_id, {"state": "connected", "_identity": "c" * 64})
            with self.assertRaisesRegex(StorageError, "verifique a autenticação"):
                self.action(account_id, "inspect")
            launch.assert_not_called()

    def test_codex_metadata_projection_and_limit_flags(self):
        result = {"rateLimitsByLimitId": {
            "codex": {"primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": 1000},
                      "secondary": {"usedPercent": 40}, "credits": {"hasCredits": True},
                      "limitName": "unknown private value"}}}
        windows, reached, credits = accounts.parse_codex_limits(result)
        self.assertTrue(reached)
        self.assertTrue(credits)
        self.assertIsNotNone(accounts._auth_date(windows[0]["sample_at"]))
        self.assertEqual(windows[0]["sample_at"], windows[1]["sample_at"])
        self.assertEqual([{key: value for key, value in window.items() if key != "sample_at"} for window in windows],
                         [{"label": "codex", "used_percent": 100, "window_minutes": 300, "resets_at": 1000},
                                   {"label": "codex", "used_percent": 40, "window_minutes": None, "resets_at": None}])
        self.assertEqual(accounts.parse_codex_limits({}), (None, False, False))
        summary = {"rateLimits": {"credits": {"hasCredits": True}, "rateLimitReachedType": "planLimit"},
                   "rateLimitsByLimitId": {"codex": {"primary": {"usedPercent": 70}}}}
        self.assertEqual(accounts.parse_codex_limits(summary)[1:], (True, True))

    def test_codex_catalog_keeps_picker_order_and_provider_efforts_across_pages(self):
        class Catalog:
            def request(self, method, params):
                self.calls.append((method, params))
                if "cursor" in params:
                    return {"data": [{"model": "fixture-second", "hidden": False}], "nextCursor": None}
                return {"nextCursor": "next", "data": [
                    {"model": "fixture-first", "displayName": "Modelo Oficial", "defaultReasoningEffort": "ultra",
                     "supportedReasoningEfforts": [{"reasoningEffort": "ultra"}, {"reasoningEffort": "medium"},
                                                   {"reasoningEffort": 'invalid"'}]},
                    {"model": "fixture-hidden", "hidden": True},
                ]}
        catalog = Catalog()
        catalog.calls = []
        models = accounts._model_list(catalog)
        self.assertEqual([model["id"] for model in models], ["fixture-first", "fixture-second"])
        self.assertEqual(models[0], {"id": "fixture-first", "label": "Modelo Oficial",
                                     "efforts": ["ultra", "medium"], "default_effort": "ultra"})
        self.assertEqual(catalog.calls[1], ("model/list", {"limit": 100, "includeHidden": False, "cursor": "next"}))

    def supervised_codex_fixture(self, mode):
        import _winapi

        account_id = self.add("codex", mode)
        row = self.row(account_id)
        cwd = accounts.profile_path(self.store, row["profile"], create=True)
        env = env_for(EnvProfile.AGENT, os.environ, accounts.profile_overrides(self.store, row))
        process = accounts.engine_process.start([sys.executable, "-I", "-S", "-B", "-c", CODEX_METADATA_FIXTURE, mode],
                                                 cwd, env, stdin_pipe=True)
        self.addCleanup(process.close)
        marker = cwd / "child-pid"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and (child_pid := marker.read_text(encoding="ascii")).isdecimal():
                break
            time.sleep(.02)
        else:
            self.fail("o descendente da sonda não informou seu PID")
        handles = []
        for pid in (process.pid, int(child_pid)):
            handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            self.addCleanup(_winapi.CloseHandle, handle)
            self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_TIMEOUT)
            handles.append(handle)
        return row, cwd, process, handles

    def assert_probe_stopped(self, process, handles):
        import _winapi

        for handle in handles:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), _winapi.WAIT_OBJECT_0)
        self.assertIsNone(process._process)
        self.assertIsNone(process._job)
        self.assertIsNone(process._stdin)
        self.assertIsNone(process._stdout.pipe)
        self.assertIsNone(process._stderr.pipe)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_codex_probe_supervises_metadata_without_starting_a_turn(self):
        row, cwd, process, handles = self.supervised_codex_fixture("normal")
        with patch.object(accounts.engine_process, "start", return_value=process) as launch:
            observed = accounts.probe(self.store, row, "codex.exe")
        argv, launched_from, env = launch.call_args.args
        self.assertEqual(argv[-3:], ["app-server", "--listen", "stdio://"])
        self.assertEqual(launch.call_args.kwargs, {"stdin_pipe": True})
        self.assertEqual(launched_from, cwd)
        self.assertEqual(env["CODEX_HOME"], str(cwd))
        self.assertEqual(observed["state"], "connected")
        self.assertEqual(observed["plan"], "pro")
        self.assertEqual(observed["models"][0]["efforts"], ["xhigh"])
        self.assertEqual(observed["limits"][0]["used_percent"], 24)
        self.assertEqual(len(observed["_identity"]), 64)
        self.assertNotIn("local-fixture@example.invalid", json.dumps(observed))
        self.assertEqual((cwd / "rpc-methods").read_text(encoding="ascii").splitlines(),
                         ["initialize", "initialized", "account/read", "model/list", "account/rateLimits/read"])
        self.assert_probe_stopped(process, handles)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_codex_probe_closes_job_after_bootstrap_failure_pipe_failure_or_timeout(self):
        for mode in ("bad_bootstrap", "closed_input", "no_response"):
            with self.subTest(mode=mode):
                row, _, process, handles = self.supervised_codex_fixture(mode)
                # Exercise the RPC write failure even when the child retains a Windows stdin handle.
                if mode == "closed_input":
                    process.close_stdin()

                with (patch.object(accounts.engine_process, "start", return_value=process),
                      patch.object(process, "write_stdin", wraps=process.write_stdin) as write,
                      patch.object(accounts, "_CODEX_METADATA_TIMEOUT", .4)):
                    self.assertEqual(accounts.probe(self.store, row, "codex.exe")["state"], "unavailable")
                if mode == "closed_input":
                    write.assert_called_once()
                self.assert_probe_stopped(process, handles)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_codex_probe_reports_supervisor_intervention(self):
        row, _, process, handles = self.supervised_codex_fixture("no_response")
        prompt = accounts.engine_process.InteractionRequired("windows_dialog_required")
        with (patch.object(accounts.engine_process, "start", return_value=process),
              patch.object(process, "wait", side_effect=prompt)):
            status = accounts.probe(self.store, row, "codex.exe")
        self.assertEqual(status, {"state": "unavailable", "interaction": "windows_dialog_required"})
        with patch.object(accounts, "probe", return_value=status):
            with self.assertRaises(accounts.ExecutionBlocked) as error:
                accounts.check_execution(self.store, next(iter(accounts._load(self.store)["accounts"])), row, "codex.exe")
        self.assertEqual(error.exception.code, "windows_dialog_required")
        self.assert_probe_stopped(process, handles)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_codex_probe_closes_job_if_reader_cannot_start(self):
        row, _, process, handles = self.supervised_codex_fixture("no_reader")
        with (patch.object(accounts.engine_process, "start", return_value=process),
              patch.object(threading.Thread, "start", side_effect=RuntimeError("fixture reader unavailable"))):
            self.assertEqual(accounts.probe(self.store, row, "codex.exe")["state"], "unavailable")
        self.assert_probe_stopped(process, handles)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_codex_probe_keeps_authenticated_state_if_catalog_response_is_invalid(self):
        row, _, process, handles = self.supervised_codex_fixture("broken_catalog")
        with patch.object(accounts.engine_process, "start", return_value=process):
            observed = accounts.probe(self.store, row, "codex.exe")
        self.assertEqual(observed["state"], "connected")
        self.assertNotIn("models", observed)
        self.assertEqual(observed["limits"][0]["used_percent"], 24)
        self.assert_probe_stopped(process, handles)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_version_capture_uses_the_windows_supervisor(self):
        with patch.object(accounts.engine_process, "start", wraps=accounts.engine_process.start) as launch:
            version = accounts._cli_version(sys.executable, accounts._executable_stamp(sys.executable))
        self.assertEqual(version, ".".join(str(part) for part in sys.version_info[:3]))
        self.assertEqual(launch.call_args.args[0], [sys.executable, "--version"])

    def test_terminal_npm_install_precedes_roaming_and_catalog_expires_on_binary_change(self):
        def package_exe(prefix):
            exe = prefix / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/fixture/bin/codex.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"cli")
            exe.chmod(0o700)
            return str(exe)
        appdata, terminal = self.root / "roaming", self.root / "terminal"
        old, new = package_exe(appdata / "npm"), package_exe(terminal)
        def version(argv, _cwd, _env, **_kwargs):
            return subprocess.CompletedProcess(argv, 0, b"codex-cli 0.164.0" if argv[0] == old else b"codex-cli 0.174.0")
        with (patch.dict(os.environ, {"APPDATA": str(appdata)}), patch.object(accounts.shutil, "which",
                side_effect=lambda command: str(terminal / "codex.cmd") if command == "codex.cmd" else None),
              patch.object(accounts, "_capture", side_effect=version)):
            discovered = agent_runtime.discover_clis()
            self.assertEqual(discovered["codex"], new)
            self.assertTrue(accounts.cli_info("codex", old)["outdated"])
            self.assertFalse(accounts.cli_info("codex", new)["outdated"])
            account_id = self.add("codex", "Catálogo")
            accounts._remember_identity(self.store, account_id, {"state": "connected", "_identity": "a" * 64,
                "models": [{"id": "model-old"}], "_cli_stamp": accounts._executable_stamp(old)})
            registry = self.store.read_structured_global(accounts.NAME)
            projected = accounts.list_accounts(self.store, discovered)["accounts"][0]
            self.assertTrue(projected["catalog_stale"])
            self.assertIsNone(projected["models"])
            accounts._remember_identity(self.store, account_id, {"state": "connected", "_identity": "a" * 64,
                "models": [{"id": "model-new"}], "_cli_stamp": accounts._executable_stamp(new)})
            self.assertEqual(accounts.list_accounts(self.store, discovered)["accounts"][0]["models"], [{"id": "model-new"}])
            old_record = registry["accounts"][account_id]
            new_record = self.row(account_id)
            old_summary = old_record.pop("last_verification")
            new_summary = new_record.pop("last_verification")
            self.assertEqual(new_record, old_record)
            self.assertEqual(new_summary["model_count"], old_summary["model_count"])
            self.assertNotIn("model-new", json.dumps(new_summary))
            Path(new).write_bytes(b"upgraded CLI")
            self.assertTrue(accounts.list_accounts(self.store, discovered)["accounts"][0]["catalog_stale"])


if __name__ == "__main__":
    unittest.main()
