"""Registros, CLI e fila inteiramente sintéticos. Nenhuma operação de IA ou perfil real."""
from contextlib import redirect_stderr, redirect_stdout
import datetime as dt
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.lia import agent_accounts as registry, agent_runtime, coordination_profiles as profiles
from app.lia import headless, local_model_discovery, local_server
from app.lia.coord import accounts, alethe, planning, policy, resources, telemetry
from app.lia.coord import __main__ as cli
from app.lia.kernel import KernelError
from app.lia.storage import CAPABILITIES_FILE, ROLES_FILE, FieldError, Storage, StorageError
from tests.test_coord import HEALTHY, task

SCRIPT = os.environ.get("ALETHE_QUEUE_PY")


def validate_1f61d49(data):
    """Cópia do validador anterior com campos congelados e auxiliares inalterados."""
    import re
    _OPTIONS = {"name", "enabled", "default", "subscription_only"}
    _ACCOUNT_FIELDS = _OPTIONS | {"agent", "profile", "identity"}
    if not isinstance(data, dict) or set(data) != {"accounts"} or not isinstance(data["accounts"], dict):
        raise StorageError("cadastro de contas de agentes inválido")
    defaults = set()
    profiles = set()
    external = set()
    for account_id, row in data["accounts"].items():
        if (not registry.valid_id(account_id) or not isinstance(row, dict)
            or set(row) - {"last_verification", "external"} != _ACCOUNT_FIELDS
            or "last_verification" in row and not registry._valid_verification(row["last_verification"])
            or not isinstance(row["agent"], str) or row["agent"] not in registry.AGENTS
            or not registry.valid_id(row["profile"]) or row["profile"] in profiles or registry._name(row["name"], stored=True) != row["name"]
            or row["identity"] is not None and (not isinstance(row["identity"], str) or not registry.FINGERPRINT.fullmatch(row["identity"]))
            or any(type(row[k]) is not bool for k in _OPTIONS - {"name"})
            or row["default"] and (not row["enabled"] or row["agent"] in defaults)):
            raise StorageError("registro de conta de agente inválido")
        profiles.add(row["profile"])
        if "external" in row:
            ref = row["external"]
            if (type(ref) is not dict or ref.keys() != {"path", "physical"}
                    or type(ref["path"]) is not str or not ref["path"] or "\0" in ref["path"]
                    or not Path(ref["path"]).is_absolute() or ".." in Path(ref["path"]).parts
                    or type(ref["physical"]) is not str or not re.fullmatch("[0-9a-f]+-[0-9a-f]+", ref["physical"])
                    or ref["physical"] in external or row["identity"] is None):
                raise StorageError("referência de perfil externo inválida ou incompatível com esta instalação")
            external.add(ref["physical"])
        if row["default"]:
            defaults.add(row["agent"])


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.temp / "studio"
        self.store = Storage(self.root)
        self.enterContext(patch.object(Path, "home", return_value=self.temp))
        self.enterContext(patch.object(registry, "_local_profile_base", return_value=self.temp / "profiles"))
        self.enterContext(patch.object(registry, "_AUTH", {}))
        self.enterContext(patch.object(registry, "probe", side_effect=AssertionError("probe")))
        self.enterContext(patch.object(agent_runtime, "run", side_effect=AssertionError("run")))
        self.enterContext(patch.object(local_model_discovery, "probe_local_model", side_effect=AssertionError("probe local")))
        self.sample = self.enterContext(patch.object(resources, "sample", return_value=HEALTHY))
        self.clis = {}
        for agent in ("codex", "claude"):
            exe = self.temp / (agent + ".exe")
            exe.touch()
            self.clis[agent] = str(exe)
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value=self.clis))
        self.first = self.add("codex")
        self.external = self.add("claude")
        self.chat = dict(agent="codex", account_id=self.first, model="fixture", effort="high")
        self.lead = dict(agent="claude", account_id=self.external, model="sonnet", effort="medium")
        self.now = dt.datetime.now(dt.UTC)

    def add(self, agent):
        name = "NOME_PRIVADO " + str(len(registry._load(self.store)["accounts"]))
        aid = registry.create(self.store, {"agent": agent, "name": name})["id"]
        row = registry._load(self.store)["accounts"][aid]
        registry.profile_path(self.store, row["profile"]).mkdir(parents=True)
        self.confirm(aid, agent)
        self.allow(aid)
        return aid

    def allow(self, aid, enabled=True, subscription=True):
        registry.update(self.store, aid, dict(name=registry._load(self.store)["accounts"][aid]["name"], enabled=enabled,
                                              subscription_only=subscription, default=False))

    def confirm(self, aid, agent="codex", **changes):
        status = {"state": "connected", "_identity": "a" * 64,
                  "_cli_stamp": registry._executable_stamp(self.clis[agent])}
        if agent == "codex":
            status.update(models=[{"id": "fixture", "efforts": ["low", "high"], "raw": "PRIVADO"}],
                          limits=[dict(label="codex", used_percent=15, window_minutes=m,
                                       resets_at=int(dt.datetime.now(dt.UTC).timestamp()) + 7200)
                                  for m in (300, 10080)], extra_credits_reported=False)
        registry._remember_identity(self.store, aid, {**status, **changes})

    def body(self, **roles):
        return dict(version=1, revision=profiles.preferences(self.store)["revision"], roles=roles)

    def put(self, **roles):
        return profiles.preferences(self.store, self.body(**roles))

    def command(self, command, *args, data=None, code=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(sys, "stdin", StringIO(json.dumps(data))):
            self.assertEqual(cli.main([command, "--studio", str(self.root), *args]), code, err.getvalue())
        self.assertNotIn("PRIVADO", out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if not code else None


class Roles(Fixture):
    def test_defaults(self):
        self.assertIsNone(profiles.defaults({self.first: {"agent": "codex", "enabled": True}})["coordinator"])

    def test_claude_catalog(self):
        aliases = ["haiku", "opus", "sonnet"]
        fixed = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5",
                 "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
        levels = ["low", "medium", "high", "xhigh", "max", "ultracode"]
        self.assertEqual(profiles.agent_brief.TIER_MODEL, {"T0": "haiku", "T1": "haiku", "T2": "sonnet",
                                                          "T3": "sonnet", "T4": "opus", "T5": "opus"})
        contract = self.command("accounts-export")
        row = contract["accounts"][self.external]
        self.assertEqual(set(row), {"agent", "profile", "enabled", "default", "subscription_only",
                                    "models", "observation", "reason"})
        self.assertEqual(row["models"], {m: levels for m in aliases + fixed})
        self.assertEqual(row["observation"], {})
        view = profiles.preferences(self.store)
        option = next(o for o in view["options"] if o["account_id"] == self.external)
        self.assertEqual(option["models"], row["models"])
        self.assertEqual(option["aliases"], aliases)
        self.assertEqual(option["observed_models"], {})
        self.assertEqual(view["roles"]["coordinator"]["selection"], dict(self.lead, model="", effort=""))
        for model in [""] + aliases + fixed:
            with self.subTest(model=model):
                choice = dict(self.lead, model=model, effort="medium" if model else "")
                roles = dict(chat=choice, coordinator=choice, executors=[choice])
                self.put(**roles)
                path = self.root / ROLES_FILE
                before = path.read_bytes()
                restored = profiles.export(Storage(self.root), dt.datetime.now(dt.UTC))
                self.assertEqual(restored["preferences"], {"version": 1, "roles": roles})
                resolved = profiles.roles(restored)
                for item in (resolved["chat"], resolved["coordinator"], *resolved["executors"]):
                    self.assertEqual(item, {"selection": choice, "available": True, "reason": None})
                self.assertEqual(path.read_bytes(), before)

    def test_claude_unknown(self):
        for change in ({"model": "claude-opus-5-7", "effort": ""}, {"model": "fable", "effort": ""},
                       {"model": "claude-haiku-5-5", "effort": "minimal"}, {"model": ""}):
            with self.subTest(change=change), self.assertRaises(StorageError):
                self.put(coordinator=dict(self.lead, **change))
        self.assertFalse((self.root / ROLES_FILE).exists())

    def receipt(self):
        row = registry._load(self.store)["accounts"][self.external]
        owner = dict(id=self.external, profile=row["profile"], identity=row["identity"], name=row["name"])
        model = "claude-sonnet-5-6"
        usage = {model: {"outputTokens": 4}, "PRIVADO": {"inputTokens": 1}, "claude-opus-5-5": None,
                 "claude-opus-5-6": {"outputTokens": 0}, "claude-fable-5-2": {"inputTokens": True}}
        return dict(id="1" * 12, agent="claude", mode="read_only", module_id=None, task_id=None,
                    workspace="", cwd="", branch=None, resume_of=None, prompt_sha256="b" * 64, state="completed",
                    review=None, started_at=self.now.isoformat(), finished_at=self.now.isoformat(), account=owner,
                    model="sonnet", effort="", transport="native", result={"modelUsage": usage})

    def history(self, folder, runs, **changes):
        path = self.root / folder
        path.mkdir()
        if runs is not None:
            (path / agent_runtime.NAME).write_text(json.dumps(runs), encoding="utf-8")
        with self.store.stage_lock:
            index = self.store._read_index()
            entry = dict(id=folder, folder=folder, location=str(path))
            index["projects"].append({**entry, **changes})
            self.store._write_index(index)

    def test_claude_receipts(self):
        other = self.add("claude")
        run = self.receipt()
        owner, usage = run["account"], run["result"]["modelUsage"]
        model = "claude-sonnet-5-6"
        runs = [
            run, dict(run, id="2" * 12, model="opus", result={}),
            dict(run, id="3" * 12, model="haiku", account=dict(owner, identity="b" * 64)),
            dict(run, id="4" * 12, model="opus", account=dict(owner, profile="c" * 32)),
            dict(run, id="5" * 12, model="opus", state="failed"),
            dict(run, id="6" * 12, model="opus", result={"modelUsage": usage, "identity_confirmed": False})]
        self.history("fixture", runs)
        view = profiles.preferences(self.store)
        observed = {o["account_id"]: o["observed_models"] for o in view["options"] if o["agent"] == "claude"}
        self.assertEqual(observed, {self.external: {"sonnet": [model], model: [model]}, other: {}})
        self.assertNotIn("PRIVADO", json.dumps(view))
        with patch.object(self.store, "_read_index", side_effect=StorageError("índice indisponível")):
            self.assertFalse(any(o.get("observed_models") for o in profiles.preferences(self.store)["options"]))

    def test_history_index(self):
        run = self.receipt()
        self.history("empty", None)
        self.history("duplicate", [dict(run, model="opus")], id="empty")
        self.history("divergent", [dict(run, model="haiku")], location=str(self.root / "empty"))
        self.history("linked", [dict(run, model="opus")])
        self.history("valid", [run])
        link = self.root / "linked" / agent_runtime.NAME
        original = Path.is_symlink
        self.enterContext(patch.object(Path, "is_symlink", lambda p: p == link or original(p)))
        body = self.body(coordinator=self.lead)
        for method in ("GET", "PUT"):
            with self.subTest(method=method), patch.object(self.store, "_read_index", wraps=self.store._read_index) as read:
                view, status = self.request(method, body=body if method == "PUT" else None)
                self.assertEqual(status, 200)
                self.assertEqual(read.call_count, 1)
                observed = next(o["observed_models"] for o in view["options"] if o["agent"] == "claude")
                self.assertEqual(set(observed), {"sonnet", "claude-sonnet-5-6"})

    def test_malformed_history(self):
        body = self.body(coordinator=self.lead)
        run = self.receipt()
        self.history("bad", [dict(run, model="opus"), dict(run, id="2" * 12, agent=[])])
        self.history("good", [run])
        for method in ("GET", "PUT"):
            with self.subTest(method=method):
                view, status = self.request(method, body=body if method == "PUT" else None)
                self.assertEqual(status, 200)
                observed = next(o["observed_models"] for o in view["options"] if o["agent"] == "claude")
                self.assertEqual(set(observed), {"sonnet", "claude-sonnet-5-6"})
                if method == "PUT":
                    saved = self.store.read_structured_global(ROLES_FILE)
                    self.assertEqual(saved["roles"], body["roles"])
                    self.assertEqual(view["revision"], profiles.digest(saved))

    def test_invalid_history_agent(self):
        run = self.receipt()
        for agent in ([], {}, None, 1):
            with self.subTest(agent=agent), self.assertRaises(StorageError):
                agent_runtime.validate_entries([dict(run, agent=agent)])

    def test_history_storage(self):
        self.history("missing", None)
        self.assertEqual(agent_runtime._load(self.store, "missing"), [])
        (self.root / "missing" / (agent_runtime.NAME + ".bak")).write_text("[]", encoding="utf-8")
        with self.assertRaises(StorageError):
            agent_runtime._load(self.store, "missing")
        self.assertEqual(list(self.store.iter_optional_structured(agent_runtime.NAME)), [])
        with self.assertRaises(StorageError):
            list(self.store.iter_optional_structured("../" + ROLES_FILE))

    def test_observation(self):
        saved = registry._load(self.store)["accounts"][self.first]["last_verification"]
        sample = profiles.observation(saved)
        self.assertEqual(set(sample), {"5h", "week", "observed_at"})
        self.assertEqual(sample["week"]["remaining_percent"], 85)
        self.assertEqual(sample["observed_at"], saved["verified_at"])
        self.assertFalse(profiles.observation(dict(saved, limits=saved["limits"] * 2)))

    def test_contract(self):
        self.assertEqual(profiles.digest({"b": 1, "a": 2}), profiles.digest({"a": 2, "b": 1}))
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        data = self.command("accounts-export")
        self.assertEqual(data, profiles.export(self.store, self.now))
        self.assertEqual(data["version"], 1)
        self.assertEqual(set(data), {"version", "accounts", "preferences", "sha256"})
        self.assertNotIn("a" * 64, json.dumps(data))
        self.assertNotIn(str(self.root), str(data))
        self.assertEqual(set(accounts.homes(self.store, data)), {self.first})
        reported = data.pop("sha256")
        self.assertEqual(reported, hashlib.sha256(json.dumps(data, separators=(",", ":"), sort_keys=True).encode()).hexdigest())
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)
        data["sha256"] = reported
        data["accounts"][self.first]["enabled"] = False
        with self.assertRaises(ValueError):
            accounts.homes(self.store, data)
        self.allow(self.first, enabled=False)
        self.assertNotEqual(reported, self.command("accounts-export")["sha256"])

    def test_independent_restart(self):
        original = (self.root / registry.NAME).read_bytes()
        initial = profiles.preferences(self.store)
        self.assertEqual(initial["roles"]["chat"]["selection"]["agent"], "ollama")
        self.assertEqual(initial["roles"]["coordinator"]["selection"]["agent"], "claude")
        self.assertEqual(len(initial["roles"]["executors"]), 2)
        self.assertFalse((self.root / ROLES_FILE).exists())
        workers = [dict(self.chat, effort="low"), self.lead]
        self.put(coordinator=self.lead, executors=workers)
        saved = self.put(chat=self.chat)
        registry._AUTH.clear()
        restored = profiles.preferences(Storage(self.root))
        self.assertEqual(saved, restored)
        self.assertTrue(restored["roles"]["chat"]["available"])
        self.assertEqual(restored["roles"]["chat"]["selection"], self.chat)
        self.assertEqual(restored["roles"]["coordinator"]["selection"], self.lead)
        self.assertEqual([e["selection"] for e in restored["roles"]["executors"]], workers)
        self.assertEqual(self.put(coordinator=self.chat)["roles"]["chat"], restored["roles"]["chat"])
        self.assertEqual((self.root / registry.NAME).read_bytes(), original)
        self.assertNotIn("PRIVADO", (self.root / ROLES_FILE).read_text())
        self.assertNotIn("PRIVADO", (self.root / CAPABILITIES_FILE).read_text())

    def test_capability_and_revision(self):
        pending = self.body(coordinator=self.lead)
        self.put(chat=self.chat)
        with self.assertRaises(FieldError):
            profiles.preferences(self.store, pending)
        for change in ({"effort": "medium"}, {"model": "other"}, {"agent": "claude"},
                       {"model": "", "effort": "low"}, {"effort": 1}, {"raw": "PRIVADO"}):
            with self.subTest(change=change), self.assertRaises(StorageError):
                self.put(chat={**self.chat, **change})
        with self.assertRaises(StorageError):
            self.put(executors=[self.chat, self.chat])
        with self.assertRaises(StorageError):
            self.put(other=self.chat)
        with self.assertRaises(StorageError):
            self.put(coordinator=dict(self.lead, effort="minimal"))
        with self.assertRaises(StorageError):
            profiles.preferences(self.store, dict(pending, version=True))
        for agent in profiles.PENDING:
            choice = dict(agent=agent, account_id=agent, model="", effort="")
            self.assertFalse(self.put(executors=[choice])["roles"]["executors"][0]["available"])
        self.assertEqual(self.put(executors=[])["roles"]["executors"], [])

    def test_absence_and_local(self):
        self.put(chat=self.chat, coordinator=self.lead)
        del self.clis["claude"]
        current = profiles.preferences(self.store)["roles"]
        self.assertFalse(current["coordinator"]["available"])
        self.assertTrue(current["chat"]["available"])
        self.clis.clear()
        local = dict(agent="ollama", account_id="local", model="tiny:1", effort="")
        with self.assertRaises(StorageError):
            self.put(chat=local)
        with patch.object(local_model_discovery, "probe_local_model", return_value={"models": ["tiny:1"]}):
            view = profiles.preferences(self.store, self.body(chat=local), probe_local=True)
            self.assertTrue(view["roles"]["chat"]["available"])
            with self.assertRaises(StorageError):
                profiles.preferences(self.store, self.body(coordinator=local), probe_local=True)
        status = profiles.preferences(self.store)["roles"]["chat"]
        self.assertFalse(status["available"])
        self.assertEqual(status["selection"], local)
        self.assertTrue(status["reason"])

    def test_revoke_and_identity(self):
        self.put(chat=self.chat, coordinator=self.lead)
        for enabled, subscription in ((False, True), (True, False)):
            self.allow(self.first, enabled, subscription)
            status = profiles.preferences(self.store)["roles"]
            self.assertFalse(status["chat"]["available"])
            self.assertTrue(status["coordinator"]["available"])
            with self.assertRaises(StorageError):
                self.put(chat=self.chat)
        self.allow(self.first)
        registry.acquire(self.store, self.first, "codex")
        try:
            self.assertFalse(profiles.preferences(self.store)["roles"]["chat"]["available"])
        finally:
            registry.release(self.store, self.first)
        self.confirm(self.first, _identity="b" * 64)
        self.allow(self.first)
        self.assertIn("Identidade", profiles.preferences(self.store)["roles"]["chat"]["reason"])

    def test_extra_expiration_and_stamp(self):
        self.put(chat=self.chat)
        later = self.now + dt.timedelta(seconds=600)
        self.assertFalse(profiles.roles(profiles.export(self.store, later))["chat"]["available"])
        self.confirm(self.first, extra_credits_reported=True)
        registry._AUTH.clear()
        self.assertFalse(profiles.preferences(self.store)["roles"]["chat"]["available"])
        self.confirm(self.first)
        self.assertTrue(profiles.preferences(self.store)["roles"]["chat"]["available"])
        Path(self.clis["codex"]).write_bytes(b"changed")
        self.assertFalse(profiles.preferences(self.store)["roles"]["chat"]["available"])
        self.confirm(self.first, limits=[])
        self.assertIn("Franquia", profiles.preferences(self.store)["roles"]["chat"]["reason"])
        self.confirm(self.first)
        self.sample.return_value = {**HEALTHY, "ram_mib": 1}
        self.assertIn("Recursos", profiles.preferences(self.store)["roles"]["chat"]["reason"] or "")

    def test_recovery_and_kernel(self):
        self.put(chat=self.chat)
        self.put(coordinator=self.lead)
        path = self.root / ROLES_FILE
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(StorageError):
            profiles.preferences(self.store)
        self.store.recover_json(ROLES_FILE, confirm=True)
        self.assertEqual(profiles.preferences(self.store)["roles"]["chat"]["selection"], self.chat)
        path.write_text('{"schema_version":2,"data":{"version":2,"roles":{}}}', encoding="utf-8")
        with self.assertRaises(StorageError):
            self.store.recover_json(ROLES_FILE, confirm=True)
        self.store.kernel.close_admissions()
        with self.assertRaises(KernelError):
            profiles.preferences(self.store)

    def request(self, method, authorized=True, host="127.0.0.1", peer="127.0.0.1", body=None):
        from app import server
        handler = SimpleNamespace(path="/api/preferences/roles", command=method, _body=body, headers={},
                                  server=SimpleNamespace(server_address=(host, 0)), client_address=(peer, 1))
        with patch.object(server, "storage", self.store), patch.object(local_server, "owner_authorized", return_value=authorized):
            return server.Handler._dispatch_api(handler)

    def test_window_roles(self):
        from email.message import Message
        from app import server
        from app.lia import windows_consent

        window = server.DesktopSession(self.root)
        window.credential = object()
        self.enterContext(patch.object(local_server, "owner_credential", return_value=window.credential))
        self.enterContext(patch.object(server, "storage", self.store))
        native = self.enterContext(patch.object(windows_consent, "confirm_in_window", return_value=None))
        self.addCleanup(window.close)
        headers = Message()
        headers["Cookie"] = window.cookie_name + "=" + window.issue(1)
        host = SimpleNamespace(server_address=("127.0.0.1", 0), desktop_session=window)

        def call(body=None, code=200, *, path="/api/preferences/roles", method=None):
            handler = SimpleNamespace(path=path, command=method or ("PUT" if body is not None else "GET"),
                                      _body=body, headers=headers, server=host, client_address=("127.0.0.1", 1))
            result, status = server.Handler._dispatch_api(handler)
            self.assertEqual(status, code, result)
            return result

        def approve(preview):
            self.assertEqual(preview["state"], "preview")
            ticket = window.request({k: preview[k] for k in ("action", "subject_digest")})
            thread = window._prompt
            if thread:
                thread.join(3)
            self.assertEqual(window.status(ticket["id"])["state"], "approved")
            return ticket["id"]

        revision = call()["revision"]
        body = dict(version=1, revision=revision, roles=dict(chat=self.chat, coordinator=self.lead,
                                                            executors=[self.chat, self.lead]))
        call(dict(body, roles=dict(chat=dict(self.chat, model="inexistente"))), 400)
        call(dict(body, roles=dict(executors=[self.chat, self.chat])), 400)
        self.assertEqual(call(dict(body, roles={}))["revision"], revision)
        self.assertFalse(window._tickets)
        preview = call(body)
        self.assertEqual(preview["action"], "role_preferences")
        self.assertEqual(call()["revision"], revision)
        cid = approve(preview)
        message = native.call_args.args[1]
        self.assertIsInstance(message, windows_consent.ScrollableMessage)
        for fragment in ("Principal / chat", "Coordenador", "Executores", "Antes", "Depois",
                         "NOME_PRIVADO", "fixture", "sonnet", "alto", "médio"):
            self.assertIn(fragment, message)
        approved = dict(body, consent_id=cid)
        call(dict(approved, roles=dict(chat=self.chat)), 403)
        call(dict(approved, roles={}), 403)
        saved = call(approved)
        self.assertEqual(window.status(cid)["state"], "expired")
        self.assertEqual(saved["roles"]["chat"]["selection"], self.chat)
        self.assertEqual(len(saved["roles"]["executors"]), 2)
        call(approved, 409)
        same = dict(body, revision=saved["revision"])
        self.assertEqual(call(same)["revision"], saved["revision"])
        self.assertEqual(len(window._tickets), 1)
        native.assert_called_once()
        update = dict(same, roles=dict(chat=None))
        call(dict(update, consent_id=cid), 403)
        other = approve(call(update))
        self.put(coordinator=None)
        call(dict(update, consent_id=other), 409)
        self.assertEqual(call()["roles"]["chat"]["selection"], self.chat)
        expanded = [dict(self.chat, account_id=self.add("codex")) for _ in range(9)]
        long_update = self.body(executors=expanded)
        long_id = approve(call(long_update))
        summary = native.call_args.args[1]
        self.assertIsInstance(summary, windows_consent.ScrollableMessage)
        self.assertGreater(summary.count("\n"), 32)
        for choice in expanded:
            self.assertIn(choice["account_id"][:8], summary)
        self.assertEqual(len(call(dict(long_update, consent_id=long_id))["roles"]["executors"]), 9)

        path = "/api/setup/accounts/create"
        new = dict(agent="codex", name="Teste")
        count = len(registry._load(self.store)["accounts"])
        call(new, 403, path="/api/agent-accounts", method="POST")
        with patch.object(server, "_bearer", return_value=True):
            preview = call(new, path=path, method="POST")
        self.assertEqual(len(registry._load(self.store)["accounts"]), count)
        self.assertEqual(preview["action"], "create_account")
        approved = dict(new, consent_id=approve(preview))
        self.assertEqual(call(approved, 201, path=path, method="POST")["name"], "Teste")
        call(approved, 403, path=path, method="POST")

    def test_registry_rollback(self):
        def check():
            data = self.store.read_structured_global(registry.NAME)
            validate_1f61d49(data)
            return data["accounts"]

        aid = registry.create(self.store, {"agent": "codex", "name": "Nova"})["id"]
        self.assertFalse(check()[aid]["subscription_only"])
        self.allow(aid)
        self.assertTrue(check()[aid]["subscription_only"])
        with patch.object(registry, "_capture", side_effect=AssertionError("CLI")):
            registry.operate(self.store, aid, "logout", {"confirm": True}, self.clis)
        self.assertFalse(check()[aid]["subscription_only"])
        self.assertNotIn(aid, self.dates())

        registry._default_profile("claude").mkdir()
        window = SimpleNamespace(ref_key=b"fixture", account_consent=lambda *_: lambda *_: None)
        candidate = next(c for c in registry.discoverable(self.store, window.ref_key) if c["agent"] == "claude")
        status = dict(state="connected", _identity="c" * 64, _cli_stamp=registry._executable_stamp(self.clis["claude"]))
        with patch.object(registry, "probe", return_value=status):
            linked, code = registry.adopt(self.store, dict(name="Vínculo", ref=candidate["ref"]), self.clis, window, None)
        self.assertEqual(code, 201)
        self.assertIn("external", check()[linked["id"]])
        self.assertEqual(self.dates()[linked["id"]], linked["declared_at"])
        registry.operate(self.store, linked["id"], "remove", {"confirm": True}, self.clis)
        self.assertNotIn(linked["id"], check())
        self.assertNotIn(linked["id"], self.dates())

    def dates(self):
        return json.loads((self.store.projects_dir / registry.DECLARATIONS).read_text(encoding="utf-8"))["dates"]

    def test_edit_cannot_erase_inline_date_after_failed_migration(self):
        data = self.store.read_structured_global(registry.NAME)
        stamp = "2026-10-01T11:50:00+00:00"
        data["accounts"][self.first]["declared_at"] = stamp
        self.store.write_structured_global(registry.NAME, data)
        original = (self.root / registry.NAME).read_bytes()
        with patch.object(registry, "_declarations", return_value=None):
            self.assertEqual(registry._load(self.store)["accounts"][self.first]["declared_at"], stamp)
            with self.assertRaisesRegex(StorageError, "datas"):
                self.allow(self.external, enabled=False)
            self.assertEqual((self.root / registry.NAME).read_bytes(), original)
        self.allow(self.external, enabled=False)
        self.assertEqual(self.dates()[self.first], stamp)

    def test_cli_references_hide_paths_and_resolve_only_current_candidates(self):
        from app import server
        with patch("app.lia.project_folders.inside_worktree", return_value=False):
            pid = self.store.create_project("Atlas", project_type="app")["id"]
        handler = SimpleNamespace(server=SimpleNamespace(server_address=("127.0.0.1", 0)),
                                  client_address=("127.0.0.1", 0))
        self.enterContext(patch.object(server, "storage", self.store))
        Path(self.clis["codex"]).chmod(0o700)
        other = self.temp / "other" / "codex.exe"
        other.parent.mkdir()
        other.touch(mode=0o700)
        agent = dict(executable=str(other), billing="subscription", max_budget_usd=1, timeout_s=120, model="")
        config = dict(enabled=False, agents={"codex":agent}, edit_roots=[], read_roots=[])
        self.store.write_history(pid, agent_runtime.CONFIG, config)
        with (patch.object(registry, "_cli_version", return_value=None),
              patch.object(agent_runtime, "_npm_executables", return_value=[])):
            public = server.api_projects(handler, pid, ["agent-runtime"], "GET", {}, {})
        self.assertNotIn(self.temp.name, json.dumps(public))
        cli = public["codex_cli"]
        self.assertNotEqual(cli["configured"]["ref"], cli["detected"]["ref"])
        self.assertEqual(public["agents"]["codex"]["executable"], cli["configured"]["ref"])
        ref = public["candidates"]["codex"]
        self.assertEqual(ref, cli["detected"]["ref"])
        body = dict(config, confirm=True, agents={"codex":dict(agent, executable=ref)})
        with patch.object(agent_runtime, "discover_clis", return_value={}), self.assertRaises(StorageError):
            agent_runtime.save_config(self.store, pid, body)
        saved = server.api_projects(handler, pid, ["agent-runtime"], "PUT", body, {})
        self.assertEqual(saved["agents"]["codex"]["executable"], ref)
        self.assertNotIn(self.temp.name, json.dumps(saved))
        self.assertEqual(agent_runtime.get_contract(self.store, pid)["agents"]["codex"]["executable"], self.clis["codex"])

    def test_development_registry_migration(self):
        data = self.store.read_structured_global(registry.NAME)
        stamp = "2026-10-01T11:50:00+00:00"
        data["accounts"][self.first]["declared_at"] = stamp
        self.store.write_structured_global(registry.NAME, data)
        with self.assertRaises(StorageError):
            validate_1f61d49(data)
        original = (self.root / registry.NAME).read_bytes()
        def refuse_dates(path, committed):
            if path.name == registry.DECLARATIONS:
                raise OSError("indisponível")
        self.store.set_write_hook(refuse_dates)
        self.assertEqual(registry._load(self.store)["accounts"][self.first]["declared_at"], stamp)
        self.assertEqual((self.root / registry.NAME).read_bytes(), original)
        self.store.set_write_hook(None)
        self.assertEqual(registry._load(self.store)["accounts"][self.first]["declared_at"], stamp)
        self.assertEqual((self.root / (registry.NAME + ".bak")).read_bytes(), original)
        validate_1f61d49(self.store.read_structured_global(registry.NAME))
        self.assertEqual(self.dates()[self.first], stamp)
        self.assertIn(self.external, self.dates())

    def test_optional_dates(self):
        path = self.store.projects_dir / registry.DECLARATIONS
        dates = self.dates()
        path.unlink()
        for payload in (None, "{", "[]", json.dumps({"version": 2, "dates": dates}),
                        json.dumps({"version": 1, "dates": {self.first: "inválida"}})):
            if payload is not None:
                path.write_text(payload, encoding="utf-8")
            rows = registry.list_accounts(self.store, self.clis)["accounts"]
            self.assertEqual({a["id"] for a in rows}, {self.first, self.external})
            self.assertTrue(all(a["subscription_only"] and "declared_at" not in a for a in rows))

    def test_declaration_write_failure(self):
        self.allow(self.first, subscription=False)
        before = self.dates()

        def reject_date(path, committed):
            if path.name == registry.DECLARATIONS:
                self.assertTrue(self.store.stage_lock.held_by_me())
                raise OSError("escrita indisponível")

        self.store.set_write_hook(reject_date)
        updated = registry.update(self.store, self.first, dict(name="Nova", enabled=True, default=False,
                                                               subscription_only=True))
        self.assertTrue(updated["subscription_only"])
        self.assertNotIn("declared_at", updated)
        self.assertEqual(self.dates(), before)
        validate_1f61d49(self.store.read_structured_global(registry.NAME))

    def test_declaration_date(self):
        def read():
            return registry._load(self.store)["accounts"][self.first]
        stamp = read()["declared_at"]
        self.assertIsNotNone(registry._auth_date(stamp))
        public = registry.list_accounts(self.store, self.clis)["accounts"]
        self.assertEqual(next(a for a in public if a["id"] == self.first)["declared_at"], stamp)
        self.allow(self.first)
        self.assertEqual(read()["declared_at"], stamp)
        self.allow(self.first, subscription=False)
        self.assertNotIn("declared_at", read())
        self.assertNotIn(self.first, self.dates())
        self.allow(self.first)
        self.confirm(self.first, _identity="b" * 64)
        self.assertFalse(read()["subscription_only"])
        self.assertNotIn("declared_at", read())
        self.assertNotIn(self.first, self.dates())

    def test_http(self):
        from app import server
        request = self.request
        for method in ("GET", "PUT"):
            self.assertTrue(headless.coordinator_route(method, ["api", "preferences", "roles"]))
            self.assertEqual(request(method, authorized=False)[1], 403)
            self.assertEqual(request(method, host="0.0.0.0")[1], 403)
            self.assertEqual(request(method, peer="192.0.2.1")[1], 403)
        self.assertFalse(headless.coordinator_route("POST", ["api", "preferences", "roles"]))
        body = self.body(chat=self.chat)
        self.assertEqual(request("PUT", body=body)[1], 200)
        self.assertEqual(request("GET")[0]["roles"]["chat"]["selection"], self.chat)
        self.assertEqual(request("PUT", body=body)[1], 409)
        self.assertEqual(request("PUT", body=dict(body, other=True))[1], 400)
        for odd in ("/api//preferences/roles", "/api/preferences//roles/"):
            hidden = SimpleNamespace(path=odd, headers={}, wfile=BytesIO(), send_response=lambda *_: None,
                                     send_header=lambda *a: sent.append(a), end_headers=lambda: None)
            sent = []
            server._send_json(hidden, {})
            self.assertIn(("Cache-Control", "no-store"), sent)
            raw = b'{"version":1,"roles":{},"roles":{}}'
            twin = SimpleNamespace(path=odd, headers={"Content-Length": str(len(raw))}, rfile=BytesIO(raw))
            with self.assertRaises(StorageError):
                server._read_body(twin)
        raw = b'{"version":1,"roles":{},"roles":{}}'
        duplicate = SimpleNamespace(path="/api/preferences/roles", headers={"Content-Length": str(len(raw))}, rfile=BytesIO(raw))
        with self.assertRaises(StorageError):
            server._read_body(duplicate)

    def test_cli(self):
        self.assertEqual(self.command("roles-get")["configured"], [])
        body = self.body(coordinator=self.lead)
        with patch.object(alethe, "is_worker", return_value=True):
            self.command("roles-put", "--apply", data=body, code=2)
        with patch.object(alethe, "is_worker", return_value=False):
            self.command("roles-put", data=body, code=2)
            with local_server.claim(self.root, ("127.0.0.1", 0)):
                self.command("roles-put", "--apply", data=body, code=2)
            result = self.command("roles-put", "--apply", data=body)
            self.assertEqual(result["roles"]["coordinator"]["selection"], self.lead)
            (self.root / ROLES_FILE).write_text("{}", encoding="utf-8")
            self.assertEqual(self.command("roles-recover", "--apply"), result)


@unittest.skipUnless(SCRIPT, "integração com distribuição conferida por SHA")
class Projection(Fixture):
    def setUp(self):
        super().setUp()
        self.api = alethe.load(Path(SCRIPT))
        self.directory = self.temp / "queue"
        self.directory.mkdir()
        (self.directory / ".queue.lock").touch()
        self.ids = [self.first] + [self.add("codex") for _ in range(3)]
        self.now = dt.datetime.now(dt.UTC)
        self.labels = dict(zip(policy.PRIMARY, reversed(self.ids)))
        paths = accounts.homes(self.store, profiles.export(self.store, self.now))
        self.mapping = {label: paths[aid] for label, aid in self.labels.items()}
        self.map = self.directory / accounts.MAP
        self.map.write_text(json.dumps(self.mapping), encoding="utf-8")
        self.raw_map = self.map.read_bytes()
        self.path = self.temp / "policy.json"
        self.config = {"version": 1, "profiles": {label: dict(allowed=True, billing="subscription", credits=False)
                                                  for label in policy.PRIMARY}}
        self.source = self.directory / "queue.json"
        self.tasks = {"plan": task("plan", heavy=False, env={}, codex_homes=list(self.mapping.values())),
                      "bad": task("bad", state="failed", attempts=1)}
        self.source.write_text(json.dumps({"version": 1, "tasks": self.tasks}), encoding="utf-8")
        self.before = self.source.read_bytes()
        self.enterContext(patch.object(self.api.Queue, "save", side_effect=AssertionError("save")))
        self.enterContext(patch.object(self.api.Queue, "dispatch", side_effect=AssertionError("dispatch")))
        self.enterContext(patch.object(alethe, "is_worker", return_value=False))

    def run_pass(self, command="plan", **kwargs):
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        return alethe.execute(self.api, self.directory, command, studio=self.root, path=self.path,
                              sample=self.sample, clock=lambda: self.now, **kwargs)

    def test_migration(self):
        preview = self.run_pass("accounts-migrate")
        self.assertTrue(preview["dry_run"])
        self.assertFalse(accounts.adopted(self.directory))
        self.assertEqual(self.map.read_bytes(), self.raw_map)
        result = self.run_pass("accounts-migrate", apply=True)
        self.assertEqual(result["sha256"], preview["sha256"])
        self.assertEqual(result["sha256"], self.run_pass("accounts-check")["sha256"])
        self.assertEqual(accounts.read(self.map), self.mapping)
        self.assertEqual(self.api.account_labels(self.directory), {Path(v): k for k, v in self.mapping.items()})
        self.assertEqual((self.directory / accounts.BACKUP).read_bytes(), self.raw_map)
        self.assertEqual(accounts.read(self.directory / accounts.LINK)["bindings"], self.labels)
        self.assertEqual(self.source.read_bytes(), self.before)
        with self.assertRaises(ValueError):
            self.run_pass("accounts-migrate", apply=True)
        self.assertEqual(self.run_pass("quota")["status"]["P4"], "observada")
        with self.assertRaises(ValueError):
            self.run_pass("quota", apply=True)
        with self.assertRaises(ValueError):
            telemetry.generate(self.api, self.api.Queue(self.directory, read_only=True), self.config, self.now)

    def test_divergence(self):
        self.run_pass("accounts-migrate", apply=True)
        self.map.write_text(json.dumps({**self.mapping, "P1": self.mapping["P2"]}), encoding="utf-8")
        for name in ("accounts-check", "accounts-derive", "plan", "digest", "admit"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.run_pass(name)
        self.assertEqual(self.source.read_bytes(), self.before)
        (self.directory / accounts.LINK).unlink()
        with self.assertRaises(ValueError):
            self.run_pass()

    def test_rotation(self):
        initial = self.run_pass("accounts-migrate", apply=True)
        data = registry._load(self.store)
        data["accounts"][self.first]["profile"] = "f" * 32
        registry._save(self.store, data)
        with self.assertRaises(ValueError):
            self.run_pass("accounts-check")
        refreshed = self.run_pass("accounts-derive", apply=True)
        self.assertNotEqual(initial["sha256"], refreshed["sha256"])
        self.assertEqual(self.run_pass("accounts-check")["sha256"], refreshed["sha256"])
        self.assertNotEqual(self.mapping["P4"], accounts.read(self.map)["P4"])

    def test_bad_inputs(self):
        self.map.write_text('{"P1":"a","P1":"b"}')
        with self.assertRaises(ValueError):
            accounts.read(self.map)
        self.map.write_text(json.dumps({"P1": str(self.temp / "unknown")}))
        with self.assertRaises(ValueError):
            self.run_pass("accounts-migrate", apply=True)
        self.map.write_text(json.dumps({"P1": self.mapping["P1"], "P2": self.mapping["P1"]}))
        with self.assertRaises(ValueError):
            self.run_pass("accounts-migrate", apply=True)
        self.assertFalse((self.directory / accounts.BACKUP).exists())

    def test_consumers(self):
        self.put(chat=self.lead, coordinator=self.lead, executors=[self.chat])
        self.run_pass("accounts-migrate", apply=True)
        (self.directory / telemetry.FILE).write_text("INVALID")
        preview = self.run_pass()
        self.assertEqual(preview["proposals"], {"plan": "P4"})
        self.assertEqual(preview["executors"], {"plan": self.chat})
        self.assertEqual(preview["waiting"]["plan"], "runtime_desligado")
        self.assertEqual(self.run_pass("digest")["coordinator"]["selection"], self.lead)
        fixed = dict(self.lead, model="claude-opus-5-6")
        self.put(coordinator=fixed)
        self.assertEqual(self.run_pass("digest")["coordinator"]["selection"], fixed)
        self.config["deny"] = ["P4"]
        self.assertFalse(self.run_pass()["proposals"])
        self.put(coordinator=self.chat)
        lead = self.run_pass("digest")["coordinator"]
        self.assertFalse(lead["available"])
        self.assertEqual(lead["reason"], "revogada")
        self.config["deny"] = []
        self.assertTrue(self.run_pass("digest")["coordinator"]["available"])
        self.allow(self.first, enabled=False)
        self.assertFalse(self.run_pass()["proposals"])
        self.allow(self.first)
        self.sample.return_value = dict(HEALTHY, ram_mib=500)
        self.assertFalse(self.run_pass()["proposals"])
        self.assertFalse(self.run_pass("digest")["coordinator"]["available"])
        self.sample.return_value = HEALTHY
        self.now += dt.timedelta(seconds=601)
        self.assertFalse(self.run_pass()["proposals"])
        self.assertEqual(self.source.read_bytes(), self.before)

    def test_lease_and_cli(self):
        self.run_pass("plan")
        args = ("--dir", str(self.directory), "--policy", str(self.path))
        with patch.object(alethe, "load", return_value=self.api):
            self.source.write_text(json.dumps({"version": 1, "tasks": self.tasks, "gate_lease": {"id": "busy"}}))
            self.command("accounts-migrate", *args, "--apply", code=2)
            self.assertFalse(accounts.adopted(self.directory))
            self.source.write_bytes(self.before)
            adopted = self.command("accounts-migrate", *args, "--apply")
            self.assertEqual(adopted["sha256"], self.command("accounts-check", *args)["sha256"])
            self.assertEqual(self.source.read_bytes(), self.before)
            link = accounts.read(self.directory / accounts.LINK)
            link["bindings"]["P1"], link["bindings"]["P2"] = link["bindings"]["P2"], link["bindings"]["P1"]
            (self.directory / accounts.LINK).write_text(json.dumps(link))
            self.command("accounts-derive", *args, "--apply", code=2)

    def test_gate_rechecks_studio(self):
        self.config["tasks"] = {"check": {"gate": "check", "profiles": ["P4"]}}
        self.run_pass("accounts-migrate", apply=True)
        gate = {"min_memory_mib": 1, "heavy_lock": "fixture"}

        def fixture(api, directory, revalidate):
            row = task("check", kind="gate", heavy=True)
            def prepare(item, allowlist):
                self.assertEqual(queue.account, "P4")
                self.assertTrue(revalidate(queue, item, gate))
                self.allow(self.first, subscription=False)
                self.assertFalse(revalidate(queue, item, gate))
            queue = SimpleNamespace(directory=directory, tasks={"check": row}, data={},
                                    tick=lambda **kw: None, remember_heavy_lock=lambda _: None, dispatch_gate=prepare)
            return queue

        with (self.api.queue_lock(self.directory, timeout=5),
              patch.object(alethe, "_gate_queue", side_effect=fixture),
              patch.object(alethe.dispatcher, "guard"),
              patch.object(planning, "local_gate", return_value=gate),
              patch.object(self.api, "gate_headroom", return_value=False)):
            record = alethe._tick(self.api, self.directory, self.path, None, self.sample, lambda: self.now)
        self.assertEqual(record["model_calls"], 0)
        self.assertEqual(record["dispatched"], [])
        self.assertEqual(record["waiting"]["check"], "politica_alterada")
        self.assertEqual(self.source.read_bytes(), self.before)

    def test_budget_and_usage(self):
        self.put(executors=[self.chat])
        self.run_pass("accounts-migrate", apply=True)
        rule = {"budget": {"maxEstimatedPromptTokens": 10}}
        self.config["tasks"] = {"plan": rule}
        self.assertEqual(self.run_pass()["waiting"]["plan"], "agent_budget_unknown")
        rule["estimated_prompt_tokens"] = 11
        self.assertEqual(self.run_pass()["waiting"]["plan"], "agent_budget_prompt")
        rule["estimated_prompt_tokens"] = 10
        self.assertTrue(self.run_pass()["proposals"])
        self.assertEqual(planning.budget_reason(task("A", attempts=1), {"budget": {"maxCalls": 1}}), "agent_budget_calls")
        key = "codex-" + self.api.profile_key(Path(self.mapping["P4"]))[:16]
        self.tasks["bad"]["history"] = [{"event": "dispatch", "profile": key, "at": (self.now + dt.timedelta(seconds=1)).isoformat()}]
        self.source.write_text(json.dumps({"version": 1, "tasks": self.tasks}), encoding="utf-8")
        self.assertFalse(self.run_pass()["proposals"])


if __name__ == "__main__":
    unittest.main()
