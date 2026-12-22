"""Bancada da janela. Não abre o desktop nem consulta um provedor."""
import json
import inspect
import io
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import homologa_janela as h
from app.lia import consent_monitor


def prompts():
    from app.lia import consent_text

    profile = "\nPerfil  «Perfil do Studio abc123»\nAgente  «Codex»\nConta  «Conta do Studio»"
    agent = dict(billing="subscription", max_budget_usd=0, timeout_s=60, model="", executable="codex.exe")

    def contract(paths):
        return consent_text.contract("Autorizar a política de desenvolvimento?", "Atlas",
                                     {"agents": {"codex": agent}},
                                     scope=dict(agents=["codex"], engine_actions=[], write_roots=paths),
                                     accounts=[dict(agent="codex", name="Conta do Studio")])

    return {
        "consultar": "Consultar a identidade e a assinatura no cliente oficial?" + profile,
        "adotar": "Vincular a conta com uso exclusivo da assinatura?" + profile +
                  "\nIdentidade  «te…@example.invalid»\nPlano  «plus»",
        "mensagem": contract([]),
        "autorizar": contract(["guia.md"]),
        "aceite": consent_text.delivery("Aceitar a entrega na branch da tarefa? A branch do projeto ficará intacta.",
                                        "Atlas", "abc", {"branch": "lia/agent/abc"}, "d" * 64, files=["guia.md"]),
        "aplicar": consent_text.delivery("Aplicar ao projeto por avanço local da branch?", "Atlas", "abc",
                                         {"branch": "lia/agent/abc"}, "d"*64, files=["guia.md"], commit="c"*40)
                   + "\nBranch de destino  «main»\nBase  «" + "b"*40 + "»\nResumo Git  «Linhas +1 / -0 · Binários 0»",
    }


class WindowFixture(unittest.TestCase):
    def folder(self):
        # O mkdir(0700) do TemporaryDirectory no Windows 3.13+ restringe o segundo SID da bancada.
        folder = Path(tempfile.gettempdir()).resolve() / ("homologa-" + uuid.uuid4().hex)
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder)
        return folder


class Supervisor(WindowFixture):
    def test_paths_without_is_junction(self):
        out = self.folder()
        with self.subTest(path="externo"):
            root = out / "perfil"
            root.mkdir()
            with patch.object(Path, "is_junction", create=True, side_effect=AssertionError("Python 3.12")), \
                    patch.object(h, "REPO", out / "studio"), patch.object(os.path, "lexists", return_value=False):
                self.assertEqual(h.external(out), out)
                original = Path.lstat

                def reparse(path):
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                                           st_ino=42) if path == out else original(path)

                with patch.object(Path, "lstat", reparse):
                    with self.assertRaises(RuntimeError):
                        h.external(root)
                    with self.assertRaises(RuntimeError):
                        h.cleanup(root, out)
                self.assertTrue(root.is_dir())
                h.cleanup(root, out)
                self.assertFalse(root.exists())

    def test_safe_failure(self):
        private = "nome-privado/segredo-de-teste"
        out = self.folder() / "caso"
        with self.subTest(source="supervisor"):
            with patch.object(shutil, "which", side_effect=PermissionError(13, private, private)):
                self.assertEqual(h.run_case(out), "FALHA")
            result = json.loads((out / "resultado.json").read_text("utf-8"))
            self.assertEqual((result["etapa"], result["ultima_acao"], result["errno"]),
                             ("preparar", "localizar Git", 13))
            self.assertEqual(result["causa"], "acesso negado")
            self.assertTrue(result["perfil_removido"])
            self.assertNotIn(private, str(result))
            journey = h.Journey(Mock(), out / "perfil", "fonte")
            with patch.object(h, "wait_for", side_effect=TimeoutError(private)):
                try:
                    journey.step("plano", "conteúdo privado", "resultado")
                except TimeoutError as error:
                    journey.report("FALHA", error)
            child = json.loads((out / "fonte.json").read_text("utf-8"))
            self.assertEqual((child["etapa"], child["ultima_acao"], child["causa"]),
                             ("plano", "acionar controle", "tempo esgotado"))
            self.assertNotIn(private, str(child))

    def test_reject_git_and_missing_profile(self):
        repo = self.folder()
        (repo / "tools").mkdir()
        with patch.object(h, "REPO", repo), self.assertRaises(RuntimeError):
            h.external(repo / "tools")
        (repo / ".git").mkdir()
        with self.assertRaises(RuntimeError):
            h.external(repo / "tools")
        env = h.environment(h.REPO, Path("system"), Path("git/bin/git.exe"))
        self.assertFalse({"CODEX_HOME", "CLAUDE_CONFIG_DIR", "NVM_HOME", "PYTHONPATH",
                          "HTTP_PROXY", "HTTPS_PROXY"} & env.keys())
        for key in ("HOME", "USERPROFILE", "TEMP", "APPDATA", "LOCALAPPDATA", "LIA_PROJECTS_DIR"):
            self.assertTrue(Path(env[key]).is_relative_to(h.REPO))
        with self.assertRaises(RuntimeError):
            h.check_paths(h.REPO, dict(env, USERPROFILE="outro"))

    def test_timeout_failure_and_orphan_never_pass(self):
        for result, active, error in [(TimeoutError(), 0, TimeoutError), (7, 0, RuntimeError),
                                      (0, 1, RuntimeError), (0, None, RuntimeError)]:
            job = Mock()
            if isinstance(result, Exception):
                job.wait.side_effect = result
            else:
                job.wait.return_value = {"exit_code": result}
            job.resource_usage.return_value = {"job_active_processes": active}
            report = {"processos": {}}
            with self.assertRaises(error):
                h.finish(job, "teste", report, 3)
            job.close.assert_called_once()
            self.assertEqual(report["processos"]["teste"]["job_active_processes"], active)

    def test_confirmation_only_for_source_step_and_own_window(self):
        window = Mock()
        window.native.Handle.ToInt64.return_value = 17
        journey = h.Journey(window, h.REPO, "fonte")
        text = prompts()["aceite"]
        full = text + "\n\nPrévia SHA-256 " + "b" * 64
        deadline = time.monotonic() + 90
        journey.consents.extend(["consultar", "adotar", "mensagem", "autorizar"])
        with self.assertRaises(RuntimeError):
            journey.confirm(17, full, deadline)
        journey.stage = "aceite"
        for handle, message in [(16, full), (17, text), (17, full.replace("Atlas", "Outro")),
                                (17, full.replace("guia.md", "outro.md"))]:
            with self.assertRaises(RuntimeError):
                journey.confirm(handle, message, deadline)
        with self.assertRaises(RuntimeError):
            journey.confirm(17, full, time.monotonic() - 1)
        journey.confirm(17, full, deadline)
        with self.assertRaises(RuntimeError):
            journey.confirm(17, full, deadline)
        for phase in ("reabrir", "pacote"):
            other = h.Journey(window, h.REPO, phase)
            other.consents.extend(journey.consents[:-1])
            other.stage = "aceite"
            with self.assertRaises(RuntimeError):
                other.confirm(17, full, deadline)

    def test_second_instance_then_restart(self):
        jobs = [Mock() for _ in range(3)]
        for job in jobs:
            job.wait.return_value = {"exit_code": 0}
            job.resource_usage.return_value = {"job_active_processes": 0}
        report = {"processos": {}}
        with patch("app.lia.engine_process.start", side_effect=jobs) as start, \
                patch.object(Path, "exists", return_value=True), patch.object(Path, "touch") as touch:
            h.source(h.REPO, {}, report)
        self.assertEqual([call.args[0][-1] for call in start.call_args_list], ["fonte", "segunda", "reabrir"])
        self.assertEqual(list(report["processos"]), ["segunda", "fonte", "reabrir"])
        touch.assert_called_once_with(exist_ok=False)

    def test_package_modes(self):
        for flags in ([], ["--fechar-cedo"]):
            with (patch.object(h, "os", SimpleNamespace(name="nt")),
                  patch.object(h, "external", return_value=h.REPO), patch.object(Path, "mkdir"),
                  patch.object(h, "run_case", side_effect=["OK", "GATE_HUMANO"]) as run,
                  patch.object(h, "save"), patch("builtins.print")):
                self.assertEqual(h.main(["--saida", ".", "--exe", "LiaStudio.exe", *flags]), h.GATE_HUMANO)
                self.assertEqual(len(run.call_args_list[0].args), 1)
                self.assertIs(run.call_args.args[-1], bool(flags))

    def test_package_requires_human_and_never_injects_source(self):
        for case in ("normal", "cedo", "sem_gate", "restou", "aviso", "sem_ausencia", "prematuro",
                     "cancel_falhou", "cancel_precoce", "cedo_demais", "completed"):
            code = 0 if case == "sem_gate" else h.GATE_HUMANO
            early = case in ("cedo", "cancel_precoce", "cedo_demais")
            left = case == "restou"
            job = Mock()
            job.wait.return_value = {"exit_code": code}
            job.resource_usage.return_value = {"job_active_processes": 0}
            old = {(1, 10, 3)}
            sent = 2032 if early or case == "prematuro" else 2200
            if case == "cedo_demais":
                sent = 1900
            cancel = 2032 if case == "cancel_precoce" else 2300
            events = [dict(evento="criado", utc_ms=1828), dict(evento="janela_ausente", utc_ms=1828),
                      dict(evento="janela_visivel", utc_ms=2141), dict(evento="cancel", utc_ms=cancel),
                      dict(evento="cancel_retorno", utc_ms=cancel, hr=int(case == "cancel_falhou")),
                      dict(evento="estado_final", utc_ms=cancel, status=1 if case == "completed" else 2)]
            if case != "sem_ausencia":
                events.append(dict(evento="janela_ausente", utc_ms=2450))
            if case == "aviso":
                events.append(dict(evento="aviso", utc_ms=8032))
            events.sort(key=lambda e: e["utc_ms"])
            trace = dict(eventos=events, wm_close_utc_ms=sent, saida_utc_ms=8400)
            with patch("app.lia.engine_process.start", return_value=job) as start, \
                    patch.object(h.time, "monotonic", side_effect=[0, 3]), \
                    patch.object(h, "consent_trace", return_value=trace), \
                    patch.object(h, "consent_windows", side_effect=[old, {(1, 10, 4)} if left else old]), \
                    patch.object(Path, "is_file", return_value=True):
                args = h.REPO, {"SYSTEMROOT": "system"}, {"processos": {}}, Path("LiaStudio.exe")
                if case in ("normal", "cedo"):
                    h.package(*args, early=early)
                else:
                    with self.assertRaises(RuntimeError, msg=case):
                        h.package(*args, early=early)
                command = start.call_args.args[0]
                consent = args[2]["consentimento"]
                self.assertEqual(consent["modo"], "cedo" if early else "visivel")
                self.assertIs(consent["aviso"], case == "aviso")
                self.assertEqual(consent["criado_ate_wm_close_ms"], sent - 1828)
                if early:
                    self.assertEqual(command.pop(), "-FecharCedo")
                self.assertEqual(command[-1], "LiaStudio.exe")
                self.assertTrue(command[-2].endswith("homologa_pacote.ps1"))
                self.assertNotIn("--filho", command)
                self.assertIs(args[2]["consentimento"]["restou"], left)
                self.assertEqual(args[2]["consentimento"]["eventos"], events)
        script = h.TOOL.with_name("homologa_pacote.ps1").read_text(encoding="utf-8")
        self.assertIn("['LIA_CONSENT_TRACE'] = '1'", script)
        self.assertNotIn("confirm_in_window", script)
        self.assertNotIn("Invoke()", script.split("$card.GetCurrentPattern")[1].split(".Invoke()", 1)[1])
        self.assertIn("exit 3", script)
        gate = script.split("Save-StudioFrame 'pacote-gate.png'", 1)[1]
        self.assertIn("$owner -ne $studio.Id", gate)
        self.assertLess(gate.index("Wait-StudioConsent"), gate.index("PostMessageW($handle, 0x0010"))
        self.assertIn("'janela_visivel' { $visible = $true }", script)
        self.assertIn("elseif ($visible) { return }", script)
        self.assertIn("($created + 200)", script)
        self.assertLess(gate.index("-contains 'aviso'"), gate.index("$studio.Kill()"))
        self.assertEqual(script.count(".Kill()"), 1)
        self.assertLess(gate.index("PostMessageW($handle, 0x0010"), gate.index("$studio.WaitForExit("))
        self.assertLess(gate.index("$studio.WaitForExit("), gate.index("exit 3"))

    def test_consent_trace(self):
        stream = io.StringIO()
        root = h.REPO / "perfil"
        with (patch.object(Path, "cwd", return_value=root),
              patch.object(Path, "is_file", return_value=True),
              patch.object(Path, "open", return_value=stream) as opened,
              patch.object(os, "environ", dict(LIA_CONSENT_TRACE="0", LIA_PROJECTS_DIR=str(root / "store")))):
            consent_monitor.Trace.package().finish()
            opened.assert_not_called()
            os.environ["LIA_CONSENT_TRACE"] = "1"
            trace = consent_monitor.Trace.package()
            trace.log("cancel_retorno", hr=-1)
            trace.log("texto privado")
            trace.log("status", status="texto privado")
            data = stream.getvalue()
            trace.finish()
        self.assertNotIn("privado", data)
        self.assertEqual(json.loads(data)["hr"], 0xffffffff)
        for extra in (dict(texto="privado"), dict(evento="privado"), dict(ms="privado"), dict(hr=True)):
            raw = (data + json.dumps({**json.loads(data), **extra})).encode()
            with (patch.object(Path, "resolve", return_value=root / consent_monitor.TRACE_FILE),
                  patch.object(Path, "stat", return_value=SimpleNamespace(st_nlink=1)),
                  patch.object(Path, "open", return_value=io.BytesIO(raw))):
                self.assertEqual(h.consent_trace(root)["eventos"], [json.loads(data)])
        for end, expected in [(b"1700000000123", 1700000000123), (b"0", None)]:
            with patch.object(h, "diagnostic_bytes", side_effect=[b"", b"1700000000000 " + end]):
                self.assertEqual(h.consent_trace(root), dict(eventos=None, wm_close_utc_ms=1700000000000,
                                                            saida_utc_ms=expected))

    def test_consent_windows(self):
        processes = {
            5: dict(image="credentialuibroker.exe", birth=100, foreign=False),
            7: dict(image="credentialuibroker.exe", birth=105, foreign=True),
            9: dict(image="outro.exe", birth=110, foreign=False),
        }

        def owner(hwnd, output):
            output._obj.value = {1: 5, 2: 5, 3: 7, 4: 9}[hwnd]
            return 1

        def enumerate_windows(callback, _):
            return all(callback(hwnd, 0) for hwnd in range(1, 5))

        api = (lambda f: f, enumerate_windows, lambda h: h != 2, None, None, None, owner)
        with patch("app.lia.coord.windows_processes.Windows") as inventory, \
                patch("app.lia.engine_process._dialog_api", return_value=api):
            inventory.return_value.snapshot.return_value = processes
            self.assertEqual(h.consent_windows(), {(5, 100, 1)})
            self.assertEqual(h.consent_windows(include_hidden=True), {(5, 100, 1), (5, 100, 2)})
            inventory.return_value.snapshot.side_effect = OSError()
            with self.assertRaises(OSError):
                h.consent_windows()

    def test_remaining_consent(self):
        before = {(12, 60, 7), (13, 50, 9)}
        # HWND antigo, outro HWND no mesmo processo e PID reutilizado.
        after = {(12, 60, 7), (12, 60, 8), (13, 101, 9)}
        with patch.object(h, "consent_windows", return_value=after), \
                patch.object(h.time, "monotonic", side_effect=[0, 3]):
            self.assertEqual(h.remaining_consent(before, 100),
                             dict(restou=True, processo_novo=1, processo_anterior=1))
        for snapshots, left in [([after, before], False), ([before, after], True)]:
            with patch.object(h, "consent_windows", side_effect=snapshots), patch.object(h.time, "sleep"), \
                    patch.object(h.time, "monotonic", side_effect=[0, .5, 2]):
                self.assertIs(h.remaining_consent(before, 100)["restou"], left)

    def test_ui_actions_are_scoped_to_dom_and_persistence_is_read_only(self):
        window = Mock()
        window.evaluate_js.return_value = True
        replay = h.Journey(window, h.REPO, "reabrir")
        with patch.object(replay, "record") as record, patch.object(replay, "report"):
            replay.run()
        self.assertEqual(record.call_args.args, ("persistencia",))
        program = "\n".join(c.args[0] for c in window.evaluate_js.call_args_list)
        self.assertIn("has('Concluída')", program)
        self.assertIn("has('Guia criado.')", program)
        for operation in ("fetch(", "/api/", "click(send)", "document.cookie", "localStorage"):
            self.assertNotIn(operation, program)

    def test_source_requires_all_confirmations_and_both_small_window_checks(self):
        window = Mock()
        window.native.Handle.ToInt64.return_value = 17
        messages = prompts()
        for missing in (None, *messages):
            journey = h.Journey(window, h.REPO, "fonte")
            journey.base = "b"*40

            def evaluate(script):
                self.assertNotIn("/api/", script)
                phase = journey.stage
                for step in (("consultar", "adotar") if phase == "adotar" else (phase,)):
                    if step != missing and step in messages and step not in journey.consents:
                        journey.confirm(17, messages[step] + "\n\nPrévia SHA-256 " + "a" * 64, time.monotonic() + 90)
                return True

            window.evaluate_js.side_effect = evaluate
            def refuse(project):
                journey.step("conflito", "click(find('button','Aplicar ao projeto'))", "true")

            with patch.object(journey, "record") as record, patch.object(journey, "report"), patch.object(Path, "touch"), \
                    patch.object(journey, "refuse_conflict", refuse), patch.object(journey, "check_applied") as check, \
                    patch.object(Path, "exists", side_effect=lambda: journey.stage == "abrir"):
                if missing:
                    with self.assertRaises(RuntimeError):
                        journey.run()
                    self.assertNotIn(missing, journey.consents)
                    if missing not in ("aceite", "aplicar"):
                        continue
                else:
                    journey.run()
                    self.assertEqual(journey.consents, list(messages))
                    check.assert_called_once()
                    self.assertEqual(journey.commit, "c"*40)
                    scripts = [c.args[0].split("return !!(")[-1] for c in window.evaluate_js.call_args_list]
                    self.assertTrue(any("Plano do Principal" in s and "decisionVisible()" in s for s in scripts))
                    self.assertTrue(any("Aguardando aceite" in s and "decisionVisible()" in s for s in scripts))
                    self.assertTrue(any("click(" in s and "Cancelar tarefa" in s for s in scripts))
                expected = [
                    "abrir", "segunda-recusada", "contas", "adotar", "nome", "criar", "janela-760",
                    "selecionar", "mensagem", "conversa-760", "tarefa-longa", "cancelar", "plano",
                    "autorizar", "andamento", "diff", "aceite"]
                self.assertEqual([item.args[0] for item in record.call_args_list],
                                 expected if missing == "aceite" else expected + ["conflito", "aplicar"])
                window.resize.assert_any_call(760, 700)


class NativeCLI(WindowFixture):
    """O runner supervisiona o compilador da fixture em TEMP próprio, fora da P05."""

    if os.name == "nt":
        def check_adoption(self, root, env, exe):
            from app.lia import agent_accounts, desktop_session, local_server, windows_consent
            from app.lia.storage import Storage

            window = Mock()
            window.native.Handle.ToInt64.return_value = 17
            journey = h.Journey(window, root, "fonte")
            journey.stage = "adotar"
            store = Storage(root / "store")
            session = desktop_session.DesktopSession(store.projects_dir)
            session.hwnd = 17
            session.credential = object()

            def approve(preview, action):
                self.assertEqual(preview["action"], action)
                ticket = session.request(dict(action=action, subject_digest=preview["subject_digest"]))
                h.wait_for(lambda: session.status(ticket["id"])["state"] != "pending", 5)
                self.assertEqual(session.status(ticket["id"])["state"], "approved")
                return ticket["id"]

            with patch.object(os, "environ", env), patch.object(agent_accounts, "_AUTH", {}), \
                    patch.object(local_server, "owner_credential", return_value=session.credential), \
                    patch.object(windows_consent, "confirm_in_window", journey.confirm), \
                    patch.object(agent_accounts, "probe", wraps=agent_accounts.probe) as probe:
                self.assertEqual(Path.home(), root / "home")
                found, = agent_accounts.discoverable(store, session.ref_key)
                args = (store, dict(ref=found["ref"], name="Conta do Studio"), {"codex": exe}, session)
                check = agent_accounts.adopt(*args, None)
                probe.assert_not_called()
                preview = agent_accounts.adopt(*args, approve(check, "inspect_account"))
                self.assertEqual(probe.call_count, 1)
                self.assertFalse(agent_accounts._load(store)["accounts"])
                account, code = agent_accounts.adopt(*args, approve(preview, "adopt_account"))
                self.assertEqual(probe.call_count, 2)
                self.assertEqual(code, 201)
                self.assertTrue(account["external"] and account["subscription_only"])
                self.assertEqual(journey.consents, ["consultar", "adotar"])
            session.close()

        def test_fake_cli_accepts_only_fixture_commands(self):
            from app.lia import agent_runtime, agent_accounts, engine_process
            from app.lia.env_contract import Profile, env_for

            root = self.folder()
            git = Path(shutil.which("git.exe")).resolve(strict=True)
            env = h.prepare(root, git)
            exe = str(root / "bin/codex.exe")
            profile = root / "local/LiaStudio/AgentProfiles" / ("a" * 24) / ("b" * 32)
            scoped = env_for(Profile.AGENT, env, {"CODEX_HOME": str(profile)})

            def call(argv, cwd, stdin=None):
                return engine_process.run_command(argv, cwd=cwd, env=scoped, timeout=15, input_data=stdin)

            status = [exe, *agent_accounts.codex_config(), "app-server", "--listen", "stdio://"]
            data = b'{"id":1,"method":"account/read"}\n'
            result = call(status, profile, data)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["result"]["account"]["type"], "chatgpt")
            process = engine_process.start(status, profile, scoped, stdin_pipe=True)
            try:
                rpc = agent_accounts._Rpc(process, supervised=True)
                verified = agent_accounts._read_codex_status(rpc)
                self.assertEqual(verified["state"], "connected")
                self.assertEqual(verified["models"][0]["id"], "fixture")
                self.assertEqual(len(verified["limits"]), 2)
                self.assertFalse(verified["extra_credits_reported"])
            finally:
                process.close()
            self.assertEqual(process.resource_usage()["job_active_processes"], 0)
            self.assertNotEqual(call(status, profile, b'{"id":2,"method":"unknown"}\n').returncode, 0)
            self.assertNotEqual(call(status, root, data).returncode, 0)
            self.check_adoption(root, env, exe)
            project = root / "home/Documents/Projetos Lia/Atlas"
            project.mkdir(parents=True)
            task = root / "store/atlas/agent_worktrees" / ("c" * 12)
            task.mkdir(parents=True)

            def script(cwd, prompt, mode):
                return agent_runtime.build_argv("codex", exe, prompt, mode, cwd, budget=0,
                                                effort="", managed=True)

            aid = "d" * 32
            question = "Conversa em modo leitura. Vamos preparar um guia"
            reply = call(script(project, question, "read_only"), project)
            self.assertEqual(reply.returncode, 0)
            self.assertEqual(agent_runtime.final_text("codex", reply.stdout.decode(), ""), "Podemos montar o guia.")
            prompt = 'Como Principal, proponha uma tarefa. "account_id": "' + aid + '" Escreva o guia de teste'
            plan = call(script(project, prompt, "read_only"), project)
            self.assertEqual(plan.returncode, 0)
            answer = json.loads(json.loads(plan.stdout.splitlines()[1])["item"]["text"])
            self.assertEqual(answer["account_id"], aid)
            self.assertEqual(answer["paths"], ["guia.md"])
            long_task = "Como Principal, proponha uma tarefa.\nAguarde o cancelamento de teste"
            waiting = engine_process.start(script(project, long_task, "read_only"), project, scoped)
            try:
                time.sleep(.4)
                self.assertTrue(waiting.cancel())
                self.assertEqual(waiting.wait(5)["exit_code"], engine_process.CANCEL_EXIT_CODE)
            finally:
                waiting.close()
            self.assertEqual(waiting.resource_usage()["job_active_processes"], 0)
            bad = script(project, "Criar guia.md", "edit")
            self.assertNotEqual(call(bad, project).returncode, 0)
            self.assertFalse((project / "guia.md").exists())
            cmd = script(task, "Criar guia.md", "edit")
            self.assertNotEqual(call(cmd + ["outra coisa"], task).returncode, 0)
            self.assertEqual(call(cmd, task).returncode, 0)
            self.assertEqual((task / "guia.md").read_bytes(), b"# Atlas\n")
            self.assertNotEqual(call(cmd, task).returncode, 0)


class Mutants(unittest.TestCase):
    def test_mutations(self):
        self.check_cases([
            ("external", "and ordinary(path)", "", "paths_without_is_junction"),
            ("cleanup", "and ordinary(root)", "", "paths_without_is_junction"),
            ("failure", "causa=causes[kind]", "causa=str(error)", "safe_failure"),
        ])

    def test_consent_mutations(self):
        self.check_cases([
            ("remaining_consent", "consent_windows() - before", "consent_windows()", "remaining_consent"),
            ("remaining_consent", "birth >= started", "True", "remaining_consent"),
            ("remaining_consent", "if time.monotonic() >= until", "if not added or time.monotonic() >= until", "remaining_consent"),
            ("consent_trace", "if not valid_record(row):", "if False:", "consent_trace"),
            ("package", 'require(report["consentimento"]["restou"] is False)', 'pass',
             "package_requires_human_and_never_injects_source"),
            ("package", 'require(consent["visivel_antes_de_fechar"] != early)', 'pass',
             "package_requires_human_and_never_injects_source"),
            ("package", 'not consent["aviso"] and', '', "package_requires_human_and_never_injects_source"),
            ("package", 'and consent["ausente_apos_cancel"]', '', "package_requires_human_and_never_injects_source"),
            ("package", 'require(consent["estado_final"] == 2)', 'pass', "package_requires_human_and_never_injects_source"),
            ("cancellation_evidence", 'before_cancel = visible', 'before_cancel = True',
             "package_requires_human_and_never_injects_source"),
            ("consent_windows", 'row["image"] == "credentialuibroker.exe"', "True", "consent_windows"),
        ])

    def check_cases(self, cases):
        for name, old, new, case in cases:
            with self.subTest(name=name):
                module = consent_monitor if name == "consent_windows" else h
                source = inspect.getsource(getattr(module, name))
                self.assertEqual(source.count(old), 1)
                namespace = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), vars(module), namespace)
                with patch.object(module, name, namespace[name]):
                    result = Supervisor("test_" + case).run()
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(result.failures, "sobreviveu " + old)


if __name__ == "__main__":
    unittest.main()
