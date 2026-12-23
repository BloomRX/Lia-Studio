"""Construção e validação da raiz descartável. Não importa a aplicação."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[2]
TESTS = REPO / "tests"
BOOT = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(TESTS / "p05/bootstrap.py")]
DIRECTORIES = {
    "LIA_PROJECTS_DIR": "projects", "HOME": "profile", "USERPROFILE": "profile",
    "APPDATA": "roaming", "LOCALAPPDATA": "local", "TEMP": "tmp", "TMP": "tmp",
    "LIA_AGENTHUB_ROOT": "hub",
}
FAKES = ("lia-agenthub", "claude", "codex", "godot", "godot4", "unity", "UnrealEditor")
SUFFIX = ".exe" if os.name == "nt" else ""
HISTORY = {"80e9b54": "80e9b540d0798a99b64dedd5815335ce1fa543b2",
           "bef100b": "bef100b569c893732cb8cb9d9ea4982a4de46d9b"}
_owned = {}


class Violation(RuntimeError):
    pass


def utf8_output():
    # run_check and the bootstrap supervisor can be called without main().
    # A pipe on Windows can have a different codec in each of these processes.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def check_workspace_acl(folder):
    """Test effective rights on a disposable directory without changing its ACL."""
    if os.name != "nt":
        return
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    opened = kernel.CreateFileW
    opened.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    opened.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    kernel.CloseHandle.restype = w.BOOL
    for access, right, operation in ((0x80000, "WRITE_OWNER", "/setintegritylevel"),
                                     (0x40000, "WRITE_DAC", "/grant")):
        handle = opened(str(folder), access, 7, None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            error = c.get_last_error()
            reason = "acesso negado" if error == 5 else "direito não confirmado"
            raise Violation(f"TEMP do AppContainer: {reason} (Win32 {error}) para {right}, "
                            f"necessário a icacls {operation} antes de iniciar o worker Unreal. "
                            "Use o gate_runner com TEMP curto e exclusivo que herde controle total.")
        kernel.CloseHandle(handle)


def inside(path, root):
    # Recusar primeiro por nome. Nunca resolver, testar existência ou abrir
    # uma raiz externa recebida via ambiente.
    path = Path(os.path.abspath(path))
    return path.is_relative_to(root) and path.resolve().is_relative_to(root)


def _lock(stream):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _identity(root, nonce):
    return hashlib.sha256(os.fsencode(root) + b"\0" + nonce.encode("ascii")).hexdigest()


@contextmanager
def _lease(root):
    # Só o executor cria o diretório e mantém o byte zero travado. Uma
    # cópia do ambiente e do marcador não sobrevive ao fim da checagem.
    nonce = secrets.token_hex(24)
    ticket = nonce + "." + _identity(root, nonce)
    with (root / ".p05").open("x+b", buffering=0) as stream:
        stream.write(b"\0" + ticket.encode("ascii"))
        stream.seek(0)
        _lock(stream)
        _owned[root] = stream
        try:
            yield ticket
        finally:
            del _owned[root]


def _live(root, ticket):
    nonce, _, signature = ticket.partition(".")
    if (len(nonce) != 48 or not nonce.isascii() or signature != _identity(root, nonce)):
        return False
    try:
        marker = root / ".p05"
        if root.resolve(strict=True) != root or marker.is_symlink() or not marker.is_file():
            return False
        with marker.open("rb", buffering=0) as stream:
            stream.seek(1)
            if stream.read(128) != ticket.encode("ascii"):
                return False
            if root in _owned:
                return os.path.samestat(os.fstat(stream.fileno()), os.fstat(_owned[root].fileno()))
            stream.seek(0)
            try:
                _lock(stream)
            except OSError as exc:
                return exc.errno in (errno.EACCES, errno.EAGAIN)
    except OSError:
        pass
    return False


def validate(env):
    if env.get("LIA_TEST_SANDBOX") != "1":
        raise Violation("LIA_TEST_SANDBOX ausente")
    root = Path(env.get("LIA_TEST_ROOT", ""))
    if (not root.is_absolute() or not root.name.startswith(".p5-")
            or root.is_relative_to(REPO) or ".." in root.parts):
        raise Violation("raiz temporária inválida")
    if not Path(env.get("TEMP", "")).is_relative_to(root):
        raise Violation("diretório inválido em TEMP")
    if not _live(root, env.get("LIA_TEST_LEASE", "")):
        raise Violation("raiz sem executor ativo")
    for name in DIRECTORIES:
        value = Path(env.get(name, ""))
        if (not value.is_absolute() or value == root or not inside(value, root)
                or not value.is_dir()):
            raise Violation("diretório inválido em " + name)
    return root


def _temp_parent():
    # Em Windows a árvore do checkout pode conceder só Modify, sem WRITE_OWNER.
    # Não usar o fallback de tempfile para o cwd nem mudar as ACLs do host.
    if "p05.sandbox" in sys.modules:
        validate(os.environ)
        return Path(os.environ["TEMP"])
    location = os.environ.get("TEMP") if os.name == "nt" else tempfile.gettempdir()
    if not location or not Path(location).is_absolute():
        raise Violation("temporário do sistema indisponível")
    parent = Path(location).resolve(strict=True)
    if parent.is_relative_to(REPO):
        raise Violation("temporário do sistema dentro do checkout")
    return parent


def reject_installed_hub(root):
    # Também na entrada do verificador, antes que -I -S oculte site-packages.
    spec = find_spec("lia_agenthub")
    if spec is not None:
        locations = list(spec.submodule_search_locations or ())
        if spec.origin:
            locations.append(spec.origin)
        if not locations or any(not inside(path, root) for path in locations):
            raise Violation("Hub instalado fora da bancada")
    # Verificar o PATH original antes de antepor o binário falso. Em
    # checagens aninhadas só o marcador do executor pai é legítimo.
    sandbox = sys.modules.get("p05.sandbox")
    active = getattr(sandbox, "ROOT", root)
    marker = active / "bin" / ("lia-agenthub" + SUFFIX)
    if getattr(sandbox, "READY", False):
        # O bootstrap já verificou o PATH original. No Python 3.11 para
        # Windows, which antepõe "." mesmo com NoDefaultCurrentDirectoryInExePath.
        # Na bancada ativa, exigir o marcador na primeira entrada privada.
        first = os.environ.get("PATH", "").split(os.pathsep, 1)[0]
        if (Path(first) != marker.parent or not inside(marker, active)
                or not marker.is_file() or not os.access(marker, os.X_OK)):
            raise Violation("Hub instalado como CLI fora da bancada")
        return
    cli = shutil.which("lia-agenthub")
    if cli and (Path(cli) != marker or not inside(cli, active)):
        raise Violation("Hub instalado como CLI fora da bancada")


@contextmanager
def _temporary_root():
    parent = _temp_parent()
    if os.name != "nt":
        with tempfile.TemporaryDirectory(prefix=".p5-", dir=parent) as folder:
            yield Path(folder)
        return
    # No Windows, mkdir(0700) do tempfile pode excluir o token restrito do
    # executor. Criar exclusivamente com a ACL herdada do TEMP do sistema.
    root = parent / (".p5-" + secrets.token_hex(6))
    root.mkdir()
    try:
        yield root
    finally:
        if root.resolve() != root:
            raise Violation("raiz temporária redirecionada")
        shutil.rmtree(root)


# O Agendador simulado da fase B exige o Python base, inclusive nos mutantes.
COORD_FIXTURES = {
    "tests/test_coord_b.py": {"DESPACHO_ORIGINAL": "despachar.py"},
    "tests/test_coord_review.py": {"DESPACHO_ORIGINAL": "despachar.py"},
    "tests/test_coord_mutants.py": {"DESPACHO_ORIGINAL": "despachar.py", "HUB_HIGIENE": "higiene.py"},
    "tests/test_coord_copy.py": {"COORD_QUEUE_SNAPSHOT": "snapshot-v1.json", "HUB_HIGIENE": "higiene.py"},
}
BASE_SUITES = frozenset(COORD_FIXTURES)
ALETHE_SUITES = BASE_SUITES | {"tests/test_coord_alethe.py", "tests/test_coord_roles.py",
                               "tests/test_coord_roles_mutants.py"}


def copy_coord_fixtures(suite, target):
    # Opção privada do verificador. Nunca descobrir a fila, o Hub ou o cadastro
    # do host pelas variáveis de operação. Cada filho só recebe cópias locais.
    directory = sys._xoptions.get("lia_coord_fixtures")
    if not directory or suite not in COORD_FIXTURES:
        return
    source = Path(directory)
    if not source.is_absolute() or source.resolve(strict=True) != source:
        raise Violation("diretório de fixtures da coordenação inválido")
    for filename in COORD_FIXTURES[suite].values():
        path = source / filename
        if not path.exists():
            continue
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise Violation("fixture de coordenação redirecionada")
        shutil.copyfile(path, target / filename)


def ui_verifier():
    """Lia-AgentHub 942689d. Só o verificador, sem instalar a Skill ou importar o Hub."""
    member = Path("skills/lia-ui-ux-quality/scripts/verifica_ui.py")
    if os.environ.get("LIA_TEST_SANDBOX") == "1":
        source = validate(os.environ) / member.name
    else:
        source = REPO / ".agents" / member
        if not source.exists():
            # Checkout de revisão autorizado enquanto a Skill aguarda distribuição.
            source = REPO.parent / "hub-uiux-final" / member
    if not source.is_file() or source.resolve(strict=True) != source or source.stat().st_nlink != 1:
        raise Violation("verifica_ui.py ausente ou redirecionado")
    data = source.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != "aab59f180460849ea8e2cbcf2243eaa0a6f7e136b3731bdcd70042db3e977c08":
        raise Violation("verifica_ui.py diverge da revisão fixada do Hub")
    return data


@contextmanager
def fresh(*, alethe=False, suite=None):
    """Uma raiz por check, inclusive para as provas negativas aninhadas."""
    with _temporary_root() as root, _lease(root) as ticket:
        reject_installed_hub(root)
        if suite == "tests/test_ui_quality.py":
            (root / "verifica_ui.py").write_bytes(ui_verifier())
        (root / "ports").mkdir()
        env = {key: os.environ[key] for key in (
            "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
        ) if os.environ.get(key)}
        if os.environ.get("LIA_EXIGE_LINKS") == "1":
            env["LIA_EXIGE_LINKS"] = "1"
        for name, relative in DIRECTORIES.items():
            directory = root / relative
            directory.mkdir(exist_ok=True)
            env[name] = str(directory)
        tools = root / "bin"
        tools.mkdir()
        # A descoberta do shim npm também deve terminar aqui, mesmo quando
        # node e um cliente oficial compartilham o diretório de instalação.
        (tools / "codex.cmd").touch()
        (tools / "claude.cmd").touch()
        for name in FAKES:
            # A política troca os marcadores pela fixture Python antes do spawn.
            marker = tools / (name + SUFFIX)
            marker.touch()
            marker.chmod(0o700)
        config = root / "gitconfig"
        # O índice das fixtures guarda LF independentemente do Git do host.
        config.write_text("[core]\n\tlongpaths = true\n\tautocrlf = input\n", encoding="ascii")
        queue = os.environ.get("ALETHE_QUEUE_PY", "")
        if alethe and queue and Path(queue).is_absolute() and Path(queue).is_file():
            # Cópia byte a byte dentro da raiz descartável: o filho nunca lê fora dela.
            # A carga confere também o runner a dois níveis acima: preservar o layout da distribuição.
            source, target = Path(queue).resolve(), root / "alethe"
            runner = Path(".agents/skills/alethe/scripts/orchestrate.py")
            for relative in (Path("tools/alethe-queue/queue.py"), runner):
                (target / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source.parents[2] / relative, target / relative)
            copy_coord_fixtures(suite, target)
        paths = [str(tools)]
        for tool in ("git", "node"):
            if executable := shutil.which(tool):
                paths.append(str(Path(executable).resolve().parent))
        paths.append(str(Path(sys.executable).parent))
        env.update(NoDefaultCurrentDirectoryInExePath="1", LIA_TEST_ROOT=str(root), LIA_TEST_SANDBOX="1", LIA_TEST_LEASE=ticket,
                   PATH=os.pathsep.join(dict.fromkeys(paths)), PYTHONIOENCODING="utf-8",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(config),
                   GIT_CEILING_DIRECTORIES=str(root), GIT_ALLOW_PROTOCOL="",
                   GIT_TERMINAL_PROMPT="0", NO_PROXY="*")
        validate(env)
        yield root, env


def node_fixture(command):
    return (len(command) == 3 and command[1] == "tests/p05/node_orphan.cjs"
            and "p05.sandbox" in sys.modules
            and inside(command[2], validate(os.environ)))


def check_job(process):
    check_usage(process.resource_usage())


def check_usage(usage):
    if not usage or usage.get("job_active_processes") != 0:
        raise Violation("encerramento do Job não confirmado")
    if usage.get("active_before_terminate") != 0:
        raise Violation(f"descendente vivo antes do término do Job "
                        f"({usage.get('active_before_terminate')}/{usage.get('job_process_count')})")


def run_group(command, env):
    """No POSIX a sessão dedicada identifica a árvore desta checagem."""
    with subprocess.Popen(command, cwd=REPO, env=env, start_new_session=True) as process:
        try:
            return process.wait() == 0
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            else:
                raise Violation("descendente vivo antes do término do grupo")
