"""Homologação local do desktop Windows, fora do pacote e sem contas reais.

python -B tools/homologa_janela.py --saida <pasta externa> [--exe <LiaStudio.exe> [--fechar-cedo]]
Use o Python da shell desktop com pywebview, Git e .NET Framework 4 locais.
Saída 0 para fonte aprovada, 1 para falha, 2 para uso inválido, 3 para gate humano.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
import uuid

TOOL = Path(__file__).resolve()
REPO = TOOL.parents[1]
GATE_HUMANO = 3
CONFIRMATIONS = ("consultar", "adotar", "mensagem", "autorizar", "aceite", "aplicar")


def require(condition):
    if not condition:
        raise RuntimeError("condição da bancada não atendida")


def failure(error):
    """Só vocabulário local e códigos numéricos. Nunca serialize args, stderr ou caminhos."""
    causes = {TimeoutError: "tempo esgotado", PermissionError: "acesso negado",
              FileNotFoundError: "arquivo ou programa ausente", FileExistsError: "destino ocupado",
              AttributeError: "atributo indisponível", ImportError: "dependência indisponível",
              ValueError: "valor inválido", OSError: "falha do sistema",
              RuntimeError: "condição da bancada não atendida", Exception: "falha inesperada"}
    cause = error.__cause__ or error
    kind = next(cls for cls in causes if isinstance(cause, cls))
    data = dict(erro=kind.__name__, causa=causes[kind])
    for field in ("errno", "winerror"):
        value = getattr(cause, field, None)
        if type(value) is int:
            data[field] = value
    trace = error.__traceback__
    checks = {"external": "a pasta de evidências deve ser local, sem redirecionamento e fora de Git",
              "cleanup": "o perfil descartável não corresponde à pasta esperada",
              "check_paths": "o ambiente não está isolado no perfil descartável",
              "validate_consent": "a confirmação não corresponde à operação esperada",
              "confirm": "a confirmação não pertence à janela ou à etapa esperada",
              "prepare": "compilador ou CLI de teste indisponível",
              "photo": "o Windows não confirmou a captura da janela",
              "finish": "código de saída inesperado ou descendente ativo",
              "refuse_conflict": "a recusa não preservou a base de teste",
              "check_applied": "o HEAD ou o arquivo diverge da entrega confirmada"}
    while trace:
        code = trace.tb_frame.f_code
        if code.co_filename == __file__ and code.co_name != "require":
            data["linha"] = trace.tb_lineno
            if kind is RuntimeError:
                data["causa"] = checks.get(code.co_name, data["causa"])
        trace = trace.tb_next
    return data


def ordinary(path):
    from app.lia import project_folders

    try:
        return project_folders.directory(path) is not None
    except ValueError:
        return False


def external(path):
    path = path.absolute()
    require(not str(path).startswith(("\\\\", "//")) and ordinary(path))
    for ancestor in (path, *path.parents):
        require(ancestor != REPO and not os.path.lexists(ancestor / ".git"))
    require(path.resolve(strict=True) == path)
    return path


def environment(root, system, git):
    """Lista fechada. Não herdar o ambiente do operador ou o PATH da máquina."""
    return {
        **{key: os.environ[key] for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
            "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS") if key in os.environ},
        "SYSTEMROOT": str(system), "WINDIR": str(system), "SYSTEMDRIVE": system.drive,
        "COMSPEC": str(system / "System32" / "cmd.exe"), "PATHEXT": ".EXE;.COM",
        "USERPROFILE": str(root / "home"), "HOME": str(root / "home"),
        "HOMEDRIVE": root.drive, "HOMEPATH": str(root / "home")[len(root.drive):],
        "APPDATA": str(root / "roaming"), "LOCALAPPDATA": str(root / "local"),
        "TMP": str(root / "temp"), "TEMP": str(root / "temp"),
        "LIA_PROJECTS_DIR": str(root / "store"), "LIA_RESOURCE_CATALOG_DB": str(root / "catalog.db"),
        "PATH": os.pathsep.join(map(str, (root / "bin", git.parent, system / "System32"))),
    }


def check_paths(root, env):
    require(Path(env["USERPROFILE"]) == root / "home" and
            Path(env["LIA_PROJECTS_DIR"]) == root / "store" and
            Path(env["LOCALAPPDATA"]) == root / "local" and
            Path(env["APPDATA"]) == root / "roaming" and
            Path(env["TEMP"]) == root / "temp")
    bins = [Path(name) for name in env["PATH"].split(os.pathsep)]
    require(bins[0] == root / "bin" and (bins[0] / "codex.exe").is_file())
    for directory in [root, *bins]:
        require(directory.is_absolute() and not (directory / "claude.exe").exists())
        for agent in ("codex", "claude"):
            require(not (directory / (agent + ".cmd")).exists())
        if directory != bins[0]:
            require(not (directory / "codex.exe").exists())


def save(path, data):
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    draft.replace(path)


def wait_for(test, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(.12)
    raise TimeoutError("etapa não observada na janela")


def validate_consent(stage, description):
    # Só a sequência da fixture, sem gravar a prévia, o digest ou dados da sessão.
    require(re.search(r"\n\nPrévia SHA-256 [a-f0-9]{64}\Z", description))
    lines = description.splitlines()
    if stage in ("consultar", "adotar"):
        require("Agente  «Codex»" in lines and "Conta  «Conta do Studio»" in lines
                and re.search(r"^Perfil  «Perfil do Studio [a-f0-9]{6}»$", description, re.M))
        if stage == "consultar":
            require(lines[0] == "Consultar a identidade e a assinatura no cliente oficial?")
        else:
            require(lines[0] == "Vincular a conta com uso exclusivo da assinatura?"
                    and "Identidade  «te…@example.invalid»" in lines and "Plano  «plus»" in lines)
        return
    require("Projeto  «Atlas»" in lines)
    if stage in ("mensagem", "autorizar"):
        require(lines[0] == "Autorizar a política de desenvolvimento?"
                and "Conta (codex)  «Conta do Studio»" in lines
                and "Operações de engine  «nenhuma»" in lines and "Cobrança  «subscription»" in lines)
        writing = stage == "autorizar"
        require(("Acesso de leitura e escrita." if writing else "Acesso somente para leitura.") in lines)
        require([line for line in lines if line.startswith("Escrita permitida  ")] ==
                ["Escrita permitida  «guia.md»" if writing else "Escrita permitida  — nenhuma"])
        return
    require("Quantidade de arquivos  «1»" in lines
            and [line for line in lines if line.startswith("Arquivo  ")] == ["Arquivo  «guia.md»"]
            and re.search(r"^Diff SHA-256  «[a-f0-9]{64}»$", description, re.M))
    if stage == "aplicar":
        require(lines[0] == "Aplicar ao projeto por avanço local da branch?"
                and "Branch de destino  «main»" in lines and "Resumo Git  «Linhas +1 / -0 · Binários 0»" in lines
                and re.search(r"^Base  «[a-f0-9]{40}»$", description, re.M)
                and re.search(r"^Commit  «[a-f0-9]{40}»$", description, re.M))
        return
    require(stage == "aceite" and lines[0] == "Aceitar a entrega na branch da tarefa? A branch do projeto ficará intacta.")


def photo(window, target):
    from System.Drawing import Bitmap, Graphics
    from System.Drawing.Imaging import ImageFormat
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32")
    hwnd = window.native.Handle.ToInt64()
    rect = w.RECT()
    user.GetWindowRect.argtypes = (w.HWND, ctypes.POINTER(w.RECT))
    user.PrintWindow.argtypes = (w.HWND, w.HDC, w.UINT)
    require(user.GetWindowRect(hwnd, ctypes.byref(rect)))
    bitmap = Bitmap(rect.right - rect.left, rect.bottom - rect.top)
    try:
        graphics = Graphics.FromImage(bitmap)
        try:
            dc = graphics.GetHdc()
            try:
                require(user.PrintWindow(hwnd, dc.ToInt64(), 2))
            finally:
                graphics.ReleaseHdc(dc)
        finally:
            graphics.Dispose()
        bitmap.Save(str(target), ImageFormat.Png)
    finally:
        bitmap.Dispose()


# Cada ação procura controles visíveis da tela. Nunca consulta a API ou o estado
# privado da aplicação. Só booleanos atravessam evaluate_js.
DOM = """
const q = s => document.querySelector(s);
const visible = e => e && e.getClientRects().length && !e.disabled;
const find = (s, text) => [...document.querySelectorAll(s)]
    .find(e => visible(e) && e.textContent.includes(text));
const click = e => { if (!visible(e)) return false;
    e.scrollIntoView({block:'center'}); e.focus(); e.click(); return true; };
const fill = (el, text, type='input') => { if (!visible(el)) return false;
    el.focus(); el.value = text; el.dispatchEvent(new Event(type, {bubbles:true})); return el.value === text; };
const send = q('#lia-chat-send'), input = q('#lia-chat-prompt'), mode = q('.v2-composer select');
const last = q('.chat-turn:last-child');
const has = text => last?.innerText.includes(text);
const inChat = e => {
    if (!visible(e)) return false;
    const r=e.getBoundingClientRect(), s=q('#lia-chat-scroll').getBoundingClientRect();
    return r.top>=s.top && r.bottom<=Math.min(s.bottom, innerHeight) && r.left>=s.left && r.right<=s.right;
};
const decisionVisible = () => inChat(last.querySelector('h3')) &&
    last.querySelectorAll('button').length>0 && [...last.querySelectorAll('button')].every(inChat);
"""


class Journey:
    def __init__(self, window, root, phase):
        self.window, self.root, self.phase = window, root, phase
        self.out = root.parent
        self.stage = "iniciar"
        self.last = "abrir janela"
        self.consents = []
        self.steps = []
        self.commit = None

    def confirm(self, hwnd, text, deadline, cancel=None):
        require(cancel is None or not cancel.is_set())
        require(self.phase == "fonte" and hwnd == self.window.native.Handle.ToInt64()
                and time.monotonic() < deadline and len(self.consents) < len(CONFIRMATIONS))
        # Um clique em Vincular abre duas confirmações nativas, nesta ordem.
        expected = CONFIRMATIONS[len(self.consents)]
        require(self.stage == ("adotar" if expected == "consultar" else expected))
        validate_consent(expected, text)
        if expected == "aplicar":
            require("Base  «" + self.base + "»" in text.splitlines())
            self.commit = re.search(r"^Commit  «([a-f0-9]{40})»$", text, re.M)[1]
            require(self.commit != self.base)
        self.consents.append(expected)

    def js(self, expression):
        return self.window.evaluate_js("(() => {" + DOM + "\nreturn !!(" + expression + ");})()") is True

    def record(self, name):
        if name != "falha":
            self.last = "capturar janela"
        time.sleep(.25)
        target = self.out / (self.phase + "-" + name + ".png")
        photo(self.window, target)
        self.steps.append({"etapa": name, "captura": target.name})
        self.report("EM_ANDAMENTO")

    def report(self, status, error=None):
        save(self.out / (self.phase + ".json"), dict(estado=status, etapa=self.stage,
             ultima_acao=self.last, passos=self.steps, confirmacoes_simuladas=self.consents,
             **(failure(error) if error else {})))

    def step(self, name, action, expected):
        self.stage = name
        if action:
            self.last = "acionar controle"
            self.report("EM_ANDAMENTO")
            wait_for(lambda: self.js(action))
        self.last = "aguardar resultado na tela"
        self.report("EM_ANDAMENTO")
        wait_for(lambda: self.js(expected))
        self.record(name)

    def message(self, mode, message):
        self.last = "selecionar modo e enviar"
        self.report("EM_ANDAMENTO")
        wait_for(lambda: self.js("visible(mode) && [...mode.options].some(o=>o.value==='" + mode + "')"))
        require(self.js("fill(mode,'" + mode + "','change') && fill(input,'" + message + "') && click(send)"))

    def refuse_conflict(self, project):
        from app.lia.snapshot_git import output as git

        self.stage, self.last = "conflito", "preparar base divergente da fixture"
        require(self.phase == "fonte" and project == self.root / "home/Documents/Projetos Lia/Atlas"
                and external(self.root) == self.root)
        require(ordinary(project) and ordinary(project / ".git") and (self.root / "bancada").is_file())
        require(Path(git(project, "rev-parse", "--show-toplevel")) == project
                and git(project, "symbolic-ref", "HEAD") == "refs/heads/main"
                and not git(project, "status", "--porcelain"))
        self.base = git(project, "rev-parse", "HEAD")
        # Apenas o histórico descartável muda. A árvore de arquivos é a mesma.
        other = git(project, "-c", "commit.gpgSign=false", "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid", "commit-tree", git(project, "write-tree"),
                    "-p", self.base, "-m", "Base concorrente")
        git(project, "update-ref", "refs/heads/main", other, self.base)
        self.step("conflito", "click(find('button','Aplicar ao projeto'))",
                  "q('#lia-chat-status').innerText.includes('Conflito com a base')")
        self.last = "conferir recusa sem alterações"
        require(git(project, "rev-parse", "HEAD") == other and not git(project, "status", "--porcelain")
                and not (project / "guia.md").exists() and tuple(self.consents) == CONFIRMATIONS[:-1])
        git(project, "update-ref", "refs/heads/main", self.base, other)

    def check_applied(self, project):
        from app.lia.snapshot_git import output as git

        self.last = "conferir HEAD e arquivo aplicados"
        require(git(project, "rev-parse", "HEAD") == self.commit and not git(project, "status", "--porcelain")
                and (project / "guia.md").read_text(encoding="ascii") == "# Atlas\n")

    def run(self):
        self.stage = "abrir"

        def ready():
            try:
                return self.js("visible(q('#v2-app')) && visible(q('.home-accounts summary'))")
            except Exception:  # Primeiro documento inerte enquanto a shell prepara a sessão.
                return False

        wait_for(ready)
        self.record("abrir")
        if self.phase == "reabrir":
            self.step("persistencia", "click(find('.v2-project-tile a','Atlas'))",
                      "document.querySelectorAll('.chat-turn').length===3 && "
                      "q('.chat-turns').innerText.includes('Cancelada') && "
                      "q('.chat-turns').innerText.includes('Podemos montar o guia.') && "
                      "has('Escreva o guia de teste') && has('Criar guia.md') && has('Guia criado.') && "
                      "has('Concluída') && !find('button','Aceitar entrega') && "
                      "has('Aplicada ao projeto') && !find('button','Aplicar ao projeto') && "
                      "mode?.querySelector('option[value=task]')")
            return
        (self.root / "aberta").touch(exist_ok=False)
        self.last = "aguardar recusa da segunda instância"
        wait_for((self.root / "recusada").exists, 60)
        self.record("segunda-recusada")
        self.step("contas", "click(q('.home-accounts summary'))",
                  "find('.home-accounts button','Codex · Conta do Studio')")
        self.step("adotar", "click(find('.home-accounts button','Codex · Conta do Studio'))",
                  "q('.home-accounts [role=status]')?.textContent.includes('Conta vinculada')")
        self.step("nome", "click(q('#v2-app'))",
                  "visible(q('#np-submit')) && !q('#np-options').open && "
                  "q('#np-parent').textContent.includes('Projetos Lia') && fill(q('#np-name'),'Atlas')")
        self.step("criar", "click(q('#np-submit'))",
                  "visible(input) && mode.hidden && !mode.getClientRects().length && "
                  "find('.chat-account-choice','Conversar, planejar e executar tarefas')")
        self.window.resize(760, 700)
        self.step("janela-760", None,
                  "innerWidth<=760 && innerHeight<=700 && (()=>{"
                  "const r=q('.chat-account-choice').getBoundingClientRect(), "
                  "s=q('#lia-chat-scroll').getBoundingClientRect();"
                  "return r.top>=s.top && r.bottom<=s.bottom && s.bottom<=input.getBoundingClientRect().top "
                  "&& s.height>=innerHeight*.42 && input.getBoundingClientRect().bottom<=innerHeight;})()")
        self.step("selecionar", "click(find('.chat-account-choice','Conversar, planejar e executar tarefas'))",
                  "visible(mode) && mode.querySelector('option[value=chat]') && mode.querySelector('option[value=task]')")
        self.stage = "mensagem"
        self.message("chat", "Vamos preparar um guia")
        self.step("mensagem", None, "has('Podemos montar o guia.') && has('Concluída')")
        self.step("conversa-760", None,
                  "innerWidth<=760 && innerHeight<=700 && (()=>{"
                  "const r=last.querySelector('.chat-copy').getBoundingClientRect(), "
                  "s=q('#lia-chat-scroll').getBoundingClientRect();"
                  "return r.top>=s.top && r.bottom<=s.bottom && s.height>=innerHeight*.42 && "
                  "s.bottom<=input.getBoundingClientRect().top && send.getBoundingClientRect().bottom<=innerHeight;})()")
        self.window.resize(1280, 850)
        self.stage = "tarefa-longa"
        self.message("task", "Aguarde o cancelamento de teste")
        self.step("tarefa-longa", None, "has('Trabalhando') && find('button','Cancelar tarefa')")
        self.step("cancelar", "click(find('button','Cancelar tarefa'))", "has('Cancelada') && !find('button','Cancelar tarefa')")
        self.stage = "pedido"
        self.message("task", "Escreva o guia de teste")
        self.step("plano", None, "has('Criar guia.md') && has('Plano do Principal') && "
                  "find('button','Autorizar e iniciar') && decisionVisible()")
        self.step("autorizar", "click(find('button','Autorizar e iniciar'))",
                  "has('Trabalhando') || has('Na fila') || has('Verificando alterações')")
        self.step("andamento", None, "has('Aguardando aceite') && has('guia.md') && decisionVisible()")
        self.step("diff", "click(find('.chat-result summary','Ver alterações'))",
                  "find('.chat-result details[open] pre','+# Atlas')")
        self.step("aceite", "click(find('button','Aceitar entrega'))", "has('Concluída') && has('Guia criado.')")
        project = self.root / "home/Documents/Projetos Lia/Atlas"
        require(tuple(self.consents) == CONFIRMATIONS[:-1] and not (project / "guia.md").exists())
        self.refuse_conflict(project)
        self.step("aplicar", "click(find('button','Aplicar ao projeto'))",
                  "has('Aplicada ao projeto') && has('main') && !find('button','Aplicar ao projeto')")
        require(tuple(self.consents) == CONFIRMATIONS)
        self.check_applied(project)


def source_window(phase):
    # Processo separado, já dentro do Job e com o ambiente feito pela bancada.
    root = external(Path.cwd())
    require(root.name == "perfil" and (root / "bancada").is_file() and Path.home() == root / "home")
    check_paths(root, os.environ)
    require(Path(shutil.which("codex.exe") or "") == root / "bin/codex.exe" and not shutil.which("claude.exe"))
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(root / "webview")
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--disable-background-networking --disable-component-update"
    import desktop
    import webview
    from app.lia import windows_consent

    errors = []
    desktop._show_error = lambda text: errors.append(text.startswith("Já existe um Lia Studio aberto"))
    original = webview.start
    completed = threading.Event()

    def drive(journey):
        try:
            journey.run()
            journey.stage = "fechar"
            journey.record("fechar")
            journey.report("OK")
            completed.set()
        except Exception as error:
            try:
                journey.record("falha")
            except Exception:
                pass  # A captura pode ser a operação que falhou. Preserve a primeira causa.
            finally:
                journey.report("FALHA", error)
        finally:
            journey.window.destroy()

    def start(*args, **kwargs):
        require(phase != "segunda" and len(webview.windows) == 1)
        journey = Journey(webview.windows[0], root, phase)
        windows_consent.confirm_in_window = journey.confirm
        threading.Thread(target=drive, args=(journey,), daemon=True).start()
        return original(*args, **kwargs)

    webview.start = start
    result = desktop.main()
    ok = (result == 1 and errors == [True] if phase == "segunda"
          else result == 0 and not errors and completed.is_set())
    if not ok:
        save(root.parent / (phase + "-erro.json"), dict(
            estado="FALHA", etapa=phase, ultima_acao="validar encerramento do desktop",
            causa="segunda instância aceita ou recusa inesperada" if phase == "segunda"
            else "falha de inicialização ou jornada incompleta", codigo_saida=result))
    return 0 if ok else 1


def prepare(root, git):
    from app.lia import engine_process
    from app.lia.env_contract import Profile, env_for, owner_guard

    system = Path(os.environ["SYSTEMROOT"])
    for name in ("home", "local", "roaming", "temp", "store", "bin"):
        (root / name).mkdir()
    (root / "bancada").touch(exist_ok=False)
    profile = root / "local/LiaStudio/AgentProfiles" / ("a" * 24) / ("b" * 32)
    profile.mkdir(parents=True)
    (profile / "version.json").write_text("{}", encoding="ascii")
    # O controlador não é uma instância do Studio e não carrega armazenamento.
    if owner_guard.root is None:
        owner_guard.arm(root, [], {}, str(root))
    env = env_for(Profile.COORDINATOR, environment(root, system, git))
    compiler = next((path for framework in ("Framework64", "Framework")
                     if (path := system / "Microsoft.NET" / framework / "v4.0.30319/csc.exe").is_file()), None)
    require(compiler)
    result = engine_process.run_command(
        [str(compiler), "/nologo", "/target:exe", "/r:System.Web.Extensions.dll",
         "/out:" + str(root / "bin/codex.exe"), str(TOOL.with_name("homologa_codex.cs"))],
        cwd=root, env=env, timeout=30)
    require(result.returncode == 0)
    check_paths(root, env)
    for arg, code in (("--version", 0), ("login", 2)):
        result = engine_process.run_command([str(root / "bin/codex.exe"), arg], cwd=root, env=env, timeout=5)
        require(result.returncode == code)
    return env


def finish(process, phase, report, timeout, expected=0):
    # O Job controla toda a árvore, inclusive WebView2 e filhos que sobrevivam
    # ao retorno do launcher. Falha ou timeout também exigem contabilidade final.
    try:
        report.update(etapa=phase, ultima_acao="aguardar encerramento do processo")
        result = process.wait(timeout)
        if result["exit_code"] != expected:
            report["codigo_saida"] = result["exit_code"]
        require(result["exit_code"] == expected)
    finally:
        process.close()
        usage = process.resource_usage() or {}
        report["processos"][phase] = usage
        if usage.get("job_active_processes") != 0:
            report["ultima_acao"] = "conferir encerramento dos descendentes"
        require(usage.get("job_active_processes") == 0)


def source(root, env, report):
    from app.lia import engine_process

    def start(phase):
        report.update(etapa=phase, ultima_acao="iniciar processo da janela")
        return engine_process.start([sys.executable, "-I", "-B", str(TOOL), "--filho", phase],
                                    root, env, unattended=False)

    process = start("fonte")
    try:
        report["ultima_acao"] = "aguardar abertura da janela"
        wait_for(lambda: (root / "aberta").exists() or not process.is_running(), 60)
        require(process.is_running() and (root / "aberta").exists())
        finish(start("segunda"), "segunda", report, 40)
        require(process.is_running())
        (root / "recusada").touch(exist_ok=False)
        finish(process, "fonte", report, 300)
    finally:
        if "fonte" not in report["processos"]:
            process.close()
            report["processos"]["fonte"] = process.resource_usage()
    finish(start("reabrir"), "reabrir", report, 90)


def consent_windows(*, include_hidden=False):
    from app.lia import consent_monitor

    return consent_monitor.consent_windows(include_hidden=include_hidden)


def diagnostic_bytes(path, limit):
    try:
        if path.resolve(strict=True) != path or path.stat().st_nlink != 1:
            return b""
        with path.open("rb") as stream:
            return stream.read(limit)
    except (OSError, RuntimeError):
        return b""


def consent_trace(root):
    """Recupere também o prefixo válido se o Job terminou durante uma escrita."""
    from app.lia.consent_monitor import TRACE_FILE, valid_record

    events = []
    try:
        for line in diagnostic_bytes(root / TRACE_FILE, 65536).splitlines():
            row = json.loads(line)
            if not valid_record(row):
                break
            events.append(row)
    except (ValueError, RecursionError):
        pass
    times = re.fullmatch(rb"([0-9]{13}) ([0-9]{13}|0)", diagnostic_bytes(root / "tempos-studio", 32))
    return dict(eventos=events or None, wm_close_utc_ms=int(times[1]) if times else None,
                saida_utc_ms=(int(times[2]) or None) if times else None)


def remaining_consent(before, started):
    # FILETIME em intervalos de 100 ns desde 1601. O Windows pode reutilizar
    # um broker anterior. Separe janelas novas desse processo das preexistentes.
    until = time.monotonic() + 2
    while True:
        added = consent_windows() - before
        if time.monotonic() >= until:
            break
        time.sleep(.1)
    recent = sum(birth >= started for _, birth, _ in added)
    return dict(restou=bool(added), processo_novo=recent, processo_anterior=len(added) - recent)


def cancellation_evidence(trace):
    """Separe a ordem observada do sucesso informado pelo WinRT."""
    sent = trace["wm_close_utc_ms"]
    created = None
    visible = before_close = before_cancel = False
    warning = cancelled = success = absent = False
    final_status = None
    for row in trace["eventos"] or ():
        event = row["evento"]
        if event == "criado":
            created = row["utc_ms"]
        elif event == "aviso":
            warning = True
        elif event in ("janela_visivel", "janela_ausente", "inventario_indisponivel"):
            visible = event == "janela_visivel"
            if sent is not None and row["utc_ms"] <= sent and not cancelled:
                before_close = visible
            absent = cancelled and event == "janela_ausente"
        elif event == "cancel":
            if not cancelled:
                before_cancel = visible and sent is not None and row["utc_ms"] >= sent
            cancelled = True
        elif event == "cancel_retorno" and cancelled:
            success = row.get("hr") == 0
        elif event == "estado_final" and cancelled:
            final_status = row.get("status")
    delay = sent - created if sent is not None and created is not None else None
    return dict(aviso=warning, criado_ate_wm_close_ms=delay, visivel_antes_de_fechar=before_close,
                visivel_antes_de_cancel=before_cancel, cancel_ok=success, estado_final=final_status,
                ausente_apos_cancel=absent)


def package(root, env, report, exe, early=False):
    from app.lia import engine_process

    require(exe.name.lower() == "liastudio.exe" and exe.is_file())
    shell = Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    args = [str(shell), "-NoProfile", "-NonInteractive", "-File", str(TOOL.with_name("homologa_pacote.ps1")), str(exe)]
    if early:
        args.append("-FecharCedo")
    consent = report["consentimento"] = dict(modo="cedo" if early else "visivel", restou=None)
    before = consent_windows(include_hidden=True)
    started = time.time_ns() // 100 + 116444736000000000
    try:
        process = engine_process.start(args, root, env, unattended=False)
        finish(process, "pacote", report, 145, GATE_HUMANO)
    finally:
        consent.update(consent_trace(root))
        consent.update(cancellation_evidence(consent))
        if consent["aviso"]:
            report["ultima_acao"] = "Studio avisou para concluir ou cancelar o pedido do Windows"
        consent.update(remaining_consent(before, started))
    require(report["consentimento"]["restou"] is False)
    report["ultima_acao"] = "conferir a ordem do fechamento e a ausência após Cancel"
    require(not consent["aviso"] and consent["saida_utc_ms"] and consent["criado_ate_wm_close_ms"] is not None)
    require(consent["criado_ate_wm_close_ms"] >= (200 if early else 0))
    require(consent["visivel_antes_de_fechar"] != early)
    require(consent["estado_final"] == 2)
    require(consent["visivel_antes_de_cancel"] and consent["cancel_ok"] and consent["ausente_apos_cancel"])
    require((root.parent / "pacote-abrir.png").is_file() and (root.parent / "pacote-gate.png").is_file())


def cleanup(root, out):
    require(root == out / "perfil" and ordinary(root) and root.resolve(strict=True) == root)

    def retry(function, path, error):
        item = Path(path)
        if not item.resolve().is_relative_to(root) or not item.is_file():
            raise error[1]
        item.chmod(0o600)  # objetos Git somente leitura da própria fixture
        function(path)

    shutil.rmtree(root, onerror=retry)


def run_case(out, exe=None, early=False):
    label = "pacote" if exe else "fonte"
    out.mkdir()
    root = out / "perfil"
    report = {"estado": "FALHA", "processos": {}, "perfil_removido": False, "etapa": "preparar",
              "ultima_acao": "criar perfil descartável"}
    try:
        root.mkdir()
        report["ultima_acao"] = "localizar Git"
        git = shutil.which("git.exe")
        require(git)
        report["ultima_acao"] = "preparar perfil e validar CLI de teste"
        env = prepare(root, Path(git).resolve(strict=True))
        report["etapa"] = label
        report["ultima_acao"] = "iniciar homologação"
        if exe:
            package(root, env, report, exe, early)
            report["estado"] = "GATE_HUMANO"
            report["passos"] = ["pacote-abrir.png", "pacote-gate.png"]
        else:
            source(root, env, report)
            report["estado"] = "OK"
    except Exception as error:
        report.update(failure(error))
    finally:
        if root.exists():
            try:
                cleanup(root, out)
                report["perfil_removido"] = True
            except (OSError, RuntimeError) as error:
                report["estado"] = "FALHA"
                report["erro_limpeza"] = True
                report["limpeza"] = dict(etapa="limpeza", ultima_acao="remover perfil", **failure(error))
        save(out / "resultado.json", report)
    return report["estado"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saida", type=Path, help="pasta exclusiva já existente, fora de Git")
    parser.add_argument("--exe", type=Path, help="executável candidato a testar além do código-fonte")
    parser.add_argument("--fechar-cedo", action="store_true",
                        help="com --exe, enviar WM_CLOSE 200 ms após a criação do pedido")
    parser.add_argument("--filho", choices=("fonte", "segunda", "reabrir"), help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.fechar_cedo and (not options.exe or options.filho):
        parser.error("--fechar-cedo exige --exe")
    if os.name != "nt":
        parser.error("é necessário o Windows com WebView2")
    if options.filho:
        try:
            return source_window(options.filho)
        except Exception as error:
            root = external(Path.cwd())
            require(root.name == "perfil" and (root / "bancada").is_file())
            save(root.parent / (options.filho + "-erro.json"),
                 dict(estado="FALHA", etapa=options.filho, ultima_acao="executar janela", **failure(error)))
            return 1
    if not options.saida:
        parser.error("informe --saida fora da árvore Git")
    out = external(options.saida) / ("janela-" + uuid.uuid4().hex[:12])
    out.mkdir()
    status = {"fonte": run_case(out / "fonte")}
    if options.exe:
        status["pacote"] = run_case(out / "pacote", options.exe.absolute(), options.fechar_cedo)
    save(out / "resultado.json", status)
    print(out.name, json.dumps(status))
    if "FALHA" in status.values():
        return 1
    return GATE_HUMANO if "GATE_HUMANO" in status.values() else 0


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps(dict(etapa="iniciar", ultima_acao="validar bancada", **failure(error))), file=sys.stderr)
        raise SystemExit(1)
