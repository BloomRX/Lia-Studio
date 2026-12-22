"""Fluxo desktop com HTTP local, perfis descartáveis e confirmações simuladas."""
import http.client
import io
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from textwrap import dedent
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
ENTRY = "tests/p05/test_desktop_flow.py"
sys.path.insert(0, str(ROOT))
from app import server
from app.lia import (agent_accounts as accounts, agent_runtime as runtime, consent_text, desktop_session, engine_process,
                     headless, local_server, profile_lock, windows_consent)
from app.lia.env_contract import Profile, env_for
from app.lia import consent_monitor
from app.lia.kernel import Kernel
from app.lia.storage import Storage, StorageError, resolve_root
import desktop
from tools import sonda_consentimento as probe


def child_check(port, profile):
    # A real, supervised child with an agent environment. Even a forged Origin
    # must not let it open a prompt or modify preferences.
    host = f"http://127.0.0.1:{port}"
    for uri, body in (("/api/consents", {"action": "adopt_account", "subject_digest": "a" * 64}),
                      ("/api/headless/development-policy", {"confirm": True}),
                      ("/api/setup/accounts/adopt", {})):
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            client.request("POST", uri, json.dumps(body), {"Origin": host})
            if client.getresponse().status != 403:
                return 1
        finally:
            client.close()
    return 0 if profile_lock.busy(Path(profile)) else 2


def redirect(path, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


def unredirect(path):
    path.rmdir() if os.name == "nt" else path.unlink()


class Flow(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root), APPDATA=str(self.home),
                                     NVM_HOME="", NVM_SYMLINK="", PATH=str(self.root)))
        self.enterContext(patch.object(accounts, "_AUTH", {}))
        self.store = Storage(self.root / "store")
        self.enterContext(patch.object(server, "storage", self.store))
        self.enterContext(patch.object(server.resource_admission, "configure"))
        self.confirm = self.enterContext(patch.object(windows_consent, "confirm_in_window", return_value=None))
        self.status = self.enterContext(patch.object(accounts, "_codex_status", side_effect=lambda *a: {
            "state": "connected", "plan": "plus", "_subject": "fixture@example.invalid"}))
        self.enterContext(patch.object(accounts, "_claude_status", side_effect=AssertionError("CLI inesperado")))
        self.enterContext(patch.object(accounts, "_capture", side_effect=AssertionError("processo inesperado")))
        self.exe = self.root / "codex.exe"
        self.exe.write_bytes(b"fixture")
        self.exe.chmod(0o700)
        self.profile = self.home / ".codex"
        self.profile.mkdir()
        self.http = self.enterContext(server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        self.origin = f"http://127.0.0.1:{self.http.server_port}"
        self.window = self.http.desktop_session = desktop_session.DesktopSession(self.store.projects_dir)
        self.addCleanup(self.window.close)
        self.verifier = self.store.projects_dir / local_server.OWNER_VERIFIER
        with local_server.claim(self.store.projects_dir, self.http.server_address):
            server.configure_local_runtime(self.http, "127.0.0.1")
        self.token = self.window.issue(123)
        self.cookie = self.window.cookie_name + "=" + self.token
        self.thread = threading.Thread(target=self.http.serve_forever, args=(.01,), daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.http.shutdown)

    def call(self, path, body=None, *, method=None, window=True, headers=None, code=200):
        client = http.client.HTTPConnection(*self.http.server_address, timeout=5)
        try:
            fields = {"Cookie": self.cookie, "Origin": self.origin} if window else {}
            fields.update(headers or {})
            client.request(method or ("GET" if body is None else "POST"), path,
                           json.dumps(body) if body is not None else None, fields)
            response = client.getresponse()
            raw = response.read()
            self.assertNotIn(self.token.encode(), raw)
            self.assertFalse(response.getheader("Set-Cookie"))
            self.assertEqual(response.status, code, (path, raw[:300]))
            return json.loads(raw)
        finally:
            client.close()

    def approve(self, preview, expected="approved"):
        request = {key: preview[key] for key in ("action", "subject_digest")}
        result = self.call("/api/consents", request)
        self.assertEqual(result["state"], "pending")
        self.call("/api/consents", request, code=403)
        for _ in range(100):
            state = self.call("/api/consents/" + result["id"])["state"]
            if state != "pending":
                break
            time.sleep(.01)
        self.assertEqual(state, expected)
        return result["id"]

    def choice(self):
        data = self.call("/api/setup")
        choice, = data["discoverable_accounts"]
        self.assertEqual(set(choice), {"agent", "ref", "label", "busy"})
        return {"ref": choice["ref"], "name": "Conta A"}

    def inspect_account(self, data):
        route = "/api/setup/accounts/adopt"
        check = self.call(route, data)
        self.assertEqual(check["action"], "inspect_account")
        self.status.assert_not_called()
        cid = self.approve(check)
        preview = self.call(route, {**data, "consent_id": cid})
        self.assertEqual(preview["action"], "adopt_account")
        self.call(route, {**data, "consent_id": cid}, code=403)
        return preview

    def adopt(self):
        data = self.choice()
        preview = self.inspect_account(data)
        self.assertEqual(preview["state"], "preview")
        self.assertNotIn("fixture@", str(preview))
        self.assertEqual(accounts._load(self.store), {"accounts": {}})
        cid = self.approve(preview)
        result = self.call("/api/setup/accounts/adopt", {**data, "consent_id": cid}, code=201)
        self.assertEqual(self.call("/api/consents/" + cid)["state"], "expired")
        self.assertIn(preview["subject_digest"], self.confirm.call_args.args[1])
        return result["id"]

    def test_no_implicit_probe_or_adoption(self):
        route = "/api/setup/accounts/adopt"
        body = self.choice()
        check = self.call(route, body)
        self.approve(check)
        newer = self.call(route, body)
        self.assertEqual(newer["action"], "inspect_account")
        self.status.assert_not_called()
        preview = self.call(route, {**body, "consent_id": self.approve(newer)})
        self.approve(preview)
        self.assertEqual(self.call(route, body)["state"], "preview")
        self.status.assert_called_once()
        self.assertFalse(accounts._load(self.store)["accounts"])

    def test_desktop_v2_and_prior_v3(self):
        record = json.loads(self.verifier.read_bytes())
        self.assertEqual(record["version"], 2)
        record.update(version=3, generation="4" * 32)
        self.verifier.write_text(json.dumps(record), encoding="ascii")
        self.assertEqual(local_server.ensure_desktop_owner(self.store.projects_dir)[1], record["generation"])
        self.assertIsNone(local_server.owner_verifier(self.store.projects_dir, terminal=True))

    def test_window_only_and_origin(self):
        self.assertIsNotNone(local_server.owner_credential(self.store.projects_dir))
        self.assertNotIn(self.token.encode(), self.verifier.read_bytes())
        first = self.verifier.read_bytes()
        with local_server.claim(self.store.projects_dir, self.http.server_address):
            server.configure_local_runtime(self.http, "127.0.0.1")
        self.assertIsNone(self.http.owner_verifier)
        self.assertEqual(first, self.verifier.read_bytes())
        self.assertEqual(self.call("/api/setup")["owner"], "ready")
        self.call("/api/setup", window=False, code=403)
        self.call("/api/setup", window=False, headers={"Host": "hostil.invalid", "Cookie": self.cookie}, code=403)
        for extra in ({"Host": "hostil.invalid"}, {"Host": "127.0.0.1:1"}, {"Origin": "null"},
                      {"Origin": self.origin + ".invalid"}, {"Sec-Fetch-Site": "cross-site"},
                      {"Cookie": self.cookie + "; " + self.cookie}):
            self.call("/api/setup", headers=extra, code=403)
        for headers in ({"Origin": self.origin}, {"Cookie": self.cookie},
                        {"Cookie": self.cookie, "Origin": "https://hostil.invalid"},
                        {"Cookie": self.cookie, "Origin": self.origin, "Sec-Fetch-Site": "same-site"}):
            self.call("/api/agent-accounts", {"name": "X", "agent": "codex"}, window=False, headers=headers, code=403)
        self.assertEqual(accounts._load(self.store)["accounts"], {})
        self.call("/api/consents", {"state": "approved"}, code=403)
        self.confirm.assert_not_called()
        self.window.close()
        self.call("/api/setup", code=403)

    def test_invalid_verifier_not_replaced(self):
        self.verifier.write_bytes(b"invalido")
        with local_server.claim(self.store.projects_dir, self.http.server_address), self.assertRaises(StorageError):
            server.configure_local_runtime(self.http, "127.0.0.1")
        self.assertEqual(self.verifier.read_bytes(), b"invalido")

    def test_legacy_bearer_and_session(self):
        other = Storage(self.root / "legacy")
        token = local_server.enroll_owner(other.projects_dir)
        old = other.projects_dir / local_server.OWNER_VERIFIER
        before = old.read_bytes()
        session = desktop_session.DesktopSession(other.projects_dir)
        with (patch.object(server, "storage", other), patch.object(self.http, "desktop_session", session),
              patch.object(server.coordination_profiles, "preferences", return_value={"roles": {}}),
              local_server.claim(other.projects_dir, self.http.server_address)):
            server.configure_local_runtime(self.http, "127.0.0.1")
            self.call("/api/setup", code=403)
            self.cookie = session.cookie_name + "=" + session.issue(42)
            self.call("/api/preferences/roles")
            self.call("/api/preferences/roles", {}, method="PUT")
            self.call("/api/preferences/roles", window=False, headers={"Authorization": "Bearer " + token})
            self.call("/api/preferences/roles", window=False, code=403)
            self.adopt_in_legacy(other)
            session.close()
        self.assertEqual(old.read_bytes(), before)

    def adopt_in_legacy(self, store):
        body = self.choice()
        route = "/api/setup/accounts/adopt"
        preview = self.inspect_account(body)
        self.assertFalse(accounts._load(store)["accounts"])
        cid = self.approve(preview)
        self.call(route, {**body, "consent_id": cid}, code=201)

    def test_http_cannot_confirm(self):
        route = "/api/setup/accounts/adopt"
        body = self.choice()
        preview = self.call(route, body)
        digest = preview["subject_digest"]
        self.call("/api/consents", {"action": "accept_delivery", "subject_digest": digest}, code=403)
        self.call("/api/consents", {"action": preview["action"], "subject_digest": "0" * 64}, code=403)
        self.confirm.assert_not_called()
        self.confirm.side_effect = StorageError("recusado")
        cid = self.approve(preview, expected="denied")
        self.call(route, {**body, "consent_id": cid}, code=403)
        self.assertFalse(accounts._load(self.store)["accounts"])

    def test_cancel_requires_window(self):
        preview = self.window.gate("owner_review", [], "Teste")
        path = "/api/consents"
        data = {"action": "cancel", "subject_digest": preview["subject_digest"]}
        self.call(path, data, window=False, code=403)
        self.call(path, dict(data, state="approved"), code=403)
        self.assertEqual(self.window._tickets[data["subject_digest"]]["state"], "preview")
        self.assertEqual(self.call(path, data)["state"], "denied")
        self.call("/api/consents", dict(data, action=preview["action"]), code=403)

    def test_changed_identity_and_name(self):
        route = "/api/setup/accounts/adopt"
        body = self.choice()
        preview = self.inspect_account(body)
        cid = self.approve(preview)
        self.call(route, {**body, "name": "outra", "consent_id": cid}, code=403)
        self.status.side_effect = lambda *a: {"state": "connected", "plan": "plus", "_subject": "other@example.invalid"}
        self.call(route, {**body, "consent_id": cid}, code=403)
        self.assertFalse(accounts._load(self.store)["accounts"])

    def test_expiration(self):
        body = self.choice()
        preview = self.call("/api/setup/accounts/adopt", body)
        cid = self.approve(preview)
        with patch.object(desktop_session, "monotonic", return_value=time.monotonic() + 180):
            self.assertEqual(self.call("/api/consents/" + cid)["state"], "expired")
            self.call("/api/setup/accounts/adopt", {**body, "consent_id": cid}, code=403)

    def test_pending_and_single_use(self):
        entered, finish = threading.Event(), threading.Event()

        def wait(*args):
            entered.set()
            if not finish.wait(3):
                raise StorageError("prazo da fixture")

        body = self.choice()
        preview = self.inspect_account(body)
        self.confirm.side_effect = wait
        self.addCleanup(finish.set)
        request = {k: preview[k] for k in ("action", "subject_digest")}
        cid = self.call("/api/consents", request)["id"]
        self.assertTrue(entered.wait(2))
        path = "/api/consents/" + cid
        self.assertEqual(self.call(path)["state"], "pending")
        self.call(path, {"state": "approved"}, code=404)
        self.call("/api/setup/accounts/adopt", {**body, "consent_id": cid}, code=403)
        self.call("/api/consents", request, code=403)
        other = self.call("/api/setup/accounts/adopt", {**body, "name": "Outra"})
        self.call("/api/consents", {k: other[k] for k in ("action", "subject_digest")}, code=409)
        self.assertFalse(accounts._load(self.store)["accounts"])
        finish.set()
        for _ in range(100):
            if self.call(path)["state"] != "pending":
                break
            time.sleep(.01)
        self.assertEqual(self.call(path)["state"], "approved")
        with self.assertRaises(StorageError):
            self.window.gate("adopt_account", ["different"], "", cid)
        self.call("/api/setup/accounts/adopt", {**body, "consent_id": cid}, code=201)
        self.assertEqual(self.call(path)["state"], "expired")

    def test_superseded_and_rotated(self):
        route = "/api/setup/accounts/adopt"
        body = self.choice()
        old = self.call(route, body)
        newer = self.call(route, body)
        self.assertNotEqual(old["subject_digest"], newer["subject_digest"])
        self.call("/api/consents", {k: old[k] for k in ("action", "subject_digest")}, code=403)
        cid = self.approve(newer)
        self.verifier.write_bytes(b"f" * 64)
        self.assertEqual(self.call("/api/setup")["owner"], "needs_consent")
        self.call(route, {**body, "consent_id": cid}, code=403)
        self.assertFalse(accounts._load(self.store)["accounts"])

    def test_profile_by_reference_and_remove(self):
        entry = self.profile / "auth.json"
        entry.touch()
        before = entry.stat()
        data = self.call("/api/setup")
        self.assertNotIn(str(self.home.name) + "\\", str(data))
        self.assertNotIn(".codex", str(data))
        self.assertEqual(data["next"], "account")
        self.assertTrue(next(c for c in data["clis"] if c["agent"] == "claude")["reason"])
        self.status.assert_not_called()
        aid = self.adopt()
        row = accounts.get_selection(self.store, aid, "codex")
        self.assertTrue(row["subscription_only"] and row["identity"])
        self.assertEqual(accounts.profile_path(self.store, row["profile"]), self.profile)
        self.assertEqual(accounts.profile_overrides(self.store, row), {"CODEX_HOME": str(self.profile)})
        self.assertTrue(accounts.overlaps_profiles(self.home))
        self.assertEqual(self.call("/api/setup")["next"], "project")
        self.assertEqual(json.loads((self.store.projects_dir / accounts.NAME).read_text(encoding="utf8"))["schema_version"], 3)
        self.status.reset_mock()
        for action in ("login", "logout"):
            self.call(f"/api/agent-accounts/{aid}/{action}", {"confirm": True}, code=400)
        self.assertEqual(self.call(f"/api/agent-accounts/{aid}/remove", {"confirm": True}), {"removed": True})
        self.status.assert_not_called()
        self.assertEqual(entry.stat().st_ino, before.st_ino)
        self.assertEqual(list(self.profile.iterdir()), [entry])
        self.assertFalse(accounts._load(self.store)["accounts"])

    def test_legacy_rows_and_studio_discovery(self):
        other = Storage(self.root / "other")
        aid = accounts.create(other, {"agent": "claude", "name": "Teste"})["id"]
        original = (other.projects_dir / accounts.NAME).read_bytes()
        row = accounts._load(other)["accounts"][aid]
        path = accounts.profile_path(other, row["profile"], create=True)
        (path / ".claude.json").touch()
        self.assertEqual([c["agent"] for c in self.call("/api/setup")["discoverable_accounts"]], ["codex", "claude"])
        self.assertEqual((other.projects_dir / accounts.NAME).read_bytes(), original)
        self.assertEqual(json.loads(original)["schema_version"], 2)
        self.assertNotIn("external", row)
        self.status.assert_not_called()

    def test_claude_adoption_and_mixed_registry(self):
        aid = accounts.create(self.store, {"agent": "codex", "name": "Legada"})["id"]
        registry = self.store.projects_dir / accounts.NAME
        original = registry.read_bytes()
        old_row = accounts._load(self.store)["accounts"][aid]
        folder = self.home / ".claude"
        folder.mkdir()
        exe = self.root / "claude.exe"
        exe.touch()
        exe.chmod(0o700)
        choice = next(item for item in self.call("/api/setup")["discoverable_accounts"] if item["agent"] == "claude")
        self.assertEqual(original, registry.read_bytes())
        body = {"ref": choice["ref"], "name": "Claude"}
        with patch.object(accounts, "_claude_status", side_effect=lambda *a: {
                "state": "connected", "plan": "max", "_subject": "dev@example.invalid"}) as probe:
            path = "/api/setup/accounts/adopt"
            preview = self.inspect_account(body)
            cid = self.approve(preview)
            new = self.call(path, {**body, "consent_id": cid}, code=201)
            self.assertEqual(probe.call_args.args[2], {"CLAUDE_CONFIG_DIR": str(folder)})
        self.assertEqual(accounts._load(self.store)["accounts"][aid], old_row)
        self.assertEqual((registry.with_suffix(".json.bak")).read_bytes(), original)
        self.assertEqual(json.loads(registry.read_bytes())["schema_version"], 3)
        self.call(f"/api/agent-accounts/{new['id']}/remove", {"confirm": True})
        self.assertEqual(registry.read_bytes(), original)

    def test_profile_redirect(self):
        target = self.root / "target"
        target.mkdir()
        choice = self.choice()
        self.profile.rmdir()
        redirect(self.profile, target)
        try:
            self.assertEqual(self.call("/api/setup")["discoverable_accounts"], [])
            self.call("/api/setup/accounts/adopt", choice, code=400)
            self.status.assert_not_called()
        finally:
            unredirect(self.profile)
        self.profile.mkdir()
        link = self.profile / "skills"
        redirect(link, target)
        try:
            unavailable, = self.call("/api/setup")["discoverable_accounts"]
            self.assertEqual(unavailable["state"], "unavailable")
            self.assertIn("redirecionamento", unavailable["reason"])
            self.assertNotIn("ref", unavailable)
            self.assertNotIn(str(target), str(unavailable))
        finally:
            unredirect(link)
        aid = self.adopt()
        link = self.profile / "redirect"
        redirect(link, target)
        try:
            with self.assertRaises(StorageError):
                accounts.acquire(self.store, aid, "codex")
        finally:
            unredirect(link)
        self.profile.rename(self.home / "old")
        self.profile.mkdir()
        with self.assertRaises(StorageError):
            accounts.profile_path(self.store, accounts._load(self.store)["accounts"][aid]["profile"])
        with self.assertRaises(StorageError):
            accounts.acquire(self.store, aid, "codex")
        self.call(f"/api/agent-accounts/{aid}/remove", {"confirm": True})

    def test_moved_external_does_not_block_registry(self):
        aid = self.adopt()
        new_home = self.root / "new"
        new_home.mkdir()
        (new_home / ".codex").mkdir()
        with patch.object(Path, "home", return_value=new_home):
            setup = self.call("/api/setup")
            item, = setup["accounts"]
            self.assertEqual(item["state"], "unavailable")
            self.assertIn("Remova", item["profile_issue"])
            self.assertEqual(setup["next"], "account")
            self.assertNotIn(str(self.home), str(setup))
            self.assertEqual(len(setup["discoverable_accounts"]), 1)
            with self.assertRaises(StorageError):
                accounts.acquire(self.store, aid, "codex")
            other = accounts.create(self.store, {"agent": "codex", "name": "Outra"})["id"]
            self.assertTrue(accounts.get_selection(self.store, other, "codex"))
            self.call(f"/api/agent-accounts/{aid}/remove", {"confirm": True})
            self.assertEqual(list(accounts._load(self.store)["accounts"]), [other])
        self.assertTrue(self.profile.is_dir())

    @unittest.skipUnless(os.name == "nt", "reserva de diretório no Windows")
    def test_query_does_not_reserve_and_directory_is_pinned(self):
        with patch.object(profile_lock, "reserve", side_effect=AssertionError("consulta tomou a reserva")):
            self.assertFalse(profile_lock.busy(self.profile))
        target = self.home / "moved"
        with profile_lock.reserve(self.profile):
            self.assertTrue(profile_lock.busy(self.profile))
            with self.assertRaises(PermissionError):
                self.profile.rename(target)
        self.profile.rename(target)

    def test_physical_lock_and_child(self):
        aid = self.adopt()
        second = Storage(self.root / "second")
        data = accounts._load(self.store)
        second_id = "f" * 32
        second.write_structured_global(accounts.NAME, {"accounts": {second_id: data["accounts"][aid]}})
        accounts.acquire(self.store, aid, "codex")
        try:
            self.assertTrue(accounts.discoverable(Storage(self.root / "third"), b"test")[0]["busy"])
            self.assertEqual(accounts.list_accounts(second, {})["accounts"][0]["activity"], "session_in_use")
            with self.assertRaisesRegex(accounts.ExecutionBlocked, "perfil em uso"):
                accounts.acquire(second, second_id, "codex")
            sandbox = sys.modules.get("p05.sandbox")
            command = ([*sandbox.bench.BOOT, ENTRY] if sandbox else
                       [sys.executable, "-I", "-B", "-S", str(ROOT / ENTRY)])
            env = env_for(Profile.AGENT, os.environ, {"CODEX_HOME": str(self.profile)})
            self.assertNotIn(self.token, str(dict(env)))
            result = engine_process.run_command([*command, "--child", str(self.http.server_port), str(self.profile)],
                                                env=env, cwd=self.root, timeout=12)
            self.assertEqual(result.returncode, 0, result.stderr[:300])
        finally:
            accounts.release(self.store, aid)
        accounts.acquire(second, second_id, "codex")
        accounts.release(second, second_id)

    def project(self):
        """A synthetic linked project. No repository, editor or Git operation."""
        pid = "b" * 12
        entry = {"state": "open", "lineage": "c" * 32, "epoch": 1}
        kernel = Kernel(SimpleNamespace(stage_lock=self.store.stage_lock,
                        attach=lambda: {"projects": {pid: entry}, "replay": {}}), None)
        kernel.attach()
        self.enterContext(patch.object(self.store, "kernel", kernel))
        records = {}
        self.enterContext(patch.object(self.store, "read_structured",
                          side_effect=lambda p, name: deepcopy(records.get((p, name), {}))))
        self.enterContext(patch.object(self.store, "write_history",
                          side_effect=lambda p, name, data: records.update({(p, name): deepcopy(data)})))
        return pid

    def test_policy_rechecks_scope(self):
        self.adopt()
        workspace = self.root / "work"
        workspace.mkdir()
        descriptor = workspace / "project"
        descriptor.touch()
        pid = self.project()
        policy = {"path": str(descriptor), "accounts": ["Conta A"], "write_roots": ["source"], "engine_actions": []}
        route = "/api/headless/development-policy"
        source = headless.project_source
        self.enterContext(patch.object(source, "inspect_link", return_value=(descriptor, "git", workspace, "a" * 64)))
        self.enterContext(patch.object(source, "repository", return_value=str(workspace)))
        self.enterContext(patch.object(source, "find_link", return_value={"id": pid}))
        link = self.enterContext(patch.object(source, "link", return_value={"project_id": pid}))
        preview = self.call(route, policy)
        apply = {**policy, "confirm": True, "revision": preview["revision"]}
        self.call(route, apply, code=403)
        cid = self.approve(preview)
        wider = {**policy, "write_roots": ["other"]}
        alt = self.call(route, wider)
        self.call(route, {**wider, "revision": alt["revision"], "confirm": True, "consent_id": cid}, code=403)
        self.call(route, {**apply, "write_roots": ["other"], "consent_id": cid}, code=409)
        link.assert_not_called()
        result = self.call(route, {**apply, "consent_id": cid})
        self.assertEqual(result["state"], "configured")
        grant = headless.approval_status(self.store, pid, result["authority_id"])
        self.assertEqual(grant["scope"]["write_roots"], ["source"])
        self.assertIn("source", self.confirm.call_args.args[1])
        for detail in ("Cobrança", "Orçamento equivalente", "Duração máxima", "Modelo", "Conta A",
                       "Edições paralelas", "Escrita permitida", "Operações de engine", str(self.exe)):
            self.assertIn(detail, self.confirm.call_args.args[1])
        self.enterContext(patch.object(source, "source_of", return_value=({}, None, "git", workspace)))
        route = f"/api/projects/{pid}/approvals"
        body = {"action": headless.DEVELOPMENT, "scope": {**grant["scope"], "write_roots": ["other"]},
                "revision": runtime.get_contract(self.store, pid)["revision"]}
        self.call(route, {**body, "consent_id": cid}, code=403)
        preview = self.call(route, body)
        cid = self.approve(preview)
        self.call(route, {**body, "consent_id": cid}, code=201)
        self.call(route, {**body, "consent_id": cid}, code=403)

    def test_contract_fields_and_untrusted_labels(self):
        pid = self.project()
        project = "Cafe\u0301\u202e\u2028\u2029»" + "\u00a0" * 200 + "Cobrança"
        self.enterContext(patch.object(self.store, "get_entry", return_value={"name": project}))
        cfg = dict(enabled=True, read_roots=[], edit_roots=[], parallel_edits=True, confirm=True,
                   agents={"codex": dict(executable=str(self.exe), model="fixture", billing="subscription",
                                         max_budget_usd=0.12, timeout_s=175)})
        route = f"/api/projects/{pid}/agent-runtime"
        self.approve(self.call(route, cfg, method="PUT"))
        message = self.confirm.call_args.args[1]
        self.assertIn("Projeto  «Café \\u00bb Cobrança»", message.splitlines())
        for value in ("subscription", "US$ 0.12", "175 s", "fixture", "Conta", "Edições paralelas  «sim»",
                      "Pasta de escrita", "Operações de engine", str(self.exe)):
            self.assertIn(value, message)
        self.assertFalse(runtime.get_contract(self.store, pid)["enabled"])
        scope = dict(agents=["codex"], engine_actions=["build"], write_roots=[
            "docs. Operações de engine nenhuma.\u2028 \u2066Alcance apenas leitura."])
        message = consent_text.contract("Autorizar?", project, cfg, scope=scope, accounts=[
            {"name": "Cli\u200bente\u2029  A", "agent": "codex"}])
        self.assertIn("Conta (codex)  «Cliente A»", message.splitlines())
        self.assertIn("Operações de engine  «build»", message.splitlines())
        self.assertIn("Escrita permitida  «docs. Operações de engine nenhuma. Alcance apenas leitura.»",
                      message.splitlines())
        self.assertIn("[cortado]", consent_text.field("Projeto", "x" * 200))
        self.assertNotEqual(consent_text.paths("Escrita", []), consent_text.paths("Escrita", ["nenhuma"]))
        self.assertEqual(accounts._name("A\u2029\u2069" + "\u00a0" * 200 + "B"), "A B")
        with self.assertRaises(StorageError):
            consent_text.paths("Pasta", ["x" * 321])
        with self.assertRaises(StorageError):
            self.window.gate("runtime_config", [], "😀" * 800)
        with self.assertRaises(StorageError):
            self.window.gate("runtime_config", [], "linha\n" * 32)

    def test_acceptance_binds_diff(self):
        pid = self.project()
        self.enterContext(patch.object(self.store, "get_entry", return_value={"name": "Atlas"}))
        route = f"/api/projects/{pid}/agent-runs/123456789abc/owner-review"
        body = {"decision": "accept", "confirm": True}
        run = {"technical_review": {"state": "accepted"}, "review": "pending", "branch": "task",
               "result": {"diff": {"diff_sha256": "a" * 64}}}
        self.enterContext(patch.object(runtime, "get_run", return_value=run))
        review = self.enterContext(patch.object(runtime, "review", return_value={"review": "accepted"}))
        self.call(route, body, method="PUT", window=False, code=403)
        cid = self.approve(self.call(route, body, method="PUT"))
        run["result"]["diff"]["diff_sha256"] = "b" * 64
        self.call(route, {**body, "consent_id": cid}, method="PUT", code=403)
        review.assert_not_called()
        run["result"]["diff"]["diff_sha256"] = "a" * 64
        self.call(route, {**body, "consent_id": cid}, method="PUT")
        self.call(route, {**body, "consent_id": cid}, method="PUT", code=403)
        review.assert_called_once()

    def test_manual_config_and_review(self):
        pid = self.project()
        self.enterContext(patch.object(self.store, "get_entry", return_value={"id": pid}))
        base = f"/api/projects/{pid}"
        config = {"enabled": True, "read_roots": [], "edit_roots": [], "agents": {},
                  "confirm": True, "parallel_edits": False}
        route = base + "/agent-runtime"
        self.call(route, config, method="PUT", window=False, code=403)
        preview = self.call(route, config, method="PUT")
        self.assertFalse(runtime.get_contract(self.store, pid)["enabled"])
        cid = self.approve(preview)
        revision = self.call(route, {**config, "consent_id": cid}, method="PUT")["revision"]
        parallel = {"parallel_edits": True, "revision": revision}
        route += "/parallel-edits"
        preview = self.call(route, parallel, method="PUT")
        self.assertFalse(runtime.get_contract(self.store, pid)["parallel_edits"])
        cid = self.approve(preview)
        self.call(route, {**parallel, "consent_id": cid}, method="PUT")
        route = base + "/agent-runs/123456789abc/review"
        body = {"decision": "accept", "confirm": True}
        self.enterContext(patch.object(runtime, "get_run", return_value={
            "review": "pending", "branch": "task", "result": {"diff": {"diff_sha256": "a" * 64}}}))
        review = self.enterContext(patch.object(runtime, "review", return_value={"review": "accepted"}))
        self.call(route, body, window=False, code=403)
        preview = self.call(route, body)
        review.assert_not_called()
        self.call(route, {**body, "consent_id": self.approve(preview)})
        review.assert_called_once()

    def test_scoped_review_needs_owner_on_desktop(self):
        pid = self.project()
        route = f"/api/projects/{pid}/agent-runs/123456789abc/review"
        body = {"decision": "accept", "confirm": True}
        run = {"review": "pending", "branch": "task", "account": {"id": "a" * 32},
               "result": {"diff": {"diff_sha256": "a" * 64, "files": ["a", "b"]}}}
        self.enterContext(patch.object(self.store, "get_entry", return_value={"name": "Atlas"}))
        self.enterContext(patch.object(headless, "coordinator_required", return_value=True))
        self.enterContext(patch.object(runtime, "get_run", return_value=run))
        review = self.enterContext(patch.object(headless, "review_edit", return_value={"ok": True}))
        for extra in ({}, {"approval_id": "a" * 12}, {"account_id": "a" * 32}):
            self.call(route, {**body, **extra}, window=False, code=403)
        preview = self.call(route, body)
        review.assert_not_called()
        self.call(route, {**body, "consent_id": self.approve(preview)})
        self.assertIn("Quantidade de arquivos  «2»", self.confirm.call_args.args[1])
        self.assertTrue(review.call_args.kwargs["owner"])
        token = "Z" * 43
        self.http.owner_verifier = local_server._digest_owner_token(token)
        self.call(route, body, window=False, headers={"Authorization": "Bearer " + token})
        self.assertTrue(review.call_args.kwargs["owner"])
        with patch.object(self.http, "desktop_session", None):
            self.call(route, body, window=False)
            self.assertFalse(review.call_args.kwargs["owner"])
        self.assertEqual(review.call_count, 3)

    def test_nvm_and_path(self):
        self.assertEqual(runtime.discover_clis(), {"codex": str(self.exe)})
        nvm = self.root / "versions"
        with patch.dict(os.environ, NVM_HOME=str(nvm)):
            for version in ("v9.0.0", "v20.0.0"):
                exe = nvm / version / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
                exe.parent.mkdir(parents=True)
                exe.touch()
                exe.chmod(0o700)
            self.assertEqual(runtime.discover_clis()["claude"], str(exe))
            self.assertFalse(self.status.called)


class Native(unittest.TestCase):
    def test_close_during_creation(self):
        win = windows_consent
        entered, resume, destroyed = (threading.Event() for _ in range(3))
        calls = []
        trace = consent_monitor.Trace(capture=True)
        session = desktop_session.DesktopSession(None, trace=trace)
        session.hwnd = 7
        window = SimpleNamespace(events=SimpleNamespace(closing=MockEvent(), closed=MockEvent()),
                                 destroy=destroyed.set)
        desktop._guard_close(window, session)

        def signature(_, name, *args):
            def invoke(*values):
                if name == "GetWindowThreadProcessId":
                    values[1]._obj.value = os.getpid()
                    return 1
                return {"GetForegroundWindow": 7, "IsWindowVisible": 1}.get(name, 0)
            return invoke

        def method(_, slot, *args):
            def invoke(instance, *values):
                calls.append(slot)
                if slot == 6:
                    entered.set()
                    resume.wait(2)
                if slot == 7:
                    values[0]._obj.value = int(9 in calls)
                return 0
            return invoke

        def windows(**kwargs):
            # A janela aparece ao criar a operação e some após Cancel.
            return {(1, 2, 3)} if 7 in calls and 9 not in calls else set()

        with (patch.object(win.C, "WinDLL", create=True), patch.object(win, "_signature", signature),
              patch.object(win, "_method", method), patch.object(win, "_release"),
              patch.object(win, "_studio_window"), patch.object(win, "_check_space"),
              patch.object(consent_monitor, "consent_windows", windows),
              patch.object(local_server, "owner_credential", return_value=None),
              patch.object(desktop, "_warn_consent") as warn):
            preview = session.gate("inspect_account", [], "texto reservado")
            ticket = session._tickets[preview["subject_digest"]]
            session.request({k: preview[k] for k in ("action", "subject_digest")})
            self.assertTrue(entered.wait(1))
            first = window.events.closing.callback()
            second = window.events.closing.callback()
            state = ticket["state"]
            premature = destroyed.is_set()
            resume.set()
            self.assertTrue(destroyed.wait(3))
            self.assertIs(first, False)
            self.assertIs(second, False)
            self.assertFalse(premature)
            self.assertIs(window.events.closing.callback(), True)
            self.assertEqual((state, ticket["state"]), ("denied", "denied"))
            warn.assert_not_called()
        trace.finish()
        names = [e["evento"] for e in trace.events]
        self.assertEqual(calls.count(6), 1)
        self.assertEqual(calls.count(9), 1)
        self.assertNotIn(8, calls)
        self.assertEqual(calls[-1], 10)
        self.assertNotIn("reservado", str(trace.events))
        order = ["pedido", "fechamento", "revogado", "criado", "janela_visivel", "cancel", "cancel_retorno",
                 "estado_final", "close", "close_retorno", "thread_fim", "saida"]
        self.assertEqual([n for n in names if n in order], order)
        self.assertLess(names.index("janela_ausente", names.index("janela_visivel")), names.index("saida"))

    def fake_clock(self):
        self.now = 10.

        def advance(seconds):
            self.now += seconds

        for module in (consent_monitor, desktop_session, windows_consent, probe):
            self.enterContext(patch.object(module, "monotonic", lambda: self.now))
            if hasattr(module, "sleep"):
                self.enterContext(patch.object(module, "sleep", advance))
        return advance

    def test_broker_race(self):
        self.fake_clock()
        for case in ("close", "cancel", "expired", "new", "never", "late", "completed", "retry"):
            with self.subTest(case=case):
                self.replay_broker(case)

    def replay_broker(self, case):
        # Relógio do exe 0cbadf7. Cancel retorna S_OK e termina imediatamente,
        # mesmo antes do desenho. Nesse caso a janela simulada fica órfã.
        self.now = 0.
        trace = consent_monitor.Trace(capture=True)
        session = desktop_session.DesktopSession(None, trace=trace)
        session.hwnd = 7
        calls = []
        cancellations = []
        appears = {"never": None, "late": 5300, "retry": 5300}.get(case, 2141)

        def ms():
            return round(self.now * 1000)

        def advance(seconds):
            target = ms() + round(seconds * 1000)
            # A segunda sondagem após o fechamento ocorre 9 ms mais tarde.
            self.now = (2141 if ms() < 2141 and target >= 2132 else target) / 1000

        def windows(**kwargs):
            if appears is None or ms() < appears or any(appears <= t <= ms() - 100 for t in cancellations):
                return set()
            return {(1, 2, 3)}

        def method(_, slot, *args):
            def invoke(instance, *values):
                calls.append(slot)
                if slot == 9:
                    cancellations.append(ms())
                if slot == 7:
                    if case == "completed" and ms() >= 2141:
                        values[0]._obj.value = 1
                    elif len(cancellations) >= (2 if case == "retry" else 1):
                        values[0]._obj.value = 2
                return 0
            return invoke

        def revoke(_):
            self.now = 2.032
            if case == "cancel":
                session.cancel(digest)
            elif case == "expired":
                session.status(ticket["id"])
            elif case == "new":
                session.gate("inspect_account", [], "Teste")
            else:
                session.begin_close()
            return True

        def native(hwnd, message, deadline, cancel):
            self.now = 1.828
            cancel.prepare(hwnd)
            cancel.requesting()
            cancel.created(0)
            cancel.wait = revoke
            windows_consent._verification_result(1, deadline, cancel)

        with (patch.object(local_server, "owner_credential", return_value=None),
              patch.object(desktop_session, "Thread") as thread,
              patch.object(windows_consent, "confirm_in_window", native),
              patch.object(windows_consent, "_method", method), patch.object(windows_consent, "_release"),
              patch.object(consent_monitor, "consent_windows", windows),
              patch.object(windows_consent, "sleep", advance), patch.object(desktop_session, "sleep", advance)):
            thread.return_value.is_alive.return_value = False
            digest = session.gate("inspect_account", [], "Teste")["subject_digest"]
            ticket = session._tickets[digest]
            if case == "expired":
                ticket["until"] = 2.032
            session.request(dict(action="inspect_account", subject_digest=digest))
            session._confirm(ticket, 7)
            ended = ms()
            closed = session.close()
        events = {e["evento"]: e["ms"] for e in trace.events}
        self.assertEqual((events["pedido"], events["criado"], events["revogado"]), (1828, 1828, 2032))
        self.assertEqual(next(e["ms"] for e in trace.events if e.get("status") == 0), 1828)
        if case == "close":
            self.assertEqual(events["fechamento"], 2032)
        self.assertEqual(ticket["state"], "expired" if case in ("expired", "new") else "denied")
        self.assertNotIn(8, calls)
        self.assertEqual(calls.count(10), 1)
        if case == "completed":
            self.assertEqual(cancellations, [])
            self.assertEqual([e["status"] for e in trace.events if e["evento"] == "estado_final"], [1])
            return
        self.assertEqual([e["status"] for e in trace.events if e["evento"] == "status"], [0, 2])
        self.assertTrue(all(e.get("hr", 0) == 0 for e in trace.events))
        if case in ("never", "late", "retry"):
            self.assertTrue(5032 <= cancellations[0] < 5132, cancellations)
            if case == "never":
                self.assertNotIn("janela_visivel", events)
                self.assertTrue(7032 <= ended < 7332)
            if case == "retry":
                self.assertEqual(len(cancellations), 2)
                self.assertGreaterEqual(cancellations[1], 5300)
        else:
            self.assertEqual(events["janela_visivel"], 2141)
            self.assertTrue(2241 <= cancellations[0] < 2441, events)
            self.assertEqual(len(cancellations), 1)
            self.assertGreaterEqual(ended - events["janela_ausente"], 500)
        self.assertEqual(closed, case != "late")

    def test_terminal_and_window(self):
        advance = self.fake_clock()
        for cause in ("ignored", "failed", "late", "owner", "window", "unknown"):
            start = self.now
            calls = []
            trace = consent_monitor.Trace(capture=True)
            request = consent_monitor.ConsentRequest(trace)
            request.wait = advance
            session = desktop_session.DesktopSession(None, trace=trace)
            session._consent = request
            window = SimpleNamespace(events=SimpleNamespace(closing=MockEvent(), closed=MockEvent()), destroy=Mock())
            desktop._guard_close(window, session)

            def windows(**kwargs):
                if not kwargs and cause == "unknown":
                    raise OSError("não registrar")
                visible = (cause in ("ignored", "failed", "window")
                           or cause == "late" and 1 < self.now - start < 3.5)
                return {(42, 1, 8)} if visible and not kwargs else set()

            def method(_, slot, *args):
                def invoke(instance, *values):
                    calls.append(slot)
                    if slot == 7:
                        if cause == "late":
                            values[0]._obj.value = int(self.now - start >= 2.5)
                        elif cause not in ("ignored", "failed") and 9 in calls:
                            values[0]._obj.value = 2
                    return -5 if slot == 9 and cause == "failed" else 0
                return invoke

            def synchronous(*, target, **kwargs):
                return SimpleNamespace(start=target)

            with (self.subTest(cause=cause), patch.object(consent_monitor, "consent_windows", windows),
                  patch.object(windows_consent, "_method", method), patch.object(windows_consent, "_release"),
                  patch.object(desktop, "Thread", synchronous),
                  patch.object(desktop, "_warn_consent", return_value=True) as warn):
                request.prepare(7)
                request.requesting()
                request.created(0)
                if cause != "owner":
                    request.set()
                with self.assertRaises(StorageError):
                    windows_consent._verification_result(1, start + 7, request, lambda: cause != "owner")
                drained = self.now - start
                self.assertIs(window.events.closing.callback(), False)
                names = [e["evento"] for e in trace.events]
                self.assertNotIn(8, calls)
                self.assertIn(9, calls)
                self.assertEqual("dona_ausente" in names, cause == "owner")
                self.assertEqual("inventario_indisponivel" in names, cause == "unknown")
                self.assertEqual([e["hr"] for e in trace.events if e["evento"] == "cancel_retorno"][0],
                                 0xfffffffb if cause == "failed" else 0)
                self.assertEqual(10 in calls, cause not in ("failed", "ignored"))
                self.assertEqual("close_omitido" in names, cause in ("failed", "ignored"))
                if cause in ("failed", "ignored"):
                    self.assertTrue(4 <= drained < 4.1)
                if cause == "late":
                    self.assertTrue(4 <= drained < 4.5)
                if cause in ("failed", "ignored", "window", "unknown"):
                    warn.assert_called_once()
                    self.assertIn("prazo", names)
                    self.assertIn("aviso_confirmado", names)
                    self.assertAlmostEqual(self.now - start - drained, 6)
                else:
                    warn.assert_not_called()
                if cause in ("failed", "ignored", "window"):
                    window.destroy.assert_not_called()
                else:
                    window.destroy.assert_called_once()

    def test_owner_lifetime(self):
        advance = self.fake_clock()
        for delay in (3, 30):
            start = self.now
            trace = consent_monitor.Trace(capture=True)
            session = desktop_session.DesktopSession(None, trace=trace)
            request = session._consent = consent_monitor.ConsentRequest(trace)
            window = SimpleNamespace(events=SimpleNamespace(closing=MockEvent(), closed=MockEvent()), destroy=Mock())
            desktop._guard_close(window, session)
            session._tickets["test"] = dict(state="pending", cancel=request)

            def windows(**kwargs):
                return {(5, 6, 7)} if 3.3 < self.now - start < 4 else set()

            def running():
                if self.now - start < delay:
                    return True
                if not request.terminal:
                    request.terminal_at = self.now
                    trace.log("thread_fim")
                return False

            session._prompt = SimpleNamespace(is_alive=running, join=lambda timeout: advance(timeout))
            with (self.subTest(delay=delay), patch.object(consent_monitor, "consent_windows", windows),
                  patch.object(desktop, "Thread", side_effect=lambda **kw: SimpleNamespace(start=kw["target"])),
                  patch.object(desktop, "_warn_consent", return_value=True) as warn):
                request.prepare(7)
                request.requesting()
                self.assertIs(window.events.closing.callback(), False)
                self.assertTrue(request.is_set())
                if delay == 3:
                    warn.assert_not_called()
                    self.assertTrue(request.seen)
                    self.assertTrue(4.5 <= self.now - start < 5)
                else:
                    self.assertAlmostEqual(self.now - start, 6)
                    warn.assert_called_once()
                    window.destroy.assert_not_called()
                    advance(30)
                    window.events.closing.callback()
                    warn.assert_called_once()
                window.destroy.assert_called_once()

    def test_single_probe(self):
        advance = self.fake_clock()

        def synchronous(*, target, **kwargs):
            return SimpleNamespace(start=target, is_alive=lambda: False)

        for early, left in [(True, False), (False, False), (False, True)]:
            start = self.now
            calls = []

            def windows(**kwargs):
                return {(1, 2, 3)} if not kwargs and (left or self.now - start < .5) else set()

            def method(_, slot, *args):
                def invoke(instance, *values):
                    calls.append(slot)
                    if slot == 7 and 9 in calls:
                        values[0]._obj.value = 2
                    return 0
                return invoke

            def verify(text, *, cancel, deadline):
                consent_monitor.ConsentRequest.prepare(cancel, 7)
                cancel.requesting()
                cancel.created(0)
                if not early:
                    cancel.observe()
                windows_consent._verification_result(1, deadline, cancel)

            with (self.subTest(early=early, left=left),
                  patch.object(probe, "Thread", synchronous), patch.object(consent_monitor, "consent_windows", windows),
                  patch.object(windows_consent, "_method", method), patch.object(windows_consent, "_release"),
                  patch.object(windows_consent, "verify_at_desktop", side_effect=verify) as native):
                code, report = probe.measure(early)
                native.assert_called_once()
                self.assertEqual([slot for slot in calls if slot != 7], [0, 9, 10])
                self.assertEqual(calls[-3:], [9, 7, 10])
                self.assertEqual(code, 4 if left else 0)
                self.assertIs(report["restou"], left)
                self.assertIs(report["sumiu"], not left)
                self.assertEqual(report["cancel_ate_ausencia_ms"] is None, left)
                self.assertLess(report["duracao_ms"], 20000)
                names = [e["evento"] for e in report["eventos"]]
                self.assertEqual(names.index("cancel") < names.index("janela_visivel"), early)
        blocked = SimpleNamespace(start=lambda: None, join=advance, is_alive=lambda: True)
        with patch.object(probe, "Thread", return_value=blocked):
            code, report = probe.measure(False)
            self.assertEqual(code, 1)
            self.assertIsNone(report["restou"])
            self.assertLess(report["duracao_ms"], 20000)

    def test_probe_options_and_terminal(self):
        early, visible = "--cancelar-cedo", "--cancelar-depois-de-visivel"
        with (patch.object(probe, "os", SimpleNamespace(name="nt")),
              patch.object(probe, "measure", return_value=(4, {"codigo": 4})) as measure,
              redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO())):
            for args in ([], [early, visible]):
                with self.assertRaises(SystemExit) as stopped:
                    probe.main(args)
                self.assertEqual(stopped.exception.code, 2)
            measure.assert_not_called()
            for option in (early, visible):
                self.assertEqual(probe.main([option]), 4)
                measure.assert_called_once_with(option == early)
                measure.reset_mock()

        def owner(hwnd, pid):
            pid._obj.value = 17
            return 1

        with (patch.object(probe.ctypes, "WinDLL", create=True),
              patch.object(windows_consent, "_signature", return_value=owner),
              patch.object(probe, "Windows") as windows,
              patch.object(consent_monitor, "consent_windows", return_value=set()) as inventory):
            for image, foreign in (("outro.exe", False), ("conhost.exe", True)):
                windows.return_value.snapshot.return_value = {17: dict(image=image, foreign=foreign)}
                with self.assertRaises(OSError):
                    probe.Probe(False).prepare(7)
                with patch.object(windows_consent, "verify_at_desktop",
                                  side_effect=lambda *a, **kw: kw["cancel"].prepare(7)):
                    code, report = probe.measure(False)
                self.assertEqual(code, 1)
                self.assertIn("terminal precisa estar em primeiro plano", report["motivo"])
                self.assertNotIn(image, json.dumps(report))
            inventory.assert_not_called()
            windows.return_value.snapshot.return_value = {17: dict(image="windowsterminal.exe", foreign=False)}
            probe.Probe(False).prepare(7)
            inventory.assert_called_once_with(include_hidden=True)

    def test_runtime_cancels_before_drain(self):
        store, httpd = Mock(), Mock()
        owner = server.runtime_owner.Runtime(store, httpd)
        store.kernel.close_admissions.side_effect = RuntimeError("drenagem interrompida")
        with self.assertRaisesRegex(RuntimeError, "drenagem interrompida"):
            owner._drain()
        httpd.desktop_session.close.assert_called_once_with()

    def test_summary_cancellation_is_local(self):
        win = windows_consent
        cancel = threading.Event()
        api = Mock()
        api.SetTimer.return_value = 19
        api.GetActiveWindow.return_value = 17
        with (patch.object(win, "_signature", side_effect=lambda _, name, *args: getattr(api, name)),
              patch.object(win.C, "WINFUNCTYPE", create=True, return_value=lambda fn: fn),
              win._watch_summary(api, 7, cancel)):
            tick = api.SetTimer.call_args.args[-1]
            tick()
            cancel.set()
            api.GetWindow.return_value = 8
            tick()
            api.EndDialog.assert_not_called()
            api.GetWindow.return_value = 7
            tick()
            api.EndDialog.assert_called_once_with(17, 7)
        api.KillTimer.assert_called_once_with(None, 19)

    def test_cancel_task_pending(self):
        from app.lia import conversation_tasks as tasks

        for action in ("cancel", "adjust"):
            turn = dict(id="1" * 32, kind="task", state="requested", message="Teste",
                        pending=dict(action="development_scope", subject_digest="a" * 64))
            store, session = Mock(stage_lock=threading.RLock()), Mock()
            store.get_entry.return_value = {"archived": False}
            store.read_structured.return_value = {turn["id"]: turn}
            body = dict(id=turn["id"], action=action, card="stale")
            tasks.transition(store, "p", body, session)
            session.cancel.assert_not_called()
            body["card"] = tasks.public("p", turn)["card"]
            result = tasks.transition(store, "p", body, session)
            session.cancel.assert_called_once_with("a" * 64)
            self.assertNotIn("pending", result)
            self.assertEqual(result["state"], "cancelled" if action == "cancel" else "discarded")

    def test_cancel_and_close_operation(self):
        win = windows_consent
        for cause in ("cancel", "deadline", "error", "late", "closed", "stuck"):
            with self.subTest(cause=cause):
                cancel = threading.Event()
                calls = []
                now = [0]

                def method(instance, slot, *args):
                    def invoke(_, *values):
                        calls.append(slot)
                        if slot == 7:
                            if cause == "stuck":
                                now[0] += 1
                            elif calls.count(7) > 1:
                                # Até uma conclusão tardia durante Cancel é descartada.
                                values[0]._obj.value = 1
                            elif cause == "error":
                                return -1
                            elif cause == "closed":
                                pass
                            elif cause == "cancel":
                                cancel.set()
                            else:
                                now[0] = 1
                                values[0]._obj.value = int(cause == "late")
                        return 0
                    return invoke

                with (patch.object(win, "_method", method),
                      patch.object(win, "_release", side_effect=lambda _: calls.append("release")),
                      patch.object(win, "monotonic", side_effect=lambda: now[0]),
                      patch.object(win, "sleep"),
                      self.assertRaises(StorageError)):
                    win._verification_result(1, 1, cancel, lambda: cause != "closed" or 7 not in calls)
                expected = [0, 7] + ([] if cause == "late" else [9, 7])
                self.assertEqual(calls, expected + ([] if cause == "stuck" else [10]) + ["release"])

    def test_session_cancel(self):
        for reason in ("close", "cancel", "expired", "new"):
            with self.subTest(reason=reason):
                session = desktop_session.DesktopSession(None)
                session.hwnd = 7
                started, ended = threading.Event(), threading.Event()
                signals = []

                def native(hwnd, text, deadline, cancel):
                    signals.append(cancel)
                    started.set()
                    if cancel.wait(1):
                        ended.set()
                    raise StorageError("recusado")

                with (patch.object(local_server, "owner_credential", return_value=None),
                      patch.object(windows_consent, "confirm_in_window", native)):
                    preview = session.gate("owner_review", [], "Teste")
                    digest = preview["subject_digest"]
                    ticket = session._tickets[digest]
                    cid = session.request(dict(action=preview["action"], subject_digest=digest))["id"]
                    self.assertTrue(started.wait(1))
                    worker = session._prompt
                    session.cancel("0" * 64)
                    self.assertFalse(signals[0].is_set())
                    if reason == "close":
                        session.close()
                        self.assertFalse(worker.is_alive())
                    elif reason == "expired":
                        with patch.object(desktop_session, "monotonic", return_value=ticket["until"]):
                            self.assertEqual(session.status(cid)["state"], "expired")
                    elif reason == "new":
                        session.gate("owner_review", [], "Teste")
                    else:
                        result = session.request(dict(action="cancel", subject_digest=digest))
                        self.assertEqual(result["state"], "denied")
                    worker.join(2)
                    self.assertTrue(ended.is_set())
                    self.assertEqual(ticket["state"], "expired" if reason in ("expired", "new") else "denied")
                    with self.assertRaises(StorageError):
                        session.gate("owner_review", [], "Teste", cid, require=True)

    def test_cookie_only_native(self):
        session = desktop_session.DesktopSession(Path("unused"))
        session.credential = (b"v", None)
        url = "http://127.0.0.1:8000/"
        manager = Mock()
        cookie = SimpleNamespace()
        manager.CreateCookie.return_value = cookie
        core = SimpleNamespace(Source=url, CookieManager=manager, NavigationStarting=MockEvent(), Reload=Mock())
        form = SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 7), Invoke=lambda callback: callback(),
                               Controls=[SimpleNamespace(CoreWebView2=core)])
        window = SimpleNamespace(native=form, events=SimpleNamespace(loaded=MockEvent()))
        with patch.dict(sys.modules, {"System": SimpleNamespace(Action=lambda f: f),
                "Microsoft.Web.WebView2.Core": SimpleNamespace(CoreWebView2CookieSameSiteKind=SimpleNamespace(Strict=2))}):
            desktop._bind_window(window, session, url)
            window.events.loaded.callback()
        self.assertTrue(cookie.IsHttpOnly)
        self.assertEqual(cookie.SameSite, 2)
        self.assertEqual(manager.CreateCookie.call_args.args[2:], ("127.0.0.1", "/api/"))
        manager.AddOrUpdateCookie.assert_called_once_with(cookie)
        core.Reload.assert_called_once()
        event = SimpleNamespace(Uri="http://127.0.0.1:8001/", Cancel=False)
        core.NavigationStarting.callback(None, event)
        self.assertTrue(event.Cancel)
        session.close()

    def test_no_fallback_after_denial(self):
        dialog = Mock(return_value=6)
        with (patch.object(windows_consent.C, "WinDLL", create=True),
              patch.object(windows_consent, "_studio_window"),
              patch.object(windows_consent, "_check_space"),
              patch.object(windows_consent, "_signature", return_value=dialog),
              patch.object(windows_consent, "verify_at_desktop", side_effect=StorageError("recusado")) as hello):
            with self.assertRaises(StorageError):
                windows_consent.confirm_in_window(5, "Teste")
            dialog.assert_not_called()
            hello.side_effect = windows_consent.HelloUnavailable("sem dispositivo")
            windows_consent.confirm_in_window(5, "Teste")
            self.assertEqual(dialog.call_args.args[0], 5)
            self.assertTrue(0 < dialog.call_args.args[-1] <= 90000)
            dialog.return_value = 7
            with self.assertRaises(StorageError):
                windows_consent.confirm_in_window(5, "Teste")
            hello.side_effect = None
            dialog.reset_mock()
            with self.assertRaises(StorageError):
                windows_consent.confirm_in_window(5, "Teste", time.monotonic() - 1)
            dialog.assert_not_called()
            # Hello verifies presence. Even after success the summary is mandatory.
            with self.assertRaises(StorageError):
                windows_consent.confirm_in_window(5, "Teste")
            dialog.assert_called_once()

    def test_hello_policy_and_expiry(self):
        def operation(slot, code):
            def method(_instance, index, *_):
                def result(_instance, output):
                    output._obj.value = code if index == 8 else 1
                    return 0
                return result if index in (7, 8) else slot
            return method

        for code in (1, 2, 3, 4, 5, 6):
            with (self.subTest(code=code), patch.object(windows_consent, "_release"),
                  patch.object(windows_consent, "_method", side_effect=operation(Mock(return_value=0), code)),
                  self.assertRaises(StorageError) as failed):
                windows_consent._verification_result(1)
            self.assertEqual(isinstance(failed.exception, windows_consent.HelloUnavailable), code in (1, 2, 3))
        cancel = Mock()
        with (patch.object(windows_consent, "_release"),
              patch.object(windows_consent, "_method", side_effect=lambda _, i, *args:
                           cancel if i == 9 else Mock(return_value=0)), self.assertRaisesRegex(StorageError, "expirou")):
            windows_consent._verification_result(1, time.monotonic() - 1)
        cancel.assert_called_once()


class MockEvent:
    def __iadd__(self, callback):
        self.callback = callback
        return self


class Mutants(unittest.TestCase):
    def test_cancel_guards(self):
        from app.lia import conversation_tasks

        for module, name, old, new, test in [
            (server.runtime_owner.Runtime, "_drain", "session.close()", "pass", "runtime_cancels_before_drain"),
            (conversation_tasks, "transition", 'window.cancel(turn.pop("pending")["subject_digest"])',
             'turn.pop("pending")', "cancel_task_pending"),
            (windows_consent, "_verification_result", "_method(info, 9,", "_method(info, 10,",
             "cancel_and_close_operation"),
            (windows_consent, "_verification_result", "if status.value != 0:  # IAsyncInfo.Close",
             "if False:  # IAsyncInfo.Close", "cancel_and_close_operation"),
            (windows_consent, "_verification_result", "_pending(deadline, cancel)\n        if status.value != 1:",
             "if status.value != 1:", "cancel_and_close_operation"),
            (windows_consent, "_verification_result", "if retry_visible and", "if False and",
             "broker_race"),
            (windows_consent, "_verification_result", "while not monitor.cancel_ready(start):",
             "while False:", "broker_race"),
            (consent_monitor.ConsentRequest, "cancel_ready", "self.seen_at + .15", "self.seen_at", "broker_race"),
            (consent_monitor.ConsentRequest, "cancel_ready", "start + 3", "start + 1", "broker_race"),
            (windows_consent, "_verification_result", "while not monitor.settled(monitor.cancelled_at)",
             "while False", "broker_race"),
            (desktop, "_guard_close", "return False  # pywebview", "return True  # pywebview",
             "close_during_creation"),
            (windows_consent, "_verification_result", "if owner_alive is not None and not owner_alive():",
             "if False:", "terminal_and_window"),
            (windows_consent, "_verification_result", "(4 if monitor else 1)", "1", "terminal_and_window"),
            (windows_consent, "_verification_result", 'trace.log("cancel_retorno", hr=hr)',
             'trace.log("cancel_retorno", hr=0)', "terminal_and_window"),
            (consent_monitor.ConsentRequest, "settled", "self.terminal and self.visible is False",
             "self.terminal or False", "terminal_and_window"),
            (consent_monitor.ConsentRequest, "settled", "max(since, self.absent_since, self.terminal_at)",
             "max(since, self.absent_since)", "owner_lifetime"),
            (desktop_session.DesktopSession, "close", "self._closing_at + 6", "self._closing_at + 2",
             "owner_lifetime"),
            (desktop, "_guard_close", "not session.close() and (not warn()", "not session.close() and (False",
             "terminal_and_window"),
            (desktop, "_guard_close", "not warn() or session.still_pending()", "not warn()",
             "terminal_and_window"),
            (probe, "measure", "WINDOW_LEFT if request.visible", "0 if request.visible", "single_probe"),
            (probe, "measure", "start < 16", "start < 21", "single_probe"),
            (desktop_session.DesktopSession, "cancel", "self._revoke(ticket)", "pass", "session_cancel"),
            (desktop_session.DesktopSession, "_revoke_session", "self._revoke(ticket)", "pass", "session_cancel"),
        ]:
            with self.subTest(name=name, old=old):
                function = getattr(module, name)
                source = dedent(inspect.getsource(function))
                self.assertEqual(source.count(old), 1)
                namespace = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), function.__globals__, namespace)
                with patch.object(module, name, namespace[name]):
                    result = Native("test_" + test).run()
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(result.failures, "mutante sobrevivente")

    def test_guards(self):
        cases = [
            (server.Handler, "_route_admitted", "host not in allowed", "False", "window_only_and_origin"),
            (server.Handler, "_route_admitted", "origins and origins !=", "False and origins !=", "window_only_and_origin"),
            (desktop_session.DesktopSession, "request", 'ticket["action"] != body["action"]', "False", "http_cannot_confirm"),
            (desktop_session.DesktopSession, "gate", 'ticket["fingerprint"] == fingerprint\n', 'True\n', "changed_identity_and_name"),
            (desktop_session.DesktopSession, "gate", 'ticket.update(state="expired", reason="Confirmação já utilizada.")',
             'pass', "acceptance_binds_diff"),
            (desktop_session.DesktopSession, "_current", 'ticket["until"] <= now', 'False', "expiration"),
            (accounts, "_reserve_row", "_reserve(key, path,", "False and _reserve(key, path,", "physical_lock_and_child"),
            (accounts, "operate", 'if action == "remove":\n                del', 'if False:\n                del',
             "profile_by_reference_and_remove"),
            (accounts, "_external_path", 'profile_lock.identity(path) != ref["physical"]', 'False', "profile_redirect"),
            (desktop, "_bind_window", "cookie.IsHttpOnly = True", "cookie.IsHttpOnly = False", "cookie_only_native"),
        ]
        for module, name, old, new, test in cases:
            with self.subTest(name=name, change=old):
                function = getattr(module, name)
                source = dedent(inspect.getsource(function))
                self.assertEqual(source.count(old), 1)
                namespace = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), function.__globals__, namespace)
                with patch.object(module, name, namespace[name]):
                    fixture = Native if module is desktop else Flow
                    result = fixture("test_" + test).run()
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(result.failures, "mutante sobrevivente")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        raise SystemExit(child_check(int(sys.argv[2]), sys.argv[3]))
    if "p05.sandbox" in sys.modules:
        unittest.main()
    else:
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)):
            resolve_root(Path(home) / "store")
            unittest.main()
