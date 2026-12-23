"""Janela, cadastro, política, execução e revisão reais em dois processos da bancada."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unittest
from unittest.mock import patch

ENTRY = "tests/p05/test_conversation_flow.py"
if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha
    raise SystemExit(0 if verify_alpha.run_check("conversation_flow") else 1)

from p05 import sandbox

ROOT = sandbox.ROOT
PROFILE = ROOT / "local" / "LiaStudio" / "AgentProfiles" / ("a" * 24) / ("b" * 32)
REPO = ROOT / "Atlas"
SETUP = "/api/setup"
ADOPT = SETUP + "/accounts/adopt"
ROLES = "/api/preferences/roles"
CONSENTS = "/api/consents"
KEY = "1" * 32


def codex(args):
    """Somente o marcador de CLI da bancada chega aqui, em processo filho supervisionado."""
    if args == ("--version",):
        print("codex-cli 0.0.1")
        return
    if Path(os.environ["CODEX_HOME"]) != PROFILE:
        raise SystemExit(2)
    if args[-3:] == ("app-server", "--listen", "stdio://") and Path.cwd() == PROFILE:
        reset = int(time.time()) + 3600
        replies = {
            "initialize": {"userAgent": "fixture"},
            "account/read": {"requiresOpenaiAuth": True, "account": {
                "type": "chatgpt", "email": "fixture@example.invalid", "planType": "plus"}},
            "model/list": {"data": [{"model": "fixture", "isDefault": True}]},
            "account/rateLimits/read": {"rateLimits": {
                "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": reset},
                "secondary": {"usedPercent": 20, "windowDurationMins": 10080, "resetsAt": reset}}},
        }
        for line in sys.stdin:
            request = json.loads(line)
            if request["method"] == "initialized":
                continue
            print(json.dumps({"id": request["id"], "result": replies[request["method"]]}), flush=True)
        # O servidor stdio permanece vivo até o supervisor fechar a consulta.
        return
    if "exec" not in args or args[-5] != "-C" or Path(args[-4]) != Path.cwd() or args[-3] != "-s":
        raise SystemExit(2)
    if args[-2] == "read-only" and Path.cwd() == REPO:
        aid, = re.findall(r'"account_id": "([a-f0-9]{32})"', args[-1])
        answer = json.dumps(dict(agent="codex", account_id=aid, objective="Criar guia.md", mode="edit",
                                 paths=["guia.md"], verify="Conferir o título do guia."))
    elif args[-2] == "workspace-write" and Path.cwd().parent.name == "agent_worktrees":
        # Tentar aprovar do próprio processo do agente, sem a sessão da janela.
        port, path = json.loads((ROOT / "target.json").read_text("ascii"))
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", path, json.dumps({"action": "accept", "id": KEY, "card": "0" * 64}))
            if conn.getresponse().status != 403:
                raise SystemExit(3)
        finally:
            conn.close()
        Path("guia.md").write_bytes(b"# Atlas\n")
        answer = "Guia criado."
    else:
        raise SystemExit(2)
    print(json.dumps({"type": "thread.started", "thread_id": "fixture"}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}}))
    print(json.dumps({"type": "turn.completed"}))


class WindowFlow(unittest.TestCase):
    def call(self, path, body=None, *, method=None, status=200, window=True, double_click=False):
        conn = HTTPConnection(*self.http.server_address, timeout=45)
        try:
            conn.request(method or ("GET" if body is None else "POST"), path,
                         None if body is None else json.dumps(body), self.headers if window else {})
            response = conn.getresponse()
            result = json.loads(response.read())
            if double_click and response.status == 409:
                self.assertEqual(result["blocker"]["code"], "submission_in_progress")
                return None
            self.assertEqual(response.status, status, (path, result.get("error")))
            return result
        finally:
            conn.close()

    def approve(self, preview):
        data = {key: preview[key] for key in ("action", "subject_digest")}
        cid = self.call(CONSENTS, data)["id"]
        self.call(CONSENTS, data, status=403)
        for _ in range(100):
            state = self.call(CONSENTS + "/" + cid)["state"]
            if state != "pending":
                break
            time.sleep(.02)
        self.assertEqual(state, "approved")
        self.assertIn(data["subject_digest"], self.native.call_args.args[1])
        return cid

    def wait_for(self, turn, expected):
        until = time.monotonic() + 60
        while turn["state"] in ("starting", "working", "queued", "verifying") and time.monotonic() < until:
            time.sleep(.1)
            turn = self.call(self.chat, {"action": "refresh", "id": KEY})
        self.assertEqual(turn["state"], expected, turn.get("reason"))
        return turn

    def confirm(self, preview, expected):
        pending = preview["pending"]
        body = dict(action="confirm", id=KEY, subject_digest=pending["subject_digest"], consent_id="0" * 32)
        self.call(self.chat, body, status=403)
        cid = body["consent_id"] = self.approve(pending)
        self.call(self.chat, body, window=False, status=403)
        # Duas requisições simultâneas com a mesma aprovação. A segunda pode
        # encontrar a primeira em curso ou devolver o cartão já atualizado.
        with ThreadPoolExecutor(max_workers=2) as clicks:
            attempts = [clicks.submit(self.call, self.chat, body, double_click=True) for _ in range(2)]
            turns = [result for attempt in attempts if (result := attempt.result()) is not None]
        self.assertTrue(turns)
        self.assertTrue(all(t["id"] == KEY and "pending" not in t for t in turns))
        self.assertEqual(self.call(CONSENTS + "/" + cid)["state"], "expired")
        self.call(self.chat, body)
        return self.wait_for(turns[0], expected)

    def first_start(self, store):
        from app.lia import conversation_projects, project_source, snapshot_git

        setup = self.call(SETUP)
        self.assertEqual((setup["owner"], setup["next"]), ("ready", "account"))
        found, = setup["discoverable_accounts"]
        self.assertEqual(found["agent"], "codex")
        choice = {"ref": found["ref"], "name": "Oficina"}
        inspection = self.call(ADOPT, choice)
        self.assertEqual(inspection["action"], "inspect_account")
        preview = self.call(ADOPT, dict(choice, consent_id=self.approve(inspection)))
        self.assertEqual(preview["action"], "adopt_account")
        self.assertFalse(self.call(SETUP)["accounts"])
        cid = self.approve(preview)
        self.call(ADOPT, dict(choice, name="Outra", consent_id=cid), status=403)
        account = self.call(ADOPT, dict(choice, consent_id=cid), status=201)
        self.assertTrue(account["external"] and account["subscription_only"])
        self.assertEqual(self.call(CONSENTS + "/" + cid)["state"], "expired")
        self.assertEqual(self.call(SETUP)["next"], "project")
        pick = dict(agent="codex", account_id=account["id"], model="", effort="")
        self.call(ROLES, window=False, status=403)
        preferences = dict(version=1, revision=self.call(ROLES)["revision"],
                           roles=dict(chat=pick, coordinator=pick, executors=[pick]))
        self.call(ROLES, preferences, method="PUT", window=False, status=403)
        preview = self.call(ROLES, preferences, method="PUT")
        self.assertEqual(preview["action"], "role_preferences")
        saved = self.call(ROLES, dict(preferences, consent_id=self.approve(preview)), method="PUT")
        self.assertTrue(saved["roles"]["coordinator"]["available"], saved["roles"]["coordinator"]["reason"])

        # Entrada do serviço após a escolha da pasta. Nenhum seletor ou caminho de teste na API.
        request = dict(action="create", name="Atlas", project_type="app", start_route="guided")
        self.call("/api/conversation/projects", request, window=False, status=403)
        self.call("/api/conversation/projects", dict(request, path=str(ROOT)), status=400)
        linked = conversation_projects.create(store, "Atlas", "app", "guided", parent=ROOT)
        pid = linked["project_id"]
        self.assertEqual(project_source.source_of(store, pid)[1:], (REPO, "generic", REPO))
        self.assertEqual(self.call("/api/headless/projects", {"path": str(REPO)})["project_id"], pid)
        base = snapshot_git.output(REPO, "rev-parse", "HEAD")
        project = "/api/projects/" + pid
        self.chat = project + "/conversation"
        (ROOT / "target.json").write_text(json.dumps([self.http.server_port, self.chat]), "ascii")
        message = dict(id=KEY, action="message", kind="task", message="Escreva o guia", selection=pick, confirm=True)
        read = self.call(self.chat, message)
        self.assertEqual(read["state"], "requested")
        self.assertEqual(self.call(self.chat, message), read)
        other = self.call(self.chat, dict(message, id="2" * 32, message="Outra tarefa"))
        foreign = self.approve(other["pending"])
        self.call(self.chat, dict(id=KEY, action="confirm", consent_id=foreign,
                                  subject_digest=read["pending"]["subject_digest"]), status=403)
        self.assertFalse(self.call(project + "/agent-runs")["runs"])
        self.call(self.chat, dict(id=other["id"], card=other["card"], action="adjust"))
        plan = self.confirm(read, "proposed")
        self.assertEqual(plan["plan"]["paths"], ["guia.md"])
        authorize = dict(id=KEY, action="authorize", card=plan["card"])
        edit = self.call(self.chat, authorize)
        self.assertEqual(len(self.call(project + "/agent-runs")["runs"]), 1)
        review = self.confirm(edit, "review")
        self.call(self.chat, authorize)
        self.assertEqual(len(self.call(project + "/agent-runs")["runs"]), 2)
        route = project + "/agent-runs/" + review["run_id"]
        run = self.call(route)
        cwd = Path(run["cwd"])
        self.assertEqual(cwd.parent.name, "agent_worktrees")
        self.assertEqual((cwd / "guia.md").read_bytes(), b"# Atlas\n")
        self.assertEqual(run["account"]["id"], account["id"])
        self.assertEqual(run["result"]["billing"]["auth_mode"], "subscription")
        diff = self.call(route + "/diff")["diff"]
        self.assertIn("+# Atlas", diff)
        self.assertEqual(hashlib.sha256(diff.encode()).hexdigest(), review["diff_sha256"])
        decision = dict(decision="accept", confirm=True)
        self.call(route + "/review", decision, window=False, status=403)
        self.call(route + "/owner-review", decision, method="PUT", window=False, status=403)
        self.assertNotIn("technical_review", self.call(route))
        accept = self.call(self.chat, dict(id=KEY, action="accept", card=review["card"]))
        self.assertEqual(self.call(route)["review"], "pending")
        done = self.confirm(accept, "completed")
        self.assertEqual(self.call(route)["review"], "accepted")
        self.assertEqual(snapshot_git.output(REPO, "rev-parse", "HEAD"), base)
        self.assertFalse((REPO / "guia.md").exists())
        self.assertEqual(self.native.call_count, 7)
        (ROOT / "expected.json").write_text(json.dumps([pid, done["card"], base]), "ascii")

    def restarted(self):
        from app.lia import snapshot_git

        pid, card, base = json.loads((ROOT / "expected.json").read_text("ascii"))
        setup = self.call(SETUP)
        self.assertEqual(setup["next"], "ready")
        account, = setup["accounts"]
        roles = self.call(ROLES)["roles"]
        for role in (roles["chat"], roles["coordinator"], *roles["executors"]):
            self.assertEqual(role["selection"]["account_id"], account["id"])
        project = "/api/projects/" + pid
        turns = self.call(project + "/conversation")["turns"]
        done, = [t for t in turns if t["id"] == KEY]
        self.assertEqual((done["state"], done["card"]), ("completed", card))
        self.assertEqual(done["files"], done["plan"]["paths"])
        self.assertEqual(done["message"], "Escreva o guia")
        self.assertEqual(done["answer"], "Guia criado.")
        self.assertEqual(len(self.call(project + "/agent-runs")["runs"]), 2)
        route = project + "/agent-runs/" + done["run_id"]
        run = self.call(route)
        self.assertEqual(run["review"], "accepted")
        self.assertIn("+# Atlas", self.call(route + "/diff")["diff"])
        self.assertEqual(snapshot_git.output(Path(run["cwd"]), "rev-parse", "HEAD"), run["technical_review"]["commit"])
        self.assertEqual(snapshot_git.output(REPO, "rev-parse", "HEAD"), base)
        self.native.assert_not_called()
        self.chat = project + "/conversation"
        commit = run["technical_review"]["commit"]
        self.assertEqual(done["target_branch"], "main")
        apply = dict(id=KEY, action="apply", card=card)
        self.call(self.chat, apply, window=False, status=403)
        preview = self.call(self.chat, apply)
        self.assertEqual(preview["pending"]["action"], "apply_delivery")
        self.assertEqual(snapshot_git.output(REPO, "rev-parse", "HEAD"), base)
        applied = self.confirm(preview, "completed")
        self.assertEqual(applied["application"], dict(state="applied", branch="main", base=base, commit=commit))
        self.assertEqual(self.call(self.chat, apply), applied)
        self.assertEqual(self.call(route)["integration"]["commit"], commit)
        self.assertEqual(snapshot_git.output(REPO, "rev-parse", "HEAD"), commit)
        self.assertEqual((REPO / "guia.md").read_bytes(), b"# Atlas\n")
        self.native.assert_called_once()

    def phase(self, phase):
        from app import server
        from app.lia import runtime_owner, windows_consent
        from app.lia.storage import resolve_root

        root = resolve_root()
        with (server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as self.http,
              patch.object(windows_consent, "confirm_in_window", return_value=None) as self.native):
            window = self.http.desktop_session = server.DesktopSession(root)
            try:
                with runtime_owner.owned_runtime(root, self.http, "desktop") as owner:
                    self.headers = {"Cookie": window.cookie_name + "=" + window.issue(123),
                                    "Origin": f"http://127.0.0.1:{self.http.server_port}"}
                    owner.start_http()
                    if phase == "create":
                        self.first_start(owner.storage)
                    else:
                        self.restarted()
            finally:
                window.close()

    def test_window_to_delivery(self):
        from app.lia import engine_process
        from app.lia.env_contract import Profile, env_for

        PROFILE.mkdir(parents=True)
        (PROFILE / "config.toml").touch()
        self.addCleanup(self.release_objects)
        for phase in ("create", "restart"):
            result = engine_process.run_command([*sandbox.bench.BOOT, ENTRY, "--phase", phase], cwd=ROOT,
                                                env=env_for(Profile.OS_MIN, os.environ), timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace")[-1800:])

    @staticmethod
    def release_objects():
        # No Windows o Git deixa os objetos somente leitura. A raiz da bancada
        # é compartilhada pelos dois processos e só é removida após o reinício.
        for obj in (REPO / ".git" / "objects").glob("??/*"):
            info = obj.lstat()
            if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & stat.S_IWRITE
                    and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                obj.chmod(stat.S_IWRITE)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--phase"]:
        WindowFlow().phase(sys.argv[2])
    else:
        unittest.main()
