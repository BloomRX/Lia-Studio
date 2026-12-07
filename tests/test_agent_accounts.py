"""Multi-account persistence and independent official CLI context with controlled fixtures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import agent_accounts as accounts, agent_runtime
from app.lia.storage import Storage, StorageError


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

    def test_catalog_has_independent_ids_without_provider_slots_and_persists(self):
        codex = [self.add("codex", f"Codex {i}") for i in range(12)]
        claude = [self.add("claude", f"Claude {i}") for i in range(4)]
        for account_id in (codex[0], codex[-1], claude[0]):
            accounts.update(self.store, account_id, {"name": "Preferida", "enabled": True, "default": True,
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
            previous = self.row(first)["profile"]
            self.assertEqual(self.action(first, "logout")["state"], "disconnected")
            self.assertNotEqual(self.row(first)["profile"], previous)
            self.assertEqual(self.action(second, "status")["state"], "connected")
            self.assertTrue(uses[other_path])
            self.assertFalse(uses[path])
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
        self.assertEqual(windows, [{"label": "codex", "used_percent": 100, "window_minutes": 300, "resets_at": 1000},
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

    def test_terminal_npm_install_precedes_roaming_and_catalog_expires_on_binary_change(self):
        def package_exe(prefix):
            exe = prefix / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/fixture/bin/codex.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"cli")
            exe.chmod(0o700)
            return str(exe)
        appdata, terminal = self.root / "roaming", self.root / "terminal"
        old, new = package_exe(appdata / "npm"), package_exe(terminal)
        def version(argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 0, b"codex-cli 0.164.0" if argv[0] == old else b"codex-cli 0.174.0")
        with (patch.dict(os.environ, {"APPDATA": str(appdata)}), patch.object(accounts.shutil, "which",
                side_effect=lambda command: str(terminal / "codex.cmd") if command == "codex.cmd" else None),
              patch.object(accounts.subprocess, "run", side_effect=version)):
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
            self.assertEqual(self.store.read_structured_global(accounts.NAME), registry)
            Path(new).write_bytes(b"upgraded CLI")
            self.assertTrue(accounts.list_accounts(self.store, discovered)["accounts"][0]["catalog_stale"])


if __name__ == "__main__":
    unittest.main()
