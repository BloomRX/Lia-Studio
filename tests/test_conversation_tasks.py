"""Fluxo B com índice, política, tarefas e recibos reais. Sem provedor nem janela nativa."""
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import inspect
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import server
from app.lia import agent_accounts, agent_runtime as runtime, headless, project_folders, project_source
from app.lia import conversation_plan as plans, conversation_projects as projects
from app.lia import conversation_runs as runs, conversation_tasks as tasks
from app.lia import consent_text, conversation_delivery as delivery, snapshot_git
from app.lia.env_contract import owner_guard
from app.lia import desktop_session, local_server, windows_consent
from app.lia.storage import Storage, StorageError


class Context(unittest.TestCase):
    def test_chat_catalog_is_scoped_to_the_linked_account(self):
        store = MagicMock()
        store.get_entry.return_value = {"archived": False}
        store.read_structured.return_value = {}
        choice = dict(agent="codex", account_id="a"*32, model="beta", effort="high")
        principal = dict(choice, account_id="b"*32, model="alpha", effort="low")
        default = dict(selection=principal, available=True)
        roles = dict(chat=default, coordinator=default, executors=[default])
        option = dict(agent="codex", account_id=choice["account_id"], reason=None, models={"beta": ["high"]})
        data = dict(roles=roles, options=[option], pressure=False)
        account = dict(name="Oficina", subscription_only=True, profile="perfil", identity="identidade")
        message = dict(id="1"*32, kind="chat", message="Explique", confirm=True, selection=choice)
        with (patch.object(plans.profiles, "preferences", return_value=data),
              patch.object(agent_accounts, "get_selection", return_value=account)):
            for invalid in [dict(choice, model="alpha"), dict(choice, effort="medium"),
                            dict(choice, account_id="c"*32), dict(choice, agent="claude"),
                            dict(choice, effort=[]), dict(choice, model=""), dict(choice, budget=5)]:
                with self.assertRaises(StorageError):
                    tasks._new(store, dict(message, selection=invalid))
                with self.assertRaises(StorageError):
                    tasks.transition(store, "p", dict(action="selection", previous=None, selection=invalid), True)
            store.write_history.assert_not_called()
            tasks.transition(store, "p", dict(action="selection", previous=None, selection=choice), True)
            store.write_history.assert_called_once_with("p", runs.METADATA, dict(selection=choice))
            turn = tasks._new(store, message)
            request = runs.request(turn)
            self.assertEqual(request["mode"], "read_only")
            self.assertEqual(request["budget"], {"maxCalls": 1})
            self.assertEqual(tasks._choice(request), choice)
            with self.assertRaises(StorageError):
                tasks._new(store, dict(message, kind="task"))
            self.assertEqual(tasks._choice(plans.roles(store, "task")["executor"]), principal)
            for problem in [{"reason": "Conta em uso."}, {"models": {"beta": ["low"]}}]:
                with patch.dict(option, problem), self.assertRaises(StorageError):
                    tasks._new(store, message)
            data["pressure"] = True
            with self.assertRaises(StorageError):
                tasks._new(store, message)
            store.write_structured_global.assert_not_called()

    def test_selection_requires_previous_even_to_clear(self):
        store = MagicMock()
        store.get_entry.return_value = {"archived": False}
        store.read_structured.return_value = {"selection": {"account_id": "a"*32}}
        for old in ({}, {"previous": None}):
            with self.assertRaises(StorageError):
                tasks.transition(store, "p", dict(action="selection", selection=None, **old), True)
        store.write_history.assert_not_called()

    def test_retry_chat_uses_current_account(self):
        store = MagicMock()
        old = dict(agent="codex", account_id="a"*32, model="", effort="")
        new = dict(old, account_id="b"*32)
        previous = dict(id="1"*32, kind="chat", principal=old, message="Explique", state="blocked")
        store.read_structured.side_effect = lambda pid, name: {} if name == runs.NAME else {"selection": new}
        with patch.object(plans, "roles", side_effect=lambda store, kind, choice: {"principal": choice}):
            for stale in (old, dict(new, model="outro"), dict(new, effort="low"), None):
                with self.assertRaisesRegex(StorageError, "conta, o modelo ou o esforço"):
                    tasks._retry(store, "p", previous, stale)
            store.write_history.assert_not_called()
            self.assertEqual(tasks._retry(store, "p", previous, new)["principal"], new)

    def test_change_project_sharing(self):
        store = MagicMock()
        store.get_entry.return_value = {"archived": False}
        store.read_structured.return_value = {"share": True}
        change = dict(action="context", previous=True, share=False)
        for invalid in (dict(change, previous=False), dict(change, previous=1)):
            with self.assertRaises(StorageError):
                tasks.transition(store, "p", invalid, True)
        store.write_history.assert_not_called()
        self.assertEqual(tasks.transition(store, "p", change, True), {"share": False})
        store.write_history.assert_called_once_with("p", runs.CONTEXT, {"share": False})

    def test_suggestion_reserved_names(self):
        with patch.object(projects, "default_parent", return_value=Path("Destino")):
            info = projects.project(None, {"action": "default_folder"})
        names = info["reserved_names"]
        for name in ["COM¹", "COM²", "COM³", "LPT¹", "LPT9", "NUL", "con"]:
            self.assertIn(name.casefold(), names)
            with self.assertRaises(StorageError):
                runtime.write_paths([name])
        for name in ["COM0", "LPT0", "COM10"]:
            self.assertNotIn(name.casefold(), names)
            runtime.write_paths([name])

    def test_budget_and_provider(self):
        turn = dict(kind="chat", principal={"agent": "codex", "account_id": "a"}, message="Agora")
        rows = [dict(turn, state="completed", message=f"Pedido {i}", answer=str(i) * 1150,
                     principal={"agent": "codex", "account_id": "b"}) for i in range(7)]
        rows += [dict(rows[0], kind="local", answer="Resposta de outro provedor"),
                 dict(rows[0], state="blocked", answer="Incompleta")]
        text = plans.prompt(turn, rows)
        self.assertNotIn("Resposta de outro provedor", text)
        self.assertNotIn("Incompleta", text)
        self.assertNotIn("Pedido 0", text)
        for i in range(4, 7):
            self.assertIn(f"Pedido {i}", text)
            self.assertIn(str(i) * 1150, text)
        self.assertLessEqual(len(text), runtime.MAX_RUN_INSTRUCTION)
        self.assertIn("dados", text)
        self.assertIn("Resposta de outro provedor", plans.prompt(turn, rows, share=True))

    def test_other_provider_denied_even_if_same_account(self):
        turn = dict(kind="chat", principal={"agent": "codex"}, message="Agora")
        foreign = dict(turn, state="completed", principal={"agent": "claude"}, answer="Privado")
        self.assertNotIn("Privado", plans.prompt(turn, [foreign]))
        self.assertIn("Privado", plans.prompt(turn, [foreign], share=True))

    def test_accepted_delivery_and_objective_are_data(self):
        turn = dict(kind="task", principal={"agent": "codex"}, executor={"agent": "codex", "account_id": "a"},
                    message="Agora")
        done = dict(turn, state="completed", plan={"objective": "Criar guia"}, answer="Guia escrito")
        rows = [done, dict(done, state="review", answer="Ainda em revisão")]
        text = plans.prompt(turn, rows, objective="Organizar notas")
        self.assertIn("Organizar notas", text)
        self.assertIn("Guia escrito", text)
        self.assertNotIn("Ainda em revisão", text)
        self.assertTrue(text.endswith("Agora"))


class Compatibility(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()).resolve() / ("lia-history-" + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.enterContext(patch.object(project_folders, "inside_worktree", return_value=False))
        self.store = Storage(self.root / "store")
        self.pid = self.store.create_project("Atlas", project_type="app")["id"]
        self.path = self.store.project_path(self.pid) / runs.NAME
        # Criada com _new, save e Storage de git show 1f61d49:app/lia/... em projeto sintético.
        self.original = (Path(__file__).parent / "fixtures/conversation-1f61d49.json").read_bytes()
        self.path.write_bytes(self.original)
        self.data = json.loads(self.original)
        self.backup = self.path.with_suffix(".json.bak")

    def reopen(self):
        return tasks.history(Storage(self.store.projects_dir), self.pid)

    def with_context(self):
        # e3c537c passou a gravar essas contagens dentro de cada mensagem.
        for i, row in enumerate(self.data["data"].values()):
            row["context"] = {"used": min(i, 1), "total": int(i > 0)}
        self.path.write_bytes(json.dumps(self.data, indent=2).replace("\n", "\r\n").encode())
        return self.path.read_bytes()

    def test_upgrade_and_rollback(self):
        before = self.reopen()["turns"]
        self.assertEqual([t["state"] for t in before], ["completed", "completed", "cancelled", "completed"])
        self.assertEqual(before[-1]["application"]["state"], "applied")
        self.assertEqual(self.path.read_bytes(), self.original)
        legacy = self.with_context()
        migrated = self.reopen()["turns"]
        self.assertEqual(self.reopen()["turns"], migrated)
        for old, new in zip(before, migrated, strict=True):
            self.assertEqual(new, dict(old, context=self.data["data"][old["id"]]["context"]))
        self.assertEqual(self.backup.read_bytes(), legacy)
        self.assertEqual(json.loads(self.path.read_bytes()), json.loads(self.original))

    def test_interrupted_retry_from_candidate_8_survives_reopen_and_write(self):
        rows = self.data["data"]
        previous = rows["3"*32]
        key = "5"*32
        rows[key] = dict(previous, id=key, state="blocked", run_id=None,
                         reason="O início foi interrompido. Confira o histórico antes de reenviar.")
        previous["retry_id"] = key
        raw = json.dumps(self.data).encode()
        self.path.write_bytes(raw)
        view = self.reopen()
        self.assertNotIn("warning", view)
        self.assertEqual(view["turns"], [tasks.public(self.pid, row) for row in rows.values()])
        self.assertEqual(self.path.read_bytes(), raw)
        runs.save(self.store, self.pid, rows[key])
        self.assertEqual(json.loads(self.path.read_bytes()), self.data)
        self.assertEqual(self.reopen()["turns"], view["turns"])
        for invalid in (dict(state="working"), dict(kind="local"), dict(run_id=0), dict(principal_run=None)):
            with self.subTest(invalid=invalid), self.assertRaises(StorageError):
                runs.validate({key: dict(rows[key], **invalid)})

    def test_restart_after_task_creation_without_run(self):
        row = dict(self.data["data"]["1"*32], id="5"*32, state="starting")
        del row["run_id"], row["answer"]
        runs.save(self.store, self.pid, row)
        task = {"id": "t", "operational_request": {"id": "chat_" + row["id"]}}
        with (patch.object(headless.planning, "get_modules", return_value=[{"id": "m", "tasks": [task]}]),
              patch.object(runtime, "initial_task_run", return_value=None) as lookup,
              patch.object(runs, "start") as start):
            result = tasks.transition(self.store, self.pid, dict(action="refresh", id=row["id"]), True)
            lookup.assert_called_once_with(self.store, self.pid, "m", "t")
            start.assert_not_called()
        self.assertEqual(result["state"], "blocked")
        self.assertNotIn("run_id", result)
        self.assertEqual(self.reopen()["turns"][-1], result)

    def test_future_version_with_extra_fields_cannot_be_restored_over(self):
        for name in (runs.METADATA, runs.NAME):
            path = self.path.with_name(name)
            raw = b'{"schema_version":3,"data":{},"future":true}'
            path.write_bytes(raw)
            path.with_suffix(".json.bak").write_bytes(b'{"schema_version":2,"data":{}}')
            issue = next(i for i in self.store.inspect_json_issues() if i["name"] == name)
            self.assertFalse(issue["backup_available"])
            with self.assertRaisesRegex(StorageError, "versão futura"):
                self.store.recover_json(name, self.pid, confirm=True)
            self.assertEqual(path.read_bytes(), raw)

    def test_invalid_card_does_not_hide_other_messages(self):
        row = dict(self.data["data"]["1"*32], id="9"*32, state="blocked")
        for bad in (dict(row, reason="OVERFLOW"), dict(row, reason=1),
                    dict(row, principal=dict(row["principal"], model="OVERFLOW")), dict(row, reason="\ud800")):
            self.data["data"][row["id"]] = bad
            raw = json.dumps(self.data).replace('"OVERFLOW"', '1e999').encode()
            self.path.write_bytes(raw)
            view = self.reopen()
            self.assertEqual(len(view["turns"]), 4)
            self.assertIn("warning", view)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_confirmed_recovery_preserves_original_and_active_requests(self):
        row = self.data["data"]["1"*32]
        row.update(state="working")
        self.data["data"]["9"*32] = {}
        original = self.with_context()
        self.backup.write_bytes(self.original)
        view = self.reopen()
        self.assertEqual(view["recovery"]["invalid"], 1)
        request = dict(action="recover", revision=view["recovery"]["revision"], confirm=True)
        for body, window in ((dict(request, confirm=False), True), (request, None), (dict(request, revision="old"), True)):
            with self.assertRaises(StorageError):
                tasks.transition(self.store, self.pid, body, window)
            self.assertEqual(self.path.read_bytes(), original)
        with patch.object(self.store, "_atomic_write", side_effect=OSError("disco cheio")):
            with self.assertRaises((StorageError, OSError)):
                tasks.transition(self.store, self.pid, request, True)
        self.assertEqual(self.path.read_bytes(), original)
        result = tasks.transition(self.store, self.pid, request, True)
        self.assertEqual(self.path.with_name(result["preserved"]).read_bytes(), original)
        self.assertEqual(self.backup.read_bytes(), self.original)
        with self.assertRaises(StorageError):
            tasks.transition(self.store, self.pid, request, True)
        clean = self.reopen()
        self.assertNotIn("warning", clean)
        # A retirada de context muda a revisão do cartão, como na migração normal.
        expected = []
        for key, item in self.data["data"].items():
            if "id" in item:
                migrated = {k: v for k, v in item.items() if k != "context"}
                expected.append(dict(tasks.public(self.pid, migrated), context=item["context"]))
        self.assertEqual(clean["turns"], expected)
        with patch.object(runs, "refresh", side_effect=lambda s, p, t: t.update(state="queued")):
            updated = tasks.transition(self.store, self.pid, dict(action="refresh", id=row["id"]), True)
        self.assertEqual(updated["state"], "queued")
        with patch.object(tasks, "_cancel") as cancel:
            tasks.transition(self.store, self.pid, dict(action="cancel", id=row["id"], card=updated["card"]), True)
            cancel.assert_called_once()
        with patch.object(tasks.local_model_chat, "chat", return_value={"answer": "Resposta de teste"}) as chat:
            sent = tasks.transition(self.store, self.pid, dict(action="message", id="5"*32, message="Teste",
                                    selection="fixture", kind="local", confirm=True), True)
            self.assertEqual(sent["state"], "completed")
            chat.assert_called_once()
        self.assertEqual(self.reopen()["turns"][-1], sent)
        self.assertEqual(self.path.with_name(result["preserved"]).read_bytes(), original)

    def test_recovery_cannot_replace_a_concurrent_edit(self):
        self.data["data"]["9"*32] = None
        original = json.dumps(self.data).encode()
        self.path.write_bytes(original)
        revision = self.reopen()["recovery"]["revision"]

        def replace_on_write(path, committed):
            if path == self.path and not committed:
                self.path.write_bytes(self.original)

        self.store.set_write_hook(replace_on_write)
        with self.assertRaises(StorageError):
            tasks.transition(self.store, self.pid, dict(action="recover", confirm=True, revision=revision), True)
        self.assertEqual(self.path.read_bytes(), self.original)
        saved, = self.path.parent.glob("conversation.json.corrupt-*")
        self.assertEqual(saved.read_bytes(), original)

    def test_bad_row_does_not_hide_good_rows_or_allow_overwrite(self):
        self.with_context()
        for invalid in (None, {"future": True}, dict(self.data["data"]["1"*32], id="9"*32, principal=[])):
            self.data["data"]["9"*32] = invalid
            raw = json.dumps(self.data).encode()
            self.path.write_bytes(raw)
            view = self.reopen()
            self.assertEqual(len(view["turns"]), 4)
            self.assertIn("warning", view)
            with self.assertRaises(StorageError):
                self.store.write_history(self.pid, runs.NAME, {})
            self.assertEqual(self.path.read_bytes(), raw)
            self.assertFalse(self.backup.exists())
        self.path.write_bytes(b'{"data":')
        with self.assertRaises(StorageError):
            self.reopen()
        self.assertEqual(self.path.read_bytes(), b'{"data":')

    def test_unreadable_metadata_keeps_messages_and_does_not_migrate(self):
        legacy = self.with_context()
        bad = self.path.with_name(runs.METADATA)
        bad.write_bytes(b'{"turns":{"unknown":{}}}')
        view = self.reopen()
        self.assertEqual(len(view["turns"]), 4)
        self.assertTrue(view["suspended"])
        self.assertIn("warning", view)
        self.assertEqual(self.path.read_bytes(), legacy)
        self.assertFalse(self.backup.exists())
        self.assertEqual(bad.read_bytes(), b'{"turns":{"unknown":{}}}')

    def test_migration_needs_metadata_and_backup(self):
        legacy = self.with_context()
        for name in (runs.METADATA, self.backup.name):
            def fail(path, committed):
                if path.name == name and not committed:
                    raise OSError("indisponível")

            self.store.set_write_hook(fail)
            view = tasks.history(self.store, self.pid)
            self.assertIn("warning", view)
            self.assertEqual(len(view["turns"]), 4)
            self.assertEqual(self.path.read_bytes(), legacy)
        self.store.set_write_hook(None)
        self.assertNotIn("warning", self.reopen())
        self.assertEqual(self.backup.read_bytes(), legacy)

    def test_retry_rejects_stale_selection_before_any_write(self):
        row = self.data["data"]["1"*32]
        row.update(state="blocked")
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        expected = tasks._choice(row["principal"])
        request = dict(action="retry", id=row["id"], card=tasks.public(self.pid, row)["card"])
        with self.assertRaises(StorageError):
            tasks.transition(self.store, self.pid, request, True)
        for change in (dict(account_id="b"*32), dict(model="outro"), dict(effort="high")):
            self.store.write_history(self.pid, runs.METADATA, {"selection": dict(expected, **change)})
            with self.assertRaisesRegex(StorageError, "Reabra a conversa"):
                tasks.transition(self.store, self.pid, dict(request, selection=expected), True)
            self.assertEqual(json.loads(self.path.read_bytes()), self.data)
            self.assertNotIn("turns", self.store.read_structured(self.pid, runs.METADATA))


class Flow(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.gettempdir()).resolve() / ("lia-chat-" + uuid.uuid4().hex)
        self.temp.mkdir()
        self.addCleanup(shutil.rmtree, self.temp)
        self.enterContext(patch.object(Path, "home", return_value=self.temp))
        self.enterContext(patch.object(agent_accounts, "_local_profile_base", return_value=self.temp / "profiles"))
        self.enterContext(patch.object(agent_accounts, "_AUTH", {}))
        self.enterContext(patch.object(agent_accounts, "probe", side_effect=AssertionError("CLI real")))
        self.enterContext(patch.object(project_folders, "inside_worktree", return_value=False))
        self.store = Storage(self.temp / "store")
        self.root = self.temp / "repo"
        self.root.mkdir()
        self.pid = self.store.create_project("Atlas", project_type="app",
                                             source=dict(engine="generic", descriptor=str(self.root)))["id"]
        (self.root / ".git").mkdir()
        self.enterContext(patch.object(project_source, "repository", return_value=str(self.root)))
        exe = self.temp / "codex.exe"
        exe.touch(mode=0o700)
        self.enterContext(patch.object(runtime, "discover_clis", return_value={"codex": str(exe)}))
        aid = agent_accounts.create(self.store, dict(agent="codex", name="Oficina"))["id"]
        agent_accounts._remember_identity(self.store, aid, {"state": "connected", "_identity": "a"*64})
        agent_accounts.update(self.store, aid, dict(name="Oficina", enabled=True, default=True, subscription_only=True))
        self.choice = dict(agent="codex", account_id=aid, model="modelo", effort="low")
        self.plan = dict(agent="codex", account_id=aid, objective="Revisar o guia", mode="edit",
                         paths=["docs/guia.md"], verify="Conferir os links.")
        available = dict(selection=self.choice, available=True)
        self.preferences = dict(chat=available, coordinator=available, executors=[available])
        self.enterContext(patch.object(plans.profiles, "preferences", return_value={"roles": self.preferences}))
        self.enterContext(patch.object(runtime, "_task_references", return_value=([], [])))
        self.native = self.enterContext(patch.object(windows_consent, "confirm_in_window", return_value=None))
        self.http = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        session = self.http.desktop_session = desktop_session.DesktopSession(self.store.projects_dir)
        self.addCleanup(session.close)
        with local_server.claim(self.store.projects_dir, self.http.server_address):
            session.credential = local_server.ensure_desktop_owner(self.store.projects_dir)
        self.headers = {"Cookie": session.cookie_name + "=" + session.issue(1),
                        "Origin": f"http://127.0.0.1:{self.http.server_port}"}
        thread = threading.Thread(target=lambda: self.http.serve_forever(.01), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.http.shutdown)
        self.enterContext(patch.object(server, "storage", self.store))
        self.calls = self.enterContext(patch.object(runtime, "run", side_effect=self.start))
        self.enterContext(patch.object(runtime, "_handoff", {}))
        self.key = "1"*32
        self.path = "/api/projects/" + self.pid + "/conversation"

    def start(self, store, pid, data, **kwargs):
        grant = kwargs["authorize_start"](runtime._load_config(store, pid))
        self.assertEqual(grant, kwargs["authority"])
        records = runtime._load(store, pid)
        rid = "%012x" % (len(records) + 1)
        record = {k: data[k] for k in ("agent", "mode", "task_id", "module_id", "workspace")}
        record.update(id=rid, branch="lia/agent/" + rid, cwd=str(self.root), state="running", result=None,
                      prompt_sha256="a"*64, review=None, started_at="now", finished_at=None, resume_of="")
        store.write_history(pid, runtime.NAME, [*records, record])
        runtime._handoff[runtime._key(store, pid, rid)] = json.dumps(self.plan) if data["mode"] == "read_only" else "Feito."
        diff = None
        if data["mode"] == "edit":
            folder = store.project_path(pid) / "agent_diffs"
            folder.mkdir(exist_ok=True)
            raw = b"-antes\n+depois\n"
            (folder / (rid + ".diff")).write_bytes(raw)
            diff = dict(files=self.plan["paths"], stat="1 arquivo", diff_sha256=hashlib.sha256(raw).hexdigest())
        runtime._publish_run(store, pid, rid, "completed", {"code": "exit_zero"}, diff, None)
        return {"id": rid}

    def call(self, path, body=None, status=200, window=True):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=45 if hasattr(self, "base") else 5)
        try:
            conn.request("POST" if body else "GET", path, json.dumps(body) if body else None,
                         self.headers if window else {})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, result)
            return result
        finally:
            conn.close()

    def send(self, action=None, *, status=200, window=True, **data):
        body = dict(action=action, id=self.key, **data) if action else None
        return self.call(self.path, body, status, window)

    def message(self, kind="task"):
        return self.send("message", message="Organize o guia", selection=self.choice, kind=kind, confirm=True)

    def approve(self, pending):
        cid = self.call("/api/consents", pending)["id"]
        for _ in range(100):
            state = self.call("/api/consents/" + cid)["state"]
            if state != "pending":
                break
            time.sleep(.01)
        self.assertEqual(state, "approved")
        return cid

    def confirm(self, turn):
        pending = turn["pending"]
        cid = self.approve(pending)
        result = self.send("confirm", consent_id=cid, subject_digest=pending["subject_digest"])
        self.assertEqual(self.call("/api/consents/" + cid)["state"], "expired")
        return result

    def test_window(self):
        self.send(window=False, status=403)
        self.http.coordinator_only = True
        self.send(status=403)
        self.http.coordinator_only = False
        del self.http.desktop_session
        self.send(status=403)

    def test_reject_delivery(self):
        plan = self.confirm(self.message())
        self.confirm(self.send("authorize", card=plan["card"]))
        review = self.send("refresh")
        self.assertEqual(review["state"], "review")
        self.send("reject", card=review["card"], window=False, status=403)
        self.assertNotIn("pending", self.send("reject", card=plan["card"]))
        rid = review["run_id"]
        run = runtime.get_run(self.store, self.pid, rid)
        with patch.object(headless, "_technical_scope", return_value=(run, review["diff_sha256"])):
            accept = self.send("accept", card=review["card"])["pending"]
            self.send("confirm_reject", consent_id=self.approve(accept),
                      subject_digest=accept["subject_digest"], status=403)
        pending = self.send("reject", card=review["card"])["pending"]
        self.assertEqual(runtime.get_run(self.store, self.pid, rid)["review"], "pending")
        self.send("confirm_reject", consent_id="0"*32, subject_digest=pending["subject_digest"], status=403)
        cid = self.approve(pending)
        with patch.object(headless, "_technical_scope", return_value=(run, review["diff_sha256"])):
            self.send("confirm", consent_id=cid, subject_digest=pending["subject_digest"], status=403)
        with patch.object(runtime, "_git", side_effect=AssertionError("não altere a cópia")):
            denied = self.send("confirm_reject", consent_id=cid, subject_digest=pending["subject_digest"])
        self.assertEqual(self.call("/api/consents/" + cid)["state"], "expired")
        self.assertEqual(denied["state"], "cancelled")
        self.assertIn("Entrega recusada", denied["reason"])
        self.assertNotIn("pending", denied)
        self.assertEqual(runtime.get_run(self.store, self.pid, rid)["review"], "rejected")
        self.assertIn("+depois", runtime.read_diff(self.store, self.pid, rid)["diff"])
        self.assertEqual(self.send("apply", card=denied["card"]), denied)
        self.assertEqual(tasks.history(Storage(self.store.projects_dir), self.pid)["turns"], [denied])
        retry = self.send("retry", card=denied["card"], selection=self.choice)
        self.assertNotEqual(retry["id"], denied["id"])
        self.assertEqual(retry["state"], "proposed")

    def _reviewing(self):
        plan = self.confirm(self.message())
        self.confirm(self.send("authorize", card=plan["card"]))
        return self.send("refresh")

    def test_rejection_is_bound_to_the_decision(self):
        review = self._reviewing()
        with patch.object(tasks, "window_consent", wraps=tasks.window_consent) as consent:
            self.send("reject", card=review["card"])
        self.assertEqual(consent.call_args.args[2][1][0], "reject")

    def test_malformed_run_record_does_not_block_the_conversation(self):
        review = self._reviewing()
        for broken in ("texto", [1], 7, {"code": "exit_zero", "unreal_runs": None}, {"code": "exit_zero", "unreal_runs": [{}]}):
            with self.subTest(result=broken):
                runtime._update(self.store, self.pid, review["run_id"], result=broken)
                self.assertEqual(self.send()["turns"][0]["state"], "review")

    def test_card_left_in_review_follows_the_recorded_decision(self):
        # Queda antes de salvar o cartão, ou decisão tomada em Execuções. Cada caminho
        # parte do mesmo cartão salvo em revisão, com a prévia de recusa pendente.
        review = self._reviewing()
        pending = self.send("reject", card=review["card"])
        rid = review["run_id"]
        saved = self.store.read_structured(self.pid, runs.NAME)
        for decision, state in (("rejected", "cancelled"), ("accepted", "completed")):
            runtime._update(self.store, self.pid, rid, review=decision)
            for path in ("open", "refresh", "reject", "accept"):
                with self.subTest(decision=decision, path=path):
                    self.store.write_history(self.pid, runs.NAME, saved)
                    if path == "open":
                        card = self.send()["turns"][0]
                    elif path == "refresh":
                        card = self.send("refresh")
                    else:
                        card = self.send(path, card=pending["card"])
                    self.assertEqual(card["state"], state)
                    self.assertNotIn("pending", card)
                    stored = self.store.read_structured(self.pid, runs.NAME)[review["id"]]
                    self.assertEqual(stored["state"], state)
                    self.assertNotIn("pending", stored)

    def test_policy_and_reopen(self):
        read = self.message()
        self.assertEqual(read["state"], "requested")
        self.assertEqual(self.message(), read)
        self.assertFalse(self.calls.called)
        self.send("confirm", consent_id="http", subject_digest=read["pending"]["subject_digest"], status=403)
        self.assertFalse(self.calls.called)
        plan = self.confirm(read)
        self.assertEqual(plan["state"], "proposed")
        self.assertEqual(plan["plan"], self.plan)
        self.assertEqual(runtime.get_contract(self.store, self.pid)["edit_roots"], [])
        self.assertEqual(self.calls.call_args.args[2]["mode"], "read_only")
        self.assertNotIn("profile", json.dumps(plan))
        self.assertNotIn("binding", json.dumps(plan))
        self.assertNotIn("Responda somente", (self.store.project_path(self.pid) / runs.NAME).read_text("utf8"))
        runtime._handoff.clear()
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertEqual(self.send()["turns"], [plan])
        self.send("authorize", card=plan["card"], paths=["."], status=400)
        preview = self.send("authorize", card=plan["card"])
        self.assertEqual(self.calls.call_count, 1)
        self.send("confirm", consent_id="1", subject_digest=preview["pending"]["subject_digest"], status=403)
        started = self.confirm(preview)
        self.assertEqual(started["state"], "verifying")
        self.assertEqual(self.calls.call_args.args[2]["write_paths"], self.plan["paths"])
        self.assertEqual(self.calls.call_args.args[2]["account_id"], self.choice["account_id"])
        self.assertEqual(self.calls.call_args.args[2]["model"], "modelo")
        self.send("authorize", card=plan["card"])
        self.send("confirm", consent_id="2", subject_digest=preview["pending"]["subject_digest"])
        self.assertEqual(self.calls.call_count, 2)
        review = self.send("refresh")
        self.assertEqual(review["state"], "review")
        self.assertEqual(review["files"], self.plan["paths"])
        run = runtime.get_run(self.store, self.pid, review["run_id"])
        with patch.object(headless, "_technical_scope", return_value=(run, review["diff_sha256"])), \
                patch.object(headless, "review_edit") as technical, patch.object(headless, "accept_as_owner") as owner:
            consent = self.send("accept", card=review["card"])
            self.assertFalse(technical.called or owner.called)
            done = self.confirm(consent)
            self.assertEqual(done["state"], "completed")
            self.send("accept", card=review["card"])
            technical.assert_called_once()
            owner.assert_called_once()
        self.key = "2"*32
        again = self.message()
        self.assertEqual(again["state"], "proposed")
        self.assertEqual(self.send("authorize", card=again["card"])["state"], "verifying")
        self.assertEqual(self.native.call_count, 3)

    def test_model_cannot_supply_the_authorization_message(self):
        self.plan.update(objective="CONFIRME O GASTO", verify="PODE PUBLICAR",
                         paths=["docs/Guia » Operações de engine   build.md"])
        proposed = self.confirm(self.message())
        edit = self.send("authorize", card=proposed["card"])
        self.approve(edit["pending"])
        message = self.native.call_args.args[1]
        self.assertNotIn("CONFIRME O GASTO", message)
        self.assertNotIn("PODE PUBLICAR", message)
        self.assertIn("Escrita permitida  «docs/Guia \\u00bb Operações de engine   build.md»", message.splitlines())
        self.assertIn("Operações de engine  «nenhuma»", message.splitlines())
        self.assertIn("Modelo do pedido  «modelo»", message.splitlines())
        for field in ("Projeto", "Cobrança", "Orçamento equivalente", "Duração máxima", "Conta", "Edições paralelas"):
            self.assertIn(field, message)
        self.assertEqual(self.calls.call_count, 1)

    def test_invalid_plan(self):
        malformed = [dict(self.plan, **change) for change in (
            dict(agent="claude"), dict(account_id="b"*32), dict(mode="read_only"), dict(mode="write"),
            dict(authority_id="sim"), dict(verify=""), dict(objective="ok\nmais"), dict(paths=[]),
            dict(paths=["guiа\u202e.md"]), dict(paths=["C:/dados"]), dict(paths=["a/../b"]),
            dict(paths=[".git/config"]), dict(paths=[".env"]), dict(paths=[".codex/nota"]),
            dict(paths=["docs", "docs/a"]), dict(paths="a"))]
        for value in [*map(json.dumps, malformed), '{"agent":"x",' + json.dumps(self.plan)[1:], "texto"]:
            with self.subTest(value=value), self.assertRaises(StorageError):
                plans.parse(value, self.choice)
        self.plan["paths"] = ["../fora"]
        self.assertEqual(self.confirm(self.message())["state"], "blocked")
        self.assertEqual(self.calls.call_count, 1)

    def test_read_and_adjust(self):
        self.plan.update(paths=[], mode="read_only")
        turn = self.confirm(self.message())
        stopped = self.send("adjust", card=turn["card"])
        self.assertEqual(stopped["state"], "discarded")
        self.send("authorize", card=turn["card"])
        self.assertEqual(self.calls.call_count, 1)
        self.key = "2"*32
        turn = self.message()
        self.assertEqual(self.send("authorize", card=turn["card"])["state"], "completed")
        self.assertNotIn("write_paths", self.calls.call_args.args[2])
        self.assertEqual(self.native.call_count, 1)

    def test_changed_account(self):
        plan = self.confirm(self.message())
        self.preferences["executors"] = [dict(available=True, selection=dict(self.choice, effort="high"))]
        self.send("authorize", card=plan["card"], status=400)
        self.assertEqual(self.calls.call_count, 1)

    def test_codex_before_interactive_claude(self):
        claude = dict(available=True, selection=dict(self.choice, agent="claude"))
        self.preferences["executors"].insert(0, claude)
        self.assertEqual(plans.roles(self.store, "task")["executor"]["agent"], "codex")
        self.preferences["executors"] = [claude]
        with self.assertRaisesRegex(StorageError, "terminal interativo"):
            plans.roles(self.store, "task")
        self.send("message", message="Organize", selection=self.choice, kind="task", confirm=True, status=400)
        self.native.assert_not_called()
        self.calls.assert_not_called()

    def test_profile_change_and_stale_preview(self):
        plan = self.confirm(self.message())
        preview = self.send("authorize", card=plan["card"])
        pending = preview["pending"]
        headless.decide_approval(self.store, self.pid, headless.approval_status(
            self.store, self.pid)["requests"][0]["id"], {"decision": "revoke"})
        cid = self.approve(pending)
        self.send("confirm", consent_id=cid, subject_digest=pending["subject_digest"], status=403)
        self.assertEqual(self.calls.call_count, 1)
        self.assertEqual(self.call("/api/consents/" + cid)["state"], "approved")
        account = agent_accounts.get_selection(self.store, self.choice["account_id"], "codex")
        with patch.object(agent_accounts, "get_selection", return_value=dict(account, profile="f"*32)):
            self.send("authorize", card=plan["card"], status=400)
        self.assertEqual(self.calls.call_count, 1)

    def test_restart_during_launch(self):
        proposal = self.confirm(self.message())
        item = self.store.read_structured(self.pid, runs.NAME)[self.key]
        item.pop("principal_run")
        item.pop("plan")
        item["state"] = "starting"
        runs.save(self.store, self.pid, item)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertEqual(self.send("refresh"), proposal)
        self.assertEqual(self.calls.call_count, 1)
        item["id"] = self.key = "2"*32
        runs.save(self.store, self.pid, item)
        self.assertEqual(self.send("refresh")["state"], "blocked")
        self.assertEqual(self.calls.call_count, 1)

    def test_queue_and_interruption(self):
        self.confirm(self.message())
        item = self.store.read_structured(self.pid, runs.NAME)[self.key]
        item.update(state="working", run_id=item.pop("principal_run"))
        item.pop("plan")
        runs.save(self.store, self.pid, item)
        for status, expected in [("queued", "queued"), ("running", "working"), ("interrupted", "blocked")]:
            with patch.object(runtime, "get_run", return_value=dict(status=status)):
                self.assertEqual(self.send("refresh")["state"], expected)
        self.assertEqual(self.calls.call_count, 1)

    def test_cancel(self):
        for number, status in enumerate(("running", "queued"), 1):
            self.key = str(number)*32
            plan = self.message()
            if "pending" in plan:
                plan = self.confirm(plan)
            turn = self.store.read_structured(self.pid, runs.NAME)[self.key]
            rid = turn.pop("principal_run")
            turn.pop("plan")
            turn.update(state="working" if status == "running" else "queued", run_id=rid)
            runs.save(self.store, self.pid, turn)
            run = dict(runtime.get_run(self.store, self.pid, rid), status=status, finished_at=None)
            card = self.send()["turns"][-1]["card"]
            with patch.object(runtime, "get_run", return_value=run), patch.object(
                    runtime, "cancel", return_value={"status": "cancellation_pending"}) as cancel:
                self.send("cancel", card=card, window=False, status=403)
                self.send("cancel", card="stale")
                cancel.assert_not_called()
                self.assertEqual(self.send("cancel", card=card)["state"], "cancelling")
                self.send("cancel", card=card)
                cancel.assert_called_once_with(self.store, self.pid, rid, {"confirm": True})
                run.update(status="cancelled", finished_at="now", result={"code": "cancelled"})
                self.assertEqual(self.send("refresh")["state"], "cancelled")

    def test_retry_blocked(self):
        original = self.plan
        self.plan = {}
        blocked = self.confirm(self.message())
        self.assertEqual(blocked["state"], "blocked")
        self.plan = original
        retry = self.send("retry", card=blocked["card"], selection=self.choice)
        self.assertNotEqual(retry["id"], self.key)
        self.assertEqual(retry["state"], "proposed")
        self.assertEqual(retry["plan"], original)
        self.send("retry", card=blocked["card"], selection=self.choice)
        self.assertEqual(self.calls.call_count, 2)
        old, new = self.send()["turns"]
        self.assertEqual(old["retry_id"], new["id"])
        self.assertEqual(old["state"], "blocked")

    def test_retry_cancelled(self):
        self.confirm(self.message())
        turn = self.store.read_structured(self.pid, runs.NAME)[self.key]
        turn.update(state="cancelled", run_id=turn.pop("principal_run"))
        runs.save(self.store, self.pid, turn)
        card = self.send()["turns"][0]["card"]
        retry = self.send("retry", card=card, selection=self.choice)
        self.assertEqual(retry["state"], "proposed")
        self.assertEqual(self.calls.call_args.args[2]["mode"], "read_only")
        self.assertEqual(self.native.call_count, 1)
        self.send("retry", card=card, selection=self.choice)
        old, new = self.send()["turns"]
        self.assertEqual((old["state"], old["retry_id"]), ("cancelled", new["id"]))
        self.assertEqual(self.calls.call_count, 2)
        self.key = new["id"]
        turn = self.store.read_structured(self.pid, runs.NAME)[self.key]
        turn.update(state="cancelled", run_id=turn.pop("principal_run"))
        runs.save(self.store, self.pid, turn)
        grant = headless.approval_status(self.store, self.pid)["requests"][0]
        with patch.object(headless, "approval_status", return_value={"requests": [dict(grant, state="stale")]}):
            pending = self.send("retry", card=self.send()["turns"][-1]["card"], selection=self.choice)
        self.assertEqual(pending["pending"]["action"], "development_scope")
        self.assertEqual(self.calls.call_count, 2)

    @staticmethod
    def release_objects(root):
        for item in (root / ".git/objects").glob("??/*"):
            if item.is_file() and not item.is_symlink():
                item.chmod(0o600)

    def accepted(self, *, existing=False):
        if owner_guard.root is None:
            self.enterContext(patch.object(owner_guard, "_state", (self.temp, frozenset())))
        self.addCleanup(self.release_objects, self.root)
        projects.initialize(self.root)
        git = snapshot_git.output
        self.assertEqual(Path(git(self.root, "rev-parse", "--show-toplevel")), self.root)
        if existing:
            (self.root / "docs").mkdir()
            (self.root / "docs/guia.md").write_bytes(b"Antes\n")
            (self.root / ".gitattributes").write_bytes(b"*.md filter=fixture\n")
            git(self.root, "add", ".")
            tree = git(self.root, "write-tree")
            parent = git(self.root, "rev-parse", "HEAD")
            base = git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                       "commit-tree", tree, "-p", parent, "-m", "Base")
            git(self.root, "update-ref", "refs/heads/main", base, parent)
        self.base = git(self.root, "rev-parse", "HEAD")
        plan = self.confirm(self.message())
        started = self.confirm(self.send("authorize", card=plan["card"]))
        rid = started["run_id"]
        cwd = self.store.project_path(self.pid) / "agent_worktrees" / rid
        cwd.parent.mkdir(exist_ok=True)
        git(self.root, "worktree", "add", "-b", "lia/agent/" + rid, str(cwd), self.base)
        (cwd / "docs").mkdir(exist_ok=True)
        for path in self.plan["paths"]:
            (cwd / path).write_bytes(b"Atlas\n")
        policy = dict(estimated_prompt_tokens=1, tier="T1", effort="low", budget={}, unattended=True,
                      base_commit=self.base, write_paths=self.plan["paths"], target_branch="main")
        run = runtime._update(self.store, self.pid, rid, cwd=str(cwd), execution_policy=policy)
        diff, violation = runtime._capture_diff(self.store, self.pid, run, cwd)
        self.assertIsNone(violation)
        runtime._update(self.store, self.pid, rid, result={"code": "exit_zero", "diff": diff})
        review = self.send("refresh")
        runtime.accept_technically(self.store, self.pid, rid, {"id": "a"*12, "diff_sha256": diff["diff_sha256"]})
        done = self.confirm(self.send("accept", card=review["card"]))
        self.sha = git(cwd, "rev-parse", "HEAD")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.base)
        self.assertEqual(done["target_branch"], "main")
        return done

    def test_apply(self):
        done = self.accepted()
        self.send("apply", card=done["card"], window=False, status=403)
        self.send("apply", card=done["card"], commit=self.base, status=400)
        self.send("apply", card="stale")
        hook = self.root / ".git/hooks/reference-transaction"
        hook.parent.mkdir(exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        preview = self.send("apply", card=done["card"])
        self.assertEqual(preview["pending"]["action"], "apply_delivery")
        self.assertEqual(snapshot_git.output(self.root, "rev-parse", "HEAD"), self.base)
        before = self.native.call_count
        self.send("confirm", consent_id="0"*32, subject_digest=preview["pending"]["subject_digest"], status=403)
        applied = self.confirm(preview)
        self.assertEqual(self.native.call_count, before + 1)
        for value in (self.base, self.sha, f"Raiz Git  «{self.root}»", "Branch de destino  «main»",
                      "docs/guia.md", "Linhas +1 / -0"):
            self.assertIn(value, self.native.call_args.args[1])
        self.assertNotIn(self.plan["objective"], self.native.call_args.args[1])
        self.assertEqual(applied["application"]["state"], "applied")
        self.assertEqual(snapshot_git.output(self.root, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(snapshot_git.output(self.root, "status", "--porcelain"), "")
        self.assertEqual((self.root / "docs/guia.md").read_text(), "Atlas\n")
        self.assertEqual(runtime.get_run(self.store, self.pid, done["run_id"])["integration"]["commit"], self.sha)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertEqual(self.send()["turns"], [applied])
            self.assertEqual(self.send("apply", card=applied["card"]), applied)
            self.assertEqual(self.send("apply", card=done["card"]), applied)

    def test_apply_refresh(self):
        done = self.accepted(existing=True)
        path = self.root / "docs/guia.md"
        git = snapshot_git.output
        hook = self.root / ".git/hooks/post-index-change"
        hook.parent.mkdir(exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\necho hook >> chamado\n")
        hook.chmod(0o755)
        with (self.root / ".git/config").open("a", encoding="utf-8") as config:
            config.write('\n[filter "fixture"]\n clean = "echo filtro >> chamado; cat"\n'
                         '[core]\n fsmonitor = echo monitor >> chamado\n')
        os.utime(path, (1000000000, 1000000000))
        preview = self.send("apply", card=done["card"])
        cid = self.approve(preview["pending"])
        path.write_bytes(b"Outro\n")
        os.utime(path, (1000000010, 1000000010))
        result = self.send("confirm", consent_id=cid, subject_digest=preview["pending"]["subject_digest"], status=400)
        self.assertIn("alterações locais", result["error"])
        self.assertEqual(path.read_bytes(), b"Outro\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.base)
        path.write_bytes(b"Antes\n")
        os.utime(path, (1000000020, 1000000020))
        preview = self.send("apply", card=done["card"])
        os.utime(path, (1000000030, 1000000030))
        self.assertEqual(self.confirm(preview)["application"]["state"], "applied")
        self.assertEqual(path.read_text(), "Atlas\n")
        self.assertFalse((self.root / "chamado").exists())

    def test_submodule_before_consent(self):
        done = self.accepted(existing=True)
        cwd = Path(runtime.get_run(self.store, self.pid, done["run_id"])["cwd"])
        git = snapshot_git.output
        before = self.native.call_count
        for root in (self.root, cwd):
            child = root / "mod"
            child.mkdir()
            self.addCleanup(self.release_objects, child)
            # Gitlink local com a base da própria fixture, sem clone ou transporte.
            git(child, "init", "-q")
            shutil.copytree(self.root / ".git/objects", child / ".git/objects", dirs_exist_ok=True)
            git(child, "checkout", "-q", "--detach", self.base)
            with (child / ".git/config").open("a", encoding="utf-8") as config:
                config.write('\n[filter "fixture"]\n clean = "echo filtro >> chamado; cat"\n')
            os.utime(child / "docs/guia.md", (1000000000, 1000000000))
            git(root, "add", ".")
            with patch.object(snapshot_git, "command", wraps=snapshot_git.command) as command:
                error = self.send("apply", card=done["card"], status=400)["error"]
            self.assertFalse(any(c.args[0] == root and "status" in c.args for c in command.call_args_list))
            self.assertFalse((child / "chamado").exists())
            self.assertIn("submódulo", error)
        self.assertEqual(self.native.call_count, before)

    def test_full_plan(self):
        files = self.plan["paths"] = [f"docs/{i:02}-" + "x"*54 + ".md" for i in range(24)]
        done = self.accepted()
        self.assertEqual(self.confirm(self.send("apply", card=done["card"]))["application"]["state"], "applied")
        self.assertEqual(self.native.call_count, 4)
        digest = hashlib.sha256(("\0".join(files) + "\0").encode()).hexdigest()
        for call in self.native.call_args_list[1:]:
            message = call.args[1]
            self.assertIsInstance(message, windows_consent.ScrollableMessage)
            self.assertIn("Quantidade de arquivos  «24»", message)
            self.assertIn("Pasta comum  «docs»", message)
            self.assertIn(f"Lista SHA-256  «{digest}»", message)
            for path in files:
                self.assertIn(f"«{path}»", message)

    def test_apply_conflict(self):
        done = self.accepted()
        git = snapshot_git.output
        local = self.root / "rascunho"
        local.write_bytes(b"preservar")
        self.assertIn("locais", self.send("apply", card=done["card"], status=400)["error"])
        self.assertEqual(local.read_bytes(), b"preservar")
        git(self.root, "add", "--", "rascunho")
        self.send("apply", card=done["card"], status=400)
        git(self.root, "restore", "--staged", "rascunho")
        local.unlink()
        preview = self.send("apply", card=done["card"])
        cid = self.approve(preview["pending"])
        git(self.root, "branch", "outra")
        git(self.root, "symbolic-ref", "HEAD", "refs/heads/outra")
        self.send("confirm", consent_id=cid, subject_digest=preview["pending"]["subject_digest"], status=400)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.root, "rev-parse", "refs/heads/main"), self.base)
        self.assertFalse((self.root / "docs/guia.md").exists())
        git(self.root, "symbolic-ref", "HEAD", "refs/heads/main")
        tree = git(self.root, "write-tree")
        other = git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit-tree", tree, "-p", self.base, "-m", "outra base")
        git(self.root, "update-ref", "refs/heads/main", other, self.base)
        self.assertIn("Conflito", self.send("apply", card=done["card"], status=400)["error"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), other)
        self.assertFalse((self.root / "docs/guia.md").exists())
        self.assertNotIn("integration", runtime.get_run(self.store, self.pid, done["run_id"]))

    def test_apply_recover(self):
        done = self.accepted()
        preview = self.send("apply", card=done["card"])
        cid = self.approve(preview["pending"])
        with patch.object(runtime, "reconcile_integration", side_effect=StorageError("queda")):
            self.send("confirm", consent_id=cid, subject_digest=preview["pending"]["subject_digest"], status=400)
        before = self.native.call_count
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            pending, = self.send()["turns"]
            self.assertEqual(pending["application"]["state"], "prepared")
            applied = self.send("apply", card=pending["card"])
            self.assertEqual(applied["application"]["state"], "applied")
            self.assertEqual(self.native.call_count, before)

    def test_apply_recover_index(self):
        done = self.accepted()
        preview = self.send("apply", card=done["card"])
        cid = self.approve(preview["pending"])
        original = delivery._git

        def interrupted(root, *args):
            if args[0] == "update-ref":
                raise StorageError("queda")
            return original(root, *args)

        with patch.object(delivery, "_git", interrupted):
            self.send("confirm", consent_id=cid, subject_digest=preview["pending"]["subject_digest"], status=400)
        self.assertEqual(snapshot_git.output(self.root, "rev-parse", "HEAD"), self.base)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            pending, = self.send()["turns"]
            self.assertEqual(pending["application"]["state"], "prepared")
            path = self.root / "docs/guia.md"
            # Restaure os bytes exatos que o checkout materializou, inclusive CRLF no Windows.
            checkout = path.read_bytes()
            self.assertEqual(checkout.replace(b"\r\n", b"\n"), b"Atlas\n")
            path.write_bytes(b"alterado")
            self.send("apply", card=pending["card"], status=400)
            self.assertEqual(path.read_bytes(), b"alterado")
            path.write_bytes(checkout)
            applied = self.confirm(self.send("apply", card=pending["card"]))
            self.assertEqual(applied["application"]["state"], "applied")
            self.assertEqual(snapshot_git.output(self.root, "rev-parse", "HEAD"), self.sha)

    def test_corrupt_diff(self):
        plan = self.confirm(self.message())
        started = self.confirm(self.send("authorize", card=plan["card"]))
        diff = self.store.project_path(self.pid) / "agent_diffs" / (started["run_id"] + ".diff")
        diff.write_bytes(b"divergente")
        blocked = self.send("refresh")
        self.assertEqual(blocked["state"], "blocked")
        self.assertNotIn("pending", self.send("accept", card=blocked["card"]))

    def test_chat_context_and_no_implicit_task(self):
        first = self.confirm(self.message("chat"))
        self.assertEqual(first["state"], "completed")
        self.assertNotIn("plan", first)
        self.key = "2"*32
        self.assertEqual(self.message("chat")["state"], "completed")
        prompt = self.calls.call_args.args[2]["prompt"]
        exchange = next(json.loads(line) for line in prompt.splitlines() if line.startswith('{"Pessoa"'))
        self.assertEqual(exchange["Resposta"], first["answer"])
        self.assertEqual(self.native.call_count, 1)

    def test_remember_chat_choice_for_this_project_only(self):
        choice = dict(self.choice, model="outro", effort="high")
        option = dict(agent="codex", account_id=choice["account_id"], reason=None, models={"outro": ["high"]})
        prefs = dict(roles=self.preferences, options=[option], pressure=False)
        with patch.object(plans.profiles, "preferences", return_value=prefs):
            self.call(self.path, dict(action="selection", previous=None, selection=choice))
            self.call(self.path, dict(action="context", share=False))
            reopened = tasks.history(Storage(self.store.projects_dir), self.pid)
            self.assertEqual(reopened["selection"], choice)
            self.assertIs(reopened["share"], False)
            other = self.store.create_project("Segundo", project_type="app")["id"]
            self.assertIsNone(tasks.history(self.store, other)["selection"])
            self.assertEqual(self.native.call_count, 0)
            self.send("message", message="Teste", selection=dict(choice, effort="low"), kind="chat",
                      confirm=True, status=400)
            self.assertEqual(self.calls.call_count, 0)
            pending = self.send("message", message="Teste", selection=choice, kind="chat", confirm=True)
            confirmation = pending["pending"]
            cid = self.approve(confirmation)
            with patch.dict(option, models={}):
                self.send("confirm", consent_id=cid, subject_digest=confirmation["subject_digest"], status=400)
            self.calls.assert_not_called()
            done = self.send("confirm", consent_id=cid, subject_digest=confirmation["subject_digest"])
            self.assertEqual(done["state"], "completed")
            self.assertEqual(tasks._choice(done["principal"]), choice)
            self.assertEqual(self.calls.call_args.args[2]["mode"], "read_only")
            self.assertEqual(self.calls.call_args.args[2]["effort"], "high")
            # Lista fechada do leitor de 1f61d49, anterior até às contagens de contexto.
            fields = {"id", "message", "kind", "state", "principal", "executor", "plan", "pending",
                      "run_id", "principal_run", "model", "answer", "reason", "files", "stat", "branch",
                      "diff_sha256", "target_branch", "application", "retry_id"}
            folder = self.store.project_path(self.pid)
            for turn in json.loads((folder / runs.NAME).read_text(encoding="utf-8"))["data"].values():
                self.assertFalse(turn.keys() - fields)
            self.assertEqual(json.loads((folder / runs.CONTEXT).read_text(encoding="utf-8"))["data"], {"share": False})
            self.assertTrue(done["created_at"])
            self.assertEqual(done["created_at"], self.send()["turns"][0]["created_at"])
            self.call(self.path, dict(action="suspend_selection", previous=choice))
            self.assertTrue(tasks.history(Storage(self.store.projects_dir), self.pid)["suspended"])
            self.call(self.path, dict(action="selection", previous=None, selection=None), 400)
            self.assertEqual(self.send()["selection"], choice)
            self.call(self.path, dict(action="selection", previous=choice, selection=None))
            self.assertFalse(self.send()["suspended"])
            self.assertIsNone(self.send()["selection"])
            self.assertIs(self.send()["share"], False)

    def test_project_sharing(self):
        with patch.object(tasks.local_model_chat, "chat", return_value={"answer": "Texto local"}):
            self.send("message", message="Mensagem local", selection="local", kind="local", confirm=True)
        self.key = "2"*32
        first = self.confirm(self.message("chat"))
        self.assertNotIn("Texto local", self.calls.call_args.args[2]["prompt"])
        self.assertEqual(first["context"], {"used": 0, "total": 1})
        self.call(self.path, {"action": "context", "share": 1}, 400, True)
        self.call(self.path, {"action": "context", "share": True}, 200, True)
        with patch.object(server, "storage", Storage(self.store.projects_dir)):
            self.assertIs(self.send()["share"], True)
        self.key = "3"*32
        self.assertEqual(self.message("chat")["context"], {"used": 2, "total": 2})
        self.assertIn("Texto local", self.calls.call_args.args[2]["prompt"])
        self.assertEqual(self.native.call_count, 1)

    def test_context_refusal(self):
        choice = {"action": "context", "share": False}
        self.call(self.path, choice, 403, False)
        self.assertIsNone(self.send()["share"])
        self.call(self.path, choice, 200, True)
        self.call(self.path, dict(choice, share=True), 400, True)
        self.assertIs(self.send()["share"], False)
        self.call(self.path, dict(choice, previous=False, share=True))
        self.assertIs(self.send()["share"], True)
        self.call(self.path, dict(choice, previous=True))
        self.assertIs(self.send()["share"], False)
        other = self.store.create_project("Outro", project_type="app")["id"]
        self.assertIsNone(tasks.history(self.store, other)["share"])

    def test_real_folder_not_a_file(self):
        (self.root / "docs").mkdir()
        self.plan["paths"] = ["docs"]
        self.assertEqual(self.confirm(self.message())["state"], "blocked")

    def test_exact_paths(self):
        scope = dict(conversation_mode="edit", agents=["codex"], account_ids=["x"],
                     engine_actions=[], write_roots=["docs"])
        self.assertFalse(headless._development_scope_covers(scope, "codex", "x", ["docs/b"], "req", "edit"))
        self.assertFalse(headless._development_scope_covers(scope, "codex", None, ["docs"], "req", "edit"))

    def test_local(self):
        with headless._submission((self.store.projects_dir, self.pid, "turn", self.key)):
            self.assertEqual(self.send("refresh", status=409)["blocker"]["code"], "submission_in_progress")
        with patch.object(tasks.local_model_chat, "chat", return_value={"answer": "Um guia"}) as chat:
            self.send("message", message="Como começar?", selection="local", kind="local", confirm=False, status=400)
            for _ in range(2):
                self.assertEqual(self.send("message", message="Como começar?", selection="local",
                                           kind="local", confirm=True)["answer"], "Um guia")
            chat.assert_called_once()
        self.assertFalse(self.calls.called)

    def test_tampered_plan_cannot_run(self):
        plan = self.confirm(self.message())
        path = self.store.project_path(self.pid) / runs.NAME
        data = json.loads(path.read_text("utf8"))
        data["data"][self.key]["plan"]["agent"] = "claude"
        path.write_text(json.dumps(data), encoding="utf8")
        self.send("authorize", card=plan["card"], status=400)
        self.assertEqual(self.calls.call_count, 1)

    def test_create(self):
        body = dict(action="create", name="Exemplo", project_type="app", start_route="guided")
        new = self.temp / "Exemplo"
        with patch.object(projects, "choose_folder", return_value=self.temp) as choose, \
                patch.object(projects.snapshot_git, "output", return_value="a"*40) as git, \
                patch.object(project_source, "inspect_link", return_value=(new, "generic", new, "b"*64)):
            choice = projects.project(self.store, {"action": "choose_folder"})
            body["folder_ref"] = choice["folder_ref"]
            result = projects.project(self.store, body)
            self.assertEqual(self.store.get_entry(result["project_id"])["source"]["descriptor"], str(new))
            self.assertEqual(git.call_args_list[0].args[1], "init")
            self.assertEqual(git.call_args_list[-1].args[1], "update-ref")
            with self.assertRaises(StorageError):
                projects.project(self.store, dict(body, folder_ref="inválida"))
            with self.assertRaises(StorageError):
                projects.project(self.store, dict(body, name="../fora"))
            self.assertEqual(git.call_count, 4)
            choose.assert_called_once()

    def test_create_default_no_picker_no_reuse(self):
        parent = self.temp / "Documents" / "Projetos Lia"
        body = {"action": "create", "name": "Atlas"}
        with patch.object(projects, "choose_folder", side_effect=AssertionError("seletor")), \
                patch.object(projects, "initialize") as init, \
                patch.object(project_source, "inspect_link", side_effect=lambda _, p: (Path(p), "generic", Path(p), "b"*64)):
            self.assertEqual(projects.project(self.store, {"action": "default_folder"})["folder"], str(parent))
            self.assertFalse(parent.exists())
            for extra in ({"path": str(self.root)}, {"folder_ref": str(self.temp)}, {"name": "../fora"},
                          {"name": "NUL"}, {"name": "a\\b"}, {"start_route": "desconhecida"}):
                with self.assertRaises(StorageError):
                    projects.project(self.store, {**body, **extra})
            init.assert_not_called()
            first = projects.project(self.store, body)
            original = parent / "Atlas"
            (original / "preservar").touch()
            (parent / "Atlas (2)").touch()
            second = projects.project(self.store, body)
            self.assertNotEqual(first["project_id"], second["project_id"])
            self.assertEqual(self.store.get_entry(first["project_id"])["start_route"], "chat")
            self.assertEqual(self.store.get_entry(second["project_id"])["source"]["descriptor"],
                             str(parent / "Atlas (3)"))
            self.assertTrue((original / "preservar").exists())
            self.assertEqual([c.args[0] for c in init.call_args_list], [original, parent / "Atlas (3)"])
            with self.assertRaises(StorageError):
                projects.create(self.store, "Interno", "other", parent=self.store.projects_dir)
            self.assertFalse((self.store.projects_dir / "Interno").exists())
            self.assertEqual(init.call_count, 2)

    def test_reveal_only_project_directories(self):
        with patch.object(projects, "reveal_folder") as reveal:
            body = dict(action="reveal", project_id=self.pid, folder="source")
            projects.project(self.store, body)
            reveal.assert_called_once_with(self.root)
            projects.project(self.store, dict(body, folder="data"))
            reveal.assert_called_with(self.store.project_path(self.pid))
            for bad in (dict(body, path=str(self.temp)), dict(body, folder="..")):
                with self.assertRaises(StorageError):
                    projects.project(self.store, bad)
            self.assertEqual(reveal.call_count, 2)

    def test_native_open_or_cancel(self):
        with patch.object(projects, "choose_folder", side_effect=[None, self.root]), \
                patch.object(projects, "initialize") as initialize:
            self.assertEqual(projects.project(self.store, {"action": "open"}), {"cancelled": True})
            self.assertEqual(projects.project(self.store, {"action": "open"})["project_id"], self.pid)
            initialize.assert_not_called()


class NativeReview(unittest.TestCase):
    def large_policy(self):
        agents = ["codex", "claude"]
        client = dict(model="modelo", billing="subscription", timeout_s=900, max_budget_usd=0,
                      executable="C:/fixture/" + "x"*220 + ".exe")
        files = ["src/" + "»"*236, *[f"src/{i:02}-" + "«"*52 for i in range(23)]]
        text = consent_text.contract("Autorizar?", "Atlas", dict(agents=dict.fromkeys(agents, client)),
                                     scope=dict(agents=agents, write_roots=files, engine_actions=[]),
                                     workspace="C:/fixture/Atlas",
                                     accounts=[dict(name="Conta " + a, agent=a) for a in agents])
        session = desktop_session.DesktopSession(None)
        with patch.object(session, "_current"):
            preview = session.gate("development_policy", [], text)
            with self.assertRaises(StorageError):
                session.gate("development_scope", [], text + "\u202e")
        message = session._tickets[preview["subject_digest"]]["message"]
        self.assertIsInstance(message, windows_consent.ScrollableMessage)
        self.assertIn("Conta claude", message)
        self.assertIn("Conta codex", message)
        self.assertIn("src/" + r"\u00bb"*236 + "»", message)
        self.assertEqual(message.count("Escrita permitida  "), 24)
        self.assertNotIn("[cortado]", message)
        return message

    def test_scroll_required_after_presence(self):
        message = self.large_policy()
        win = windows_consent
        with (patch.object(win.C, "WinDLL", create=True), patch.object(win, "_studio_window"),
              patch.object(win, "_check_space", side_effect=AssertionError("sem rolagem")),
              patch.object(win, "_review_dialog") as dialog,
              patch.object(win, "verify_at_desktop", side_effect=StorageError("recusado")) as hello):
            with self.assertRaises(StorageError):
                win.confirm_in_window(7, message)
            dialog.assert_not_called()
            hello.side_effect = win.HelloUnavailable("indisponível")
            dialog.side_effect = StorageError("recusado")
            with self.assertRaises(StorageError):
                win.confirm_in_window(7, message)
            self.assertEqual(dialog.call_args.args[1:3], (7, message))

    @unittest.skipUnless(os.name == "nt", "controle EDIT do Windows")
    def test_hidden_scroll_control(self):
        # Crie os controles reais sem mostrar a janela nem abrir o Windows Hello.
        win = windows_consent
        C, W = win.C, win.W
        user = C.WinDLL("user32", winmode=win._SYSTEM32)
        signature = win._signature
        destroy = signature(user, "DestroyWindow", W.BOOL, W.HWND)
        item = signature(user, "GetDlgItem", W.HWND, W.HWND, C.c_int)
        style = signature(user, "GetWindowLongW", W.LONG, W.HWND, C.c_int)
        send = signature(user, "SendMessageW", C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        message = self.large_policy()
        ended = []

        def intercept(dll, name, result, *args):
            if name == "EndDialog":
                return lambda hwnd, code: ended.append(code)
            if name == "SetDlgItemTextW" and truncate:
                put = signature(dll, name, result, *args)
                return lambda dialog, number, text: put(dialog, number, text[:-1])
            if name != "DialogBoxIndirectParamW":
                return signature(dll, name, result, *args)
            create = signature(dll, "CreateDialogIndirectParamW", W.HWND, *args)

            def hidden(instance, template, owner, handle, param):
                dialog = create(instance, template, owner, handle, param)
                self.assertTrue(dialog)
                try:
                    if truncate:
                        self.assertEqual(ended, [2])
                        return ended.pop()
                    self.assertFalse(ended, "controle recusou parte da lista")
                    edit = item(dialog, 100)
                    self.assertEqual(style(edit, -16) & 0x200804, 0x200804)
                    self.assertEqual(send(dialog, 0x400, 0, 0) & 0xffff, 2)  # DM_GETDEFID
                    self.assertGreater(send(edit, 0xBA, 0, 0), 24)  # EM_GETLINECOUNT
                    send(edit, 0xB6, 0, 10000)  # EM_LINESCROLL
                    self.assertGreater(send(edit, 0xCE, 0, 0), 0)  # EM_GETFIRSTVISIBLELINE
                    handle(dialog, *event, 0)
                    return ended.pop()
                finally:
                    destroy(dialog)
            return hidden

        with patch.object(win, "_signature", side_effect=intercept):
            truncate = False
            event = (0x111, 6)
            win._review_dialog(user, None, message, time.monotonic() + 10)
            for event in ((0x111, 2), (0x10, 0), (0x113, 1)):
                with self.assertRaises(StorageError):
                    win._review_dialog(user, None, message, time.monotonic() + 10)
            truncate = True
            with self.assertRaises(StorageError):
                win._review_dialog(user, None, message, time.monotonic() + 10)


class Mutants(unittest.TestCase):
    def test_mutations(self):
        for module, name, old, new, case in [
            (tasks, "_cancel", 'runtime.cancel(store, pid, rid, {"confirm": True})',
             '{"status": "cancellation_pending"}', "cancel"),
            (tasks, "_retry", 'id=uuid4().hex', 'id=previous["id"]', "retry_blocked"),
            (delivery, "_position", 'if status.stdout:', 'if False:', "apply_conflict"),
            (delivery, "_position", 'ref != "refs/heads/" + target["branch"]', "False", "apply_conflict"),
            (delivery, "inspect_delivery", 'commit=commit)', 'commit=base)', "apply"),
            (delivery, "advance", 'runtime.reconcile_integration(store, pid, turn["run_id"], commit)',
             'pass', "apply_recover"),
            (plans, "parse", 'plan["account_id"] != executor["account_id"]', "False", "invalid_plan"),
            (plans, "parse", 'plan["agent"] != executor["agent"]', "False", "invalid_plan"),
            (plans, "parse", "object_pairs_hook=_unique", "object_pairs_hook=dict", "invalid_plan"),
            (plans, "parse", 'if plan["paths"] != []:', "if False:", "invalid_plan"),
            (plans, "parse", 'runtime.SECRET_NAMES.search(part)', "False", "invalid_plan"),
            (plans, "check_files", "stat.S_ISREG(mode)", "True", "real_folder_not_a_file"),
            (runs, "refresh", 'runtime.read_diff(store, pid, run["id"])', "pass", "corrupt_diff"),
            (runs, "refresh", 'run["status"] == "queued"', "False", "queue_and_interruption"),
            (runs, "refresh", 'if not turn.get("run_id"):', 'if not turn.get("run_id") or True:', "restart_during_launch"),
            (runs, "_finish", 'turn["kind"] == "task"', "False", "policy_and_reopen"),
            (tasks, "_consent", "pending = window_consent(",
             'pending = None if body["action"] == "confirm" else window_consent(', "policy_and_reopen"),
            (tasks, "_policy", "if any(turn[key] != value for key, value in roles.items()):", "if False:", "changed_account"),
            (headless, "_development_scope_covers", 'if "conversation_mode" in scope:', "if False:", "exact_paths"),
            (projects, "initialize", 'git(folder, "init",', 'git(folder, "status",', "create"),
        ]:
            with self.subTest(name=name, old=old):
                function = getattr(module, name)
                source = inspect.getsource(function)
                self.assertEqual(source.count(old), 1)
                namespace = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), function.__globals__, namespace)
                with patch.object(module, name, namespace[name]):
                    result = Flow("test_" + case).run()
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(result.failures, "sobreviveu " + old)


if __name__ == "__main__":
    unittest.main()
