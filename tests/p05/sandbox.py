"""Primeiro import dos testes P0.5 e ponto de entrada dos processos isolados.

Use `from p05 import sandbox` antes do app. Para filhos da mesma checagem,
use [*sandbox.bench.BOOT, "tests/p05/test_exemplo.py", ...] e reserve a porta
com sandbox.port(n) até o fim do servidor. Confira sandbox.bench.check_job
após wait(). As arestas observadas ficam em sandbox.lockdep.edges().

O audit hook detecta desvios em testes de confiança. Não isola código hostil
nem substitui as ACLs ou o Job Object que contém toda a árvore no Windows.
"""
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.modules["p05.sandbox"] = sys.modules[__name__]

from p05 import bench

if any(name == "app" or name.startswith("app.") for name in sys.modules):
    raise SystemExit("P05_EARLY_APP")

if sys.argv[1:3] == ["--negative", "N-6"]:
    sys.path.insert(0, sys.argv[3])
if sys.argv[1:3] == ["--negative", "N-6-cli"]:
    os.environ["PATH"] = sys.argv[3] + os.pathsep + os.environ["PATH"]

try:
    ROOT = bench.validate(os.environ)
    bench.reject_installed_hub(ROOT)
except bench.Violation as error:
    print(f"P05_REFUSED: {error}", file=sys.stderr)
    raise SystemExit(78) from None

import runpy
import secrets
from collections.abc import Set
from importlib.machinery import PathFinder
import socketserver
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from p05 import inventory, launch, lockdep, metadata

sys.dont_write_bytecode = True
tempfile.tempdir = os.environ["TEMP"]
SUITE = os.environ.get("LIA_TEST_SUITE") or Path(sys.argv[1] if len(sys.argv) > 1 else sys.argv[0]).stem


class _Ports(Set):
    """Todos os processos consultam os registros vivos da mesma checagem."""
    def __iter__(self):
        return iter({int(name.split(".", 1)[0]) for name in os.listdir(ROOT / "ports")})

    def __contains__(self, number):
        return number in iter(self)

    def __len__(self):
        return sum(1 for _ in self)


PORTS = _Ports()
_HOST_REJECTION = {"test_app_discovery", "test_external_engine_inspection"}
_wildcard_socket = ContextVar("wildcard_socket", default=None)
_WRITE = os.O_WRONLY | os.O_RDWR | os.O_TRUNC | os.O_CREAT | os.O_APPEND


def deny(event):
    # A recusa continua fatal mesmo quando o código sob teste captura a exceção.
    (ROOT / ".violation").touch()
    print(f"Isolamento violado ({event})", file=sys.stderr, flush=True)
    raise bench.Violation(event)


def _audit(event, args):
    if event not in inventory.EVENTS:
        deny("evento de auditoria sem classificação")
    if event == "winreg.OpenKey" and args[1] in (
        r"SOFTWARE\Epic Games\Unreal Engine\Builds", r"SOFTWARE\EpicGames\Unreal Engine",
        r"SOFTWARE\Microsoft\VisualStudio\SxS\VS7", r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
    ):
        # As instalações são fixtures explícitas. Não consultar as do host.
        raise FileNotFoundError
    if event == "open":
        _path(args[0], bool(args[2] & _WRITE))
    elif event == "_winapi.CopyFile2":
        # shutil.copy2 usa o atalho nativo no Windows, sem emitir open.
        _path(args[0])
        _path(args[1], True)
    elif event in ("os.chdir", "os.listdir", "os.scandir"):
        _path(args[0] if args and args[0] is not None else ".")
    elif event in ("os.remove", "os.rmdir"):
        name, directory = args
        if directory != -1 and os.name == "posix":
            # shutil.rmtree usa nomes relativos ao descritor da pasta.
            name = Path(metadata._readlink(f"/proc/self/fd/{directory}")) / os.fsdecode(name)
        _path(name, True, unlink=True)
    elif event in ("os.mkdir", "os.chmod", "os.utime", "os.truncate"):
        _path(args[0], True)
    elif event in ("os.rename", "os.link"):
        _path(args[0], True)
        _path(args[1], True)
    elif event == "os.symlink":
        _path(args[1], True)
    elif event == "subprocess.Popen":
        policy.audit(*args)
    elif event in ("os.system", "os.startfile", "os.spawn", "os.exec", "os.posix_spawn"):
        deny(event)
    elif event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        address = args[1]
        if (not isinstance(address, tuple) or len(address) < 2
                or address[0] != "127.0.0.1" or address[1] not in PORTS):
            deny(event)
    elif event == "socket.bind":
        sock, address = args
        if not isinstance(address, tuple) or len(address) != 2 or type(address[1]) is not int:
            deny(event)
        host, number = address
        if host == "127.0.0.1":
            # run._headless_status testa a ocupação da porta com bind.
            if number != 0 and not _reserved_bind(number):
                deny(event)
        elif (address == ("0.0.0.0", 0) and SUITE in _HOST_REJECTION
              and sock is not None and sock is _wildcard_socket.get()):
            print("P05 socket.bind curinga efêmero para teste de rejeição", file=sys.stderr, flush=True)
        else:
            deny(event)
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo"):
        host = args[0]
        if event == "socket.getnameinfo":
            if not isinstance(host, tuple) or len(host) < 2:
                deny(event)
            host = host[0]
        if host not in ("127.0.0.1", None):
            deny(event)


def _reserved_bind(number):
    if SUITE not in ("test_headless", "test_headless_request_cli"):
        return False
    if number in PORTS:
        return True
    return (SUITE == "test_headless" and sys.argv[1:] == ["--port", str(number)]
            and (ROOT / f".bind-{number}").is_file())


@contextmanager
def reserve_bind(sock):
    """Permitir ao segundo launcher repetir o bind, sem autorizar conexão."""
    host, number = sock.getsockname()
    if host != "127.0.0.1" or not number:
        raise ValueError("socket sem porta local")
    record = ROOT / f".bind-{number}"
    record.touch(exist_ok=False)
    try:
        yield
    finally:
        record.unlink()


@contextmanager
def port(number):
    """Reserva explícita antes de iniciar o servidor em processo filho."""
    if type(number) is not int or not 0 < number < 65536:
        raise ValueError("porta inválida")
    record = ROOT / "ports" / f"{number}.{secrets.token_hex(12)}"
    record.touch(exist_ok=False)
    try:
        yield
    finally:
        record.unlink()


def _observe_servers():
    activate = socketserver.TCPServer.server_activate
    close = socketserver.TCPServer.server_close

    if SUITE in _HOST_REJECTION:
        from http.server import ThreadingHTTPServer
        bind = ThreadingHTTPServer.server_bind

        def bind_fixture(server):
            if server.server_address != ("0.0.0.0", 0):
                return bind(server)
            # Fazer o bind real, sem o getfqdn do HTTPServer que consultaria
            # o nome da máquina. Só aceitar clientes locais nesta fixture.
            token = _wildcard_socket.set(server.socket)
            try:
                socketserver.TCPServer.server_bind(server)
            finally:
                _wildcard_socket.reset(token)
            server.server_name, server.server_port = server.server_address
            verify = server.verify_request
            server.verify_request = lambda request, addr: addr[0] == "127.0.0.1" and verify(request, addr)

        ThreadingHTTPServer.server_bind = bind_fixture

    def start(server):
        activate(server)
        host, number = server.server_address[:2]
        if host == "127.0.0.1" or (host == "0.0.0.0" and SUITE in _HOST_REJECTION):
            server._p05_registration = port(number)
            server._p05_registration.__enter__()

    def stop(server):
        registration = vars(server).pop("_p05_registration", None)
        try:
            if registration:
                registration.__exit__(None, None, None)
        finally:
            close(server)

    socketserver.TCPServer.server_activate = start
    socketserver.TCPServer.server_close = stop


class _InstallPolicy:
    """Preservar a ordem real dos imports e dos handlers atexit das fixtures."""
    @staticmethod
    def find_spec(fullname, path, target=None):
        if fullname not in ("app.lia.windows_process_launch", "app.lia.validation_sessions", "app.lia.hygiene_report",
                            "app.lia.engine_process", "app.lia.env_contract", "app.lia.godot"):
            return None
        spec = PathFinder.find_spec(fullname, path)
        execute = spec.loader.exec_module

        def load(module):
            execute(module)
            if fullname == "app.lia.godot":
                module._discovery_locations = _paths.godot_locations(module._discovery_locations)
            elif fullname == "app.lia.windows_process_launch":
                if SUITE == "--history":
                    # Os dois snapshots são anteriores ao hook de lançamento.
                    module.create_suspended = lambda *a, **kw: deny("launcher histórico")
                module.launch_policy = policy.native
            elif fullname == "app.lia.env_contract":
                module.env_for = policy.environment(module)
            elif fullname == "app.lia.validation_sessions":
                policy.parser = ["-I", "-S", "-B", "-c", module.PARSER]
            elif fullname == "app.lia.hygiene_report":
                module._hub_source = policy.hub_source
                module._hub_command = policy.hub_command(module._hub_command)
            elif fullname == "app.lia.engine_process":
                if os.name == "nt":
                    from p05 import jobs
                    jobs.install(deny)
                    module._job_observer = jobs
        spec.loader.exec_module = load
        return spec


policy = launch.LaunchPolicy(ROOT, SUITE, deny, PORTS)
_paths = metadata.Paths(ROOT, policy, deny)
_path = _paths.check
sys.addaudithook(_audit)
_paths.install()
_observe_servers()
lockdep.install()
if not (SUITE == "test_windows_evidence" and sys.argv[1:2] == ["--fixture"]):
    sys.path.insert(0, str(bench.REPO))
policy.install()
sys.meta_path.insert(0, _InstallPolicy)
READY = True


def _main(target, *args):
    if target.startswith("tests/") or target == "--negative":
        # Somente após a instalação dos hooks e a validação da raiz descartável.
        from app.lia.storage import resolve_root
        resolve_root()
    if target == "--supervise":
        import verify_alpha
        command = list(args)
        if not (command[:len(bench.BOOT)] == bench.BOOT or
                (policy.node and command[0] == policy.node and
                 ["node", *command[1:]] in [cmd for _, cmd in verify_alpha.CHECKS.values()])):
            deny("comando do supervisor")
        policy.supervised = command
        raise SystemExit(0 if verify_alpha._supervise(command, dict(os.environ)) else 1)
    elif target == "--history":
        from p05.history import reproduce
        reproduce(*args)
    elif target == "--fixture":
        sys.argv = ["-c", *args[1:]]
        namespace = {"__name__": "__main__", "__package__": None}
        exec(compile(args[0], "<string>", "exec"), namespace)
    elif target == "--script":
        sys.argv = list(args)
        runpy.run_path(args[0], run_name="__main__")
    elif target == "--hub-module" and bench.inside(os.environ["PYTHONPATH"], ROOT):
        sys.path.insert(0, os.environ["PYTHONPATH"])
        sys.argv = ["lia_agenthub", *args]
        runpy.run_module("lia_agenthub", run_name="__main__")
    elif target == "--fake":
        from p05.fakes import cli
        cli(*args)
    elif target == "--negative":
        from p05.negative import exercise
        exercise(*args)
    elif target == "-m" and args == ("compileall", "-q", "app", "desktop.py"):
        sys.pycache_prefix = str(ROOT / "cache")
        sys.argv = list(args)
        runpy.run_module("compileall", run_name="__main__")
    elif target.startswith("tests/") and target.endswith(".py") and bench.inside(bench.REPO / target, bench.TESTS):
        copy = ROOT / "alethe/tools/alethe-queue/queue.py"
        if copy.is_file() and target in bench.ALETHE_SUITES:  # criada por bench.fresh() dentro da raiz descartável validada
            os.environ["ALETHE_QUEUE_PY"] = str(copy)
            if os.name == "nt" and target in bench.BASE_SUITES:
                # dispatcher.definition confere is_file() ao compor o XML simulado.
                # Só metadados do irmão do Python base, sem leitura nem lançamento.
                if Path(sys.executable) != Path(sys.base_prefix) / "python.exe":
                    deny("coordenação exige Python base")
                _paths.tools.add(Path(sys.base_prefix) / "pythonw.exe")
                for key, name in bench.COORD_FIXTURES[target].items():
                    fixture = ROOT / "alethe" / name
                    if fixture.is_file():
                        os.environ[key] = str(fixture)
        sys.argv = [str(bench.REPO / target), *args]
        runpy.run_path(sys.argv[0], run_name="__main__")
    else:
        deny("entrada")


if __name__ == "__main__":
    _main(*sys.argv[1:])
