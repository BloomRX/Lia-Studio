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
from p05 import launch, lockdep, metadata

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
_WRITE = os.O_WRONLY | os.O_RDWR | os.O_TRUNC | os.O_CREAT | os.O_APPEND


def deny(event):
    # A recusa continua fatal mesmo quando o código sob teste captura a exceção.
    (ROOT / ".violation").touch()
    print(f"Isolamento violado ({event})", file=sys.stderr, flush=True)
    raise bench.Violation(event)


def _audit(event, args):
    if event == "winreg.OpenKey" and args[1] in (
        r"SOFTWARE\Epic Games\Unreal Engine\Builds", r"SOFTWARE\EpicGames\Unreal Engine",
        r"SOFTWARE\Microsoft\VisualStudio\SxS\VS7", r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
    ):
        # As instalações são fixtures explícitas. Não consultar as do host.
        raise FileNotFoundError
    if event == "open":
        _path(args[0], bool(args[2] & _WRITE))
    elif event in ("os.listdir", "os.scandir"):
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
    elif event == "socket.connect":
        address = args[1]
        if not isinstance(address, tuple) or address[0] != "127.0.0.1" or address[1] not in PORTS:
            deny(event)
    elif event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", None):
        deny(event)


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

    def start(server):
        activate(server)
        host, number = server.server_address[:2]
        if host in ("127.0.0.1", "0.0.0.0"):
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
        if fullname not in ("app.lia.windows_process_launch", "app.lia.validation_sessions",
                            "app.lia.engine_process", "app.lia.godot"):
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
                module.launch_policy = policy.prepare
            elif fullname == "app.lia.validation_sessions":
                policy.parser = ["-I", "-S", "-B", "-c", module.PARSER]
            elif os.name == "nt":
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
        sys.argv = [str(bench.REPO / target), *args]
        runpy.run_path(sys.argv[0], run_name="__main__")
    else:
        deny("entrada")


if __name__ == "__main__":
    _main(*sys.argv[1:])
