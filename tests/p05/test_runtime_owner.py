"""B19 e G8 (C1). Executar com python -B tests/p05/test_runtime_owner.py -v."""
import sys
from pathlib import Path

ENTRY = "tests/p05/test_runtime_owner.py"
if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha
    raise SystemExit(0 if verify_alpha.check("B19", [sys.executable, ENTRY, *sys.argv[1:]]) else 1)

from p05 import sandbox
from p05 import c1_mutants, fakes

import ast
import atexit
from collections import Counter
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import hashlib
from http.client import HTTPConnection
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import patch


# G8. Arquivo, escopo e chamadas diretas ou pelo supervisor. Repetições
# contam: outra chamada na mesma função também exige revisão do inventário.
INVENTORY_VERSION = 2
LAUNCHES = {
    "app/lia/agent_accounts.py": {
        "_capture": ("engine_process.start", "subprocess.run"),
        "_native": ("engine_process.start",),
        "_codex_status": ("engine_process.start", "subprocess.Popen"),
    },
    "app/lia/agent_cli.py": {
        "_run_windows": ("engine_process.start",),
        "run_bounded": ("subprocess.Popen",),
    },
    "app/lia/agent_runtime.py": {
        "_status_text": ("engine_process.run_command",),
        "_git": ("engine_process.run_command",),
        "_run": ("codex_transport.start", "engine_process.start", "engine_process.start"),
    },
    "app/lia/asset_gateway.py": {
        "Gateway.from_host": ("engine_process.run_command", "engine_process.run_command"),
        "Gateway.run": ("engine_process.run_command",),
    },
    "app/lia/codex_transport.py": {"start": ("engine_process.start",)},
    "app/lia/editor_runs.py": {"launch": ("engine_process.start",)},
    "app/lia/engine_process.py": {
        "_start": ("appcontainer.create_suspended", "windows_process_launch.create_suspended"),
        "run_command": ("subprocess.run", "engine_process._start"),
    },
    "app/lia/godot.py": {"_probe": ("engine_process.start",)},
    "app/lia/godot_runs.py": {"launch": ("engine_process.start",)},
    "app/lia/hygiene_report.py": {"_collect": ("subprocess.Popen",)},
    "app/lia/local_server.py": {"source_revision": ("engine_process.run_command", "engine_process.run_command")},
    "app/lia/resource_archive.py": {"_run_tar": ("engine_process.start",)},
    "app/lia/snapshot_git.py": {"command": ("engine_process.run_command", "engine_process.run_command")},
    "app/lia/unreal_adapter.py": {"_git": ("engine_process.run_command",), "run": ("engine_process.start",)},
    "app/lia/unreal_build_execution.py": {"UnrealBuildExecution._run_stage": ("engine_process.start",)},
    "app/lia/unreal_tag_authoring.py": {"_native_add": ("engine_process.start",)},
    "app/lia/validation_sessions.py": {"_start_parser": ("engine_process.start", "subprocess.Popen")},
    "app/lia/windows_appcontainer.py": {
        "_workspace_acl": ("engine_process.run_command",),
        "Profile.create_suspended": ("self._create_suspended",),
        "Profile._create_suspended": ("windows_process_launch.create_suspended",),
    },
    "app/lia/windows_process_launch.py": {
        "_LaunchApi.__init__": ("CreateProcessW",),
        "create_suspended": ("api.create",),
    },
    "app/lia/windows_unattended.py": {"firewall_states": ("engine_process.run_command",)},
    "run.py": {"ensure": ("engine_process.start", "subprocess.Popen")},
}

LAUNCH_MODULES = {"os", "nt", "posix", "subprocess", "_winapi", "_posixsubprocess", "asyncio",
                  "multiprocessing", "webbrowser", "pty", "engine_process", "codex_transport",
                  "windows_process_launch", "api"}
NATIVE_LAUNCH = re.compile(r"(?:CreateProcess\w*|ShellExecute\w*|WinExec|RtlCreateUserProcess|NtCreateUserProcess)")


def is_launcher(name):
    module, _, method = name.rpartition(".")
    if module == "subprocess":
        return not method.isupper() and method not in {
            "CompletedProcess", "SubprocessError", "CalledProcessError", "TimeoutExpired", "list2cmdline"}
    if module in {"os", "nt", "posix"}:
        return method.startswith(("spawn", "exec", "posix_spawn", "fork", "startfile", "popen", "system"))
    return (name in {"engine_process.start", "engine_process._start", "engine_process.run_command",
                     "codex_transport.start", "api.create", "pty.spawn", "_posixsubprocess.fork_exec",
                     "commands.getoutput", "commands.getstatusoutput"}
            or method in {"Popen", "Process", "Pool", "create_suspended", "_create_suspended", "ProcessPoolExecutor",
                          "create_subprocess_exec", "create_subprocess_shell", "subprocess_exec", "subprocess_shell"}
            or NATIVE_LAUNCH.fullmatch(method)
            or module.startswith("multiprocessing") and method == "Manager"
            or module == "webbrowser" and method.startswith("open"))


class LaunchScan(ast.NodeVisitor):
    """Exigir chamadas diretas para poder conferir o argumento de ambiente."""

    def __init__(self, path):
        self.path = path
        self.scopes = []
        self.aliases = {}
        self.direct = set()
        self.calls = Counter()
        self.invalid = []
        if path == "app/lia/engine_process.py":
            self.aliases.update({k: "engine_process." + k for k in ("start", "_start", "run_command")})
        elif path == "app/lia/codex_transport.py":
            self.aliases["start"] = "codex_transport.start"

    def visit_Module(self, node):
        # Uma função pode usar um alias importado depois da definição.
        for statement in node.body:
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                self.visit(statement)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        outer = self.aliases
        self.aliases = outer.copy()
        self.scopes.append(node)
        self.generic_visit(node)
        self.scopes.pop()
        self.aliases = outer

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def visit_Import(self, node):
        for item in node.names:
            if item.asname:
                self.aliases[item.asname] = item.name

    def visit_ImportFrom(self, node):
        for item in node.names:
            if item.name == "*":
                self.invalid.append((node.lineno, "import *"))
            self.aliases[item.asname or item.name] = ".".join(filter(None, (node.module, item.name)))

    def name(self, node):
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id).removeprefix("app.lia.")
        if isinstance(node, ast.Attribute):
            return (self.name(node.value) + "." + node.attr).removeprefix("app.lia.")
        if isinstance(node, ast.Subscript) and self.name(node.value) == "sys.modules":
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                return node.slice.value.removeprefix("app.lia.")
        if isinstance(node, ast.Call):
            call = self.name(node.func)
            if call == "getattr" and len(node.args) >= 2:
                key = node.args[1]
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    return self.name(node.args[0]) + "." + key.value
            if call in {"__import__", "importlib.import_module"} and node.args and isinstance(node.args[0], ast.Constant):
                return str(node.args[0].value).removeprefix("app.lia.")
            if call in {"_api", "_LaunchApi", "windows_process_launch._api", "windows_process_launch._LaunchApi"}:
                return "api"
        return ""

    def visit_Assign(self, node):
        value = self.name(node.value)
        if self.path == "app/lia/engine_process.py" and ast.unparse(node) == "start = _start":
            self.direct.add(node.value)  # único alias público do supervisor
        if value in LAUNCH_MODULES:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.aliases[target.id] = value
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        # A anotação de _processes em validation_sessions usa subprocess.Popen.
        self.direct.update(n for n in ast.walk(node.annotation) if isinstance(n, ast.Attribute) and n.attr == "Popen")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if (isinstance(node, ast.Attribute) and node.attr in {"__dict__", "__getattribute__"}
                and self.name(node.value) in LAUNCH_MODULES):
            self.invalid.append((node.lineno, "lançador dinâmico"))
        if isinstance(node.ctx, ast.Load) and node not in self.direct:
            name = self.name(node)
            if is_launcher(name):
                self.invalid.append((node.lineno, f"referência indireta a {name}"))
        self.generic_visit(node)

    visit_Name = visit_Attribute

    def visit_Constant(self, node):
        # Vinculações Win32 por nome (ctypes, GetProcAddress, bind).
        if isinstance(node.value, str) and NATIVE_LAUNCH.fullmatch(node.value):
            self.calls[(".".join(s.name for s in self.scopes), node.value)] += 1

    def visit_Call(self, node):
        self.direct.add(node.func)
        name = self.name(node.func)
        if name in {"__import__", "importlib.import_module"} and not self.name(node):
            self.invalid.append((node.lineno, "import dinâmico"))
        if name == "vars" and node.args and self.name(node.args[0]) in LAUNCH_MODULES:
            self.invalid.append((node.lineno, "lançador dinâmico"))
        if name == "getattr" and len(node.args) >= 2:
            if (self.name(node.args[0]) in LAUNCH_MODULES and not isinstance(node.args[1], ast.Constant)):
                self.invalid.append((node.lineno, "lançador dinâmico"))
            if node not in self.direct and is_launcher(self.name(node)):
                self.invalid.append((node.lineno, "lançador indireto"))
        if is_launcher(name):
            self.calls[(".".join(s.name for s in self.scopes), name)] += 1
            if not self.filtered(name, node):
                self.invalid.append((node.lineno, name))
        self.generic_visit(node)

    def filtered(self, name, call):
        if name == "api.create":
            # A política de C0 valida o ambiente já filtrado e acrescenta o
            # nome da suíte ao bootstrap Python. Nada mais pode alterar env.
            if not self.scopes or len(call.args) < 7 or ast.unparse(call.args[6]) != "_environment(env)":
                return False
            scope = self.scopes[-1]
            before = [ast.unparse(stmt) for stmt in scope.body[:2]]
            uses = [n for stmt in scope.body[2:] for n in ast.walk(stmt) if isinstance(n, ast.Name) and n.id == "env"]
            return (before == ["env = child_env(env)", "if launch_policy is not None:\n"
                               "    argv, cwd, env = launch_policy(argv, cwd, env, contained=bool(security))"]
                    and uses == [call.args[6].args[0]])
        env = next((kw.value for kw in call.keywords if kw.arg == "env"), None)
        if (name in {"engine_process.start", "engine_process._start", "codex_transport.start"}
                or name.endswith("create_suspended")):
            index = 3 if name == "codex_transport.start" else 2
            if len(call.args) > index:
                env = call.args[index]
        return (isinstance(env, ast.Call) and len(env.args) == 1 and not env.keywords
                and self.name(env.func) in {"engine_process.child_env", "windows_process_launch.child_env"})


def audit_launches(path, source):
    scan = LaunchScan(path)
    scan.visit(ast.parse(source, filename=path))
    expected = Counter((scope, call) for scope, calls in LAUNCHES.get(path, {}).items() for call in calls)
    if expected != scan.calls:
        raise AssertionError(f"inventário {path}: +{scan.calls - expected} -{expected - scan.calls}")
    if scan.invalid:
        raise AssertionError(f"sem child_env {path}: {scan.invalid}")


def child(case, root, *, timeout=12):
    from app.lia import engine_process

    command = [*sandbox.bench.BOOT, ENTRY, "--child", case]
    env = engine_process.minimal_env()
    env["LIA_PROJECTS_DIR"] = str(root)
    if os.name == "nt":
        process = engine_process.start(command, sandbox.ROOT, env)
        try:
            result = process.wait(timeout)
        finally:
            process.close()
        sandbox.bench.check_job(process)
        if result["truncated"]:
            raise AssertionError("saída incompleta")
        return result["exit_code"], result["stdout"], result["stderr"]
    result = subprocess.run(command, cwd=sandbox.ROOT, env=env, capture_output=True,
                            text=True, timeout=timeout)
    return result.returncode, result.stdout, result.stderr


def call(address, method="GET", path="/api/health", body=None):
    connection = HTTPConnection(*address, timeout=6)
    try:
        connection.request(method, path, body)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def desktop_case(root, mutation):
    target = c1_mutants.apply(mutation) if mutation else None
    import desktop
    from app import server
    from app.lia import engine_process, local_server, runtime_owner

    if mutation and target not in (Path(desktop.__file__), Path(runtime_owner.__file__)):
        raise AssertionError("mutante não importado")

    hooks = fakes.Hooks()
    entered, resume = hooks.pause("slow_get")
    write = threading.Event()
    trace = {}
    original = server.Handler._route_admitted
    marker = root / "terminal"
    response = []

    class Writer(threading.Thread):
        def run(self):
            if write.wait(6):
                marker.write_bytes(b"terminal")
                hooks("write")

        def join(self, timeout=None):
            write.set()
            super().join(timeout)
            if not self.is_alive():
                hooks("join")

    writer = Writer(daemon=True)

    def slow(handler):
        owner = getattr(handler.server, "runtime_owner", None)
        trace["during"] = owner.global_inflight if owner else None
        writer.start()
        if owner:
            owner.register_activity(writer)
        hooks("slow_get")
        original(handler)
        hooks("request_end")

    class Server(server.ThreadingHTTPServer):
        def shutdown(self):
            hooks("shutdown")
            super().shutdown()
            # O laço de aceitação já saiu, mas o handler ainda não.
            resume.set()

    class View:
        settings = {}

        def create_window(self, title, url, **kwargs):
            self.client = threading.Thread(
                target=lambda: response.append(call(httpd.server_address)), daemon=True)

        def start(self, **kwargs):
            self.client.start()
            if not entered.wait(6):
                raise AssertionError("a requisição não chegou")
            hooks("close")

    def released():
        owner = getattr(httpd, "runtime_owner", None)
        trace["at_release"] = owner.global_inflight if owner else None
        trace["file_at_release"] = marker.is_file()
        write.set()

    def factory(*args):
        nonlocal httpd
        httpd = Server(*args)
        return httpd

    hooks.actions["claim_release"] = released
    view, httpd = View(), None
    with (hooks.after(runtime_owner.Runtime, "attach", "attach"),
          hooks.after(engine_process, "shutdown", "engine_shutdown"),
          hooks.after(local_server, "_release", "claim_release"),
          patch.object(server.Handler, "_route_admitted", slow)):
        desktop.run_window(view, server_factory=factory)
        view.client.join(6)
        threading.Thread.join(writer, 6)  # observar também o escritor que escapou
    if (writer.is_alive() or view.client.is_alive() or response[0][0] != 200
            or marker.read_bytes() != b"terminal" or local_server.active(root)[0]):
        raise AssertionError("fixture incompleta")
    events = [name for _, name in hooks.events]
    print(json.dumps(dict(trace, events=events)), flush=True)
    if events.index("write") > events.index("claim_release") and not trace["file_at_release"]:
        return 4
    return 0


def exercise(case):
    root = Path(os.environ["LIA_PROJECTS_DIR"])
    if case == "import":
        if "app.server" in sys.modules:
            raise AssertionError("servidor já importado")
        os.environ["LIA_PROJECTS_DIR"] = str(root / "missing")
        before = set(sandbox.ROOT.rglob("*"))
        from app import server
        if before != set(sandbox.ROOT.rglob("*")):
            raise AssertionError("import alterou a árvore")
        return 0
    if case in ("desktop", "M13", "M21"):
        return desktop_case(root, None if case == "desktop" else case)
    if case == "sleep":
        threading.Event().wait(25)
        return 1

    from app.lia import local_server, runtime_owner
    from app.lia.storage import StorageError

    if case == "second":
        try:
            with runtime_owner.owned_runtime(root, None, "cli"):
                return 1
        except StorageError as error:
            if "já existe um Studio ativo" not in str(error):
                raise
            return 0
    if case in ("timeout", "join_timeout"):
        atexit.register((root / "atexit").touch)
        hooks = fakes.Hooks()
        hooks.actions["release"] = (root / "released").touch
        with hooks.after(local_server, "_release", "release"):
            with runtime_owner.owned_runtime(root, None, "cli") as owner:
                entered = threading.Event()

                def blocked():
                    with owner.storage.stage_lock, owner.request() if case == "timeout" else nullcontext():
                        entered.set()
                        threading.Event().wait(40)
                        (root / "late").touch()

                writer = threading.Thread(target=blocked, daemon=True)
                writer.start()
                if not entered.wait(3):
                    raise AssertionError("escritor não iniciou")
                if case == "join_timeout":
                    owner.register_activity(writer)
                    runtime_owner.SHUTDOWN_SECONDS = 0.2
                else:
                    print("deadline", time.monotonic(), flush=True)
            (root / "returned").touch()
        return 1
    raise AssertionError("caso desconhecido")


if __name__ == "__main__" and sys.argv[1:2] == ["--child"]:
    raise SystemExit(exercise(sys.argv[2]))

import run
from app import server
from app.lia import agent_runtime, draft_jobs, engine_process, godot_runs, local_server, runtime_owner, windows_unattended
from app.lia.storage import Storage, StorageError


BENCH_KEYS = {"LIA_PROJECTS_DIR", "LIA_AGENTHUB_ROOT", "LIA_TEST_LEASE", "LIA_TEST_SANDBOX", "LIA_TEST_ROOT"}
SYNTHETIC = {"LIA_OTHER": "synthetic", "LIA_TEST_UNREAL_ROOT": "synthetic"}


def lia_keys(env):
    return {name for name in env if name.upper().startswith("LIA_")}


def check_child_env(native):
    source = {**dict.fromkeys(BENCH_KEYS, "1"), **SYNTHETIC, "lia_other": "x", "LiA_Test": "y",
              "LIA_TEST_SUITE": "host", "PATH": "fixture"}
    # A bancada decora a função na importação. Verificar também a versão
    # exata distribuída, inclusive quando há uma política nativa instalada.
    make_env = getattr(native.child_env, "__wrapped__", native.child_env)
    for policy in (sandbox.policy.prepare, None):
        with patch.object(native, "launch_policy", policy):
            original = source.copy()
            actual = make_env(original)
        expected = {"PATH": "fixture"}
        if actual != expected or source != original:
            raise AssertionError(f"ambiente indevido: {sorted(set(actual) ^ set(expected))}")


@contextmanager
def git_environments():
    """Observar a criação real do Git. Guardar somente nomes de variáveis."""
    captured = []
    if os.name == "nt":
        api = engine_process.windows_process_launch._api()
        create = api.create

        def observe(exe, command, *args):
            if Path(exe).name.casefold() == "git.exe":
                block = args[4]  # lpEnvironment, sétimo argumento de CreateProcessW
                keys = lia_keys(row.partition("=")[0] for row in block[:].split("\0") if row)
                captured.append((command.value.split()[-1], keys))
            return create(exe, command, *args)

        hook = patch.object(api, "create", observe)
    else:
        popen = subprocess.Popen

        def observe(argv, **kwargs):
            if Path(argv[0]).name == "git":
                captured.append((argv[-1], lia_keys(kwargs["env"])))
            return popen(argv, **kwargs)

        hook = patch.object(subprocess, "Popen", observe)
    with patch.dict(os.environ, SYNTHETIC), hook:
        yield captured


class Fixture(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.folder / "root"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, LIA_PROJECTS_DIR=str(self.root)))
        self.enterContext(patch.object(engine_process, "_shutting_down", False))

    def project(self, name="fixture"):
        game = self.folder / name
        game.mkdir()
        source = game / "project.godot"
        source.write_text("config_version=5\n", encoding="utf-8")
        store = Storage(self.root)
        entry = store.create_project(name, source={"descriptor": str(source), "engine": "godot"})
        return store, entry["id"], str(game)

    def prepare(self, *paths):
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(sys, "argv", ["run.py", "--prepare-unattended", *paths]),
              redirect_stderr(err), redirect_stdout(out)):
            code = run.main()
        return code, out.getvalue(), err.getvalue()

    def linked_repository(self):
        store, pid, path = self.project()
        engine_process.run_command(["git", "init", "-q"], cwd=Path(path), timeout=10).check_returncode()
        agent_runtime.save_config(store, pid, dict(enabled=True, agents={}, edit_roots=[], read_roots=[], confirm=True))
        return pid, path


class Integrated(Fixture):
    def test_b19a_second_process(self):
        with runtime_owner.owned_runtime(self.root, None, "cli"):
            self.assertEqual(child("second", self.root), (0, "", ""))
            self.assertTrue(local_server.active(self.root)[0])
        self.assertFalse(local_server.active(self.root)[0])

    def test_b19b_desktop(self):
        code, out, err = child("desktop", self.root)
        self.assertEqual(code, 0, out + err)
        trace = json.loads(out)
        self.assertEqual(trace["during"], 1)
        self.assertEqual(trace["at_release"], 0)
        self.assertTrue(trace["file_at_release"])
        self.assertEqual(trace["events"], [
            "attach", "slow_get", "close", "shutdown", "request_end",
            "engine_shutdown", "write", "join", "claim_release"])

    def test_server_stops_and_refuses_new_requests(self):
        listening, closing, release = threading.Event(), threading.Event(), threading.Event()
        original = runtime_owner.Runtime.start_http

        def start(owner):
            original(owner)
            self.address = owner.httpd.server_address
            listening.set()

        def shutdown(httpd):
            closing.set()
            if not release.wait(6):
                raise AssertionError("a requisição tardia não chegou")
            real_shutdown(httpd)

        # Sem consulta ao Git do checkout para identificar a build.
        real_shutdown = server.ThreadingHTTPServer.shutdown
        with (patch.object(server, "ROOT_DIR", self.folder),
              patch.object(runtime_owner.Runtime, "start_http", start),
              patch.object(server.ThreadingHTTPServer, "shutdown", shutdown),
              redirect_stdout(io.StringIO())):
            thread = threading.Thread(target=server.run, kwargs={"port": 0, "coordinator_only": True}, daemon=True)
            thread.start()
            try:
                self.assertTrue(listening.wait(6))
                self.assertEqual(call(self.address, path="/api/projects")[0], 403)
                self.assertEqual(call(self.address, "POST", "/api/headless/stop", '{"confirm":true}')[0], 202)
                self.assertTrue(closing.wait(6))
                self.assertTrue(local_server.active(self.root)[0])
                status, payload = call(self.address)
                self.assertEqual((status, payload["code"]), (503, "shutting_down"))
            finally:
                release.set()
                thread.join(7)
        self.assertFalse(thread.is_alive())
        self.assertFalse(local_server.active(self.root)[0])

    @unittest.skipUnless(os.name == "nt", "Job Object do Windows")
    def test_g7_engine_waiter_finishes_history_before_unlock(self):
        store, pid, _ = self.project()
        rid = "1" * 12
        store.write_history(pid, godot_runs.NAME, [{
            "id": rid, "action": "run", "state": "running", "executable": "fixture",
            "project_path": "project.godot", "descriptor_sha256": "0" * 64, "descriptor_bytes": 1,
            "version": "fixture", "module_id": "", "task_id": "", "started_at": godot_runs._now(),
            "finished_at": None, "result": None}])
        waiting, saving = threading.Event(), threading.Event()
        hooks = fakes.Hooks()
        release = local_server._release
        persist = store.write_history

        def write(*args):
            if not saving.wait(6):
                raise AssertionError("join ausente")
            persist(*args)
            hooks("history")

        class Waiter(threading.Thread):
            def join(self, timeout=None):
                saving.set()
                super().join(timeout)
                hooks("join")

        def unlock(stream):
            release(stream)
            hooks("release")
            saving.set()

        with (patch.object(local_server, "_release", unlock), patch.object(store, "write_history", write),
              runtime_owner.owned_runtime(self.root, None, "cli")):
            process = engine_process.start([*sandbox.bench.BOOT, ENTRY, "--child", "sleep"],
                                           sandbox.ROOT, engine_process.build_env())
            self.addCleanup(process.close)
            wait = process.wait
            process.wait = lambda: wait(timeout=10, on_tick=waiting.set)
            worker = Waiter(target=godot_runs._wait, args=(store, pid, rid, process), daemon=True)
            worker.start()
            self.assertTrue(waiting.wait(5))
        self.assertEqual([name for _, name in hooks.events], ["history", "join", "release"])
        self.assertFalse(worker.is_alive())
        sandbox.bench.check_job(process)
        row, = store.read_structured(pid, godot_runs.NAME)
        self.assertEqual(row["result"]["exit_code"], engine_process.CANCEL_EXIT_CODE)

    def test_g8_child_environment(self):
        with patch.dict(os.environ, SYNTHETIC):
            for make in (engine_process.minimal_env, engine_process.build_env):
                env = make()
                self.assertEqual(sandbox.bench.validate(env), sandbox.ROOT)
                self.assertEqual(lia_keys(env), BENCH_KEYS)
                self.assertEqual(Path(env["LIA_PROJECTS_DIR"]), self.root)

    def test_g8_prepare_unattended_git_environment(self):
        _, path = self.linked_repository()
        with git_environments() as captured:
            code, out, err = self.prepare(path)
        self.assertEqual(code, 0, err)
        project, = json.loads(out)["projects"]
        self.assertTrue(project["runtime_enabled"])
        self.assertEqual(project["status"], "checked")
        self.assertEqual(captured, [("--show-toplevel", BENCH_KEYS)])

    def test_g8_context_git_environment(self):
        pid, path = self.linked_repository()
        with (server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd,
              runtime_owner.owned_runtime(self.root, httpd, "server") as owner, git_environments() as captured):
            owner.start_http()
            status, payload = call(httpd.server_address, path=f"/api/projects/{pid}/context")
        self.assertEqual(status, 200)
        self.assertEqual(Path(payload["git"]["root"]), Path(path))
        self.assertEqual(captured, [("--show-toplevel", BENCH_KEYS), ("HEAD", BENCH_KEYS)])

    def test_b19c_active_owner(self):
        _, _, path = self.project()
        with local_server.claim(self.root, ("127.0.0.1", 0)):
            self.refused("Studio ativo", path)
            self.assertTrue(local_server.active(self.root)[0])

    def test_b19c_archived_in_batch(self):
        _, _, first = self.project("open")
        store, pid, second = self.project("archived")
        store.archive_project(pid)
        self.refused("arquivado", first, second)

    def test_b19c_diverged(self):
        store, pid, path = self.project()
        store._write_json(self.root / "lia_lifecycle.json", {"projects": {pid: {"state": "diverged"}}})
        self.refused("diverged", path)

    def test_b19c_missing_in_existing_registry_is_diverged(self):
        store, _, path = self.project()
        store._write_json(self.root / "lia_lifecycle.json", {"projects": {}, "unclean_shutdown": True})
        self.refused("diverged", path)

    def test_b19c_timeout_marker_with_prior_backup_is_not_an_initial_root(self):
        store, pid, path = self.project()
        lifecycle = runtime_owner.Lifecycle(store)
        store._write_json(lifecycle.path, {"projects": {pid: {"state": "diverged"}}})
        store._write_json(lifecycle.path, lifecycle._initial_timeout())
        self.refused("diverged", path)

    def test_b19c_pending(self):
        store, pid, path = self.project()
        pending = {"state": "open", "transition": {"state": "pending"}}
        store._write_json(self.root / "lia_lifecycle.json", {"projects": {pid: pending}})
        self.refused("transição pendente", path)

    def test_b19c_delete_blocked(self):
        store, pid, path = self.project()
        store.create_project("inside", str(store.project_path(pid) / "inside"))
        self.refused("delete_blocked", path)

    def refused(self, reason, *paths):
        def files():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.rglob("*")
                    if p.is_file() and p.name != local_server.LOCK_NAME}

        before = files()
        # A sentinela fica antes de toda descoberta de instalações.
        with patch.object(windows_unattended, "preparation", side_effect=AssertionError("preparação indevida")):
            code, out, err = self.prepare(*paths)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(reason, err)
        self.assertEqual(before, files())

    def test_b19d_import(self):
        self.assertEqual(child("import", self.root), (0, "", ""))

    def test_b19e_timeout(self):
        store, pid, path = self.project()
        self.expired("timeout")
        # Nem o primeiro aviso, nem a sua repetição criam uma projeção
        # autoritativa vazia. O índice continua a recusar um arquivado.
        with patch.object(engine_process, "_shutting_down", False):
            code, out, err = self.prepare(path)
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["projects"][0]["status"], "checked")
        self.expired("join_timeout")
        with runtime_owner.owned_runtime(self.root, None, "cli") as owner:
            owner.kernel.check_preparation(pid)
        store.archive_project(pid)
        self.refused("arquivado", path)

    def test_b19e_join_timeout(self):
        store, pid, _ = self.project()
        registry = self.root / "lia_lifecycle.json"
        projects = {pid: {"state": "open", "epoch": 3}}
        store._write_json(registry, {"seq": 7, "projects": projects})
        digest = hashlib.sha256(registry.read_bytes()).hexdigest()
        self.expired("join_timeout")
        data = Storage._read_json(registry)
        self.assertEqual((data["seq"], data["sha_prev"], data["projects"]), (8, digest, projects))

    def expired(self, case):
        before = set(self.root.rglob("*"))
        code, out, err = child(case, self.root, timeout=25)
        self.assertEqual(code, 3, out + err)
        if case == "timeout":
            self.assertTrue(out.startswith("deadline "))
            self.assertLessEqual(15, time.monotonic() - float(out.split()[1]))
            self.assertLess(time.monotonic() - float(out.split()[1]), 20)
        self.assertEqual(set(self.root.rglob("*")), before | {self.root / ".lia-server", self.root / "lia_lifecycle.json"})
        self.assertTrue(Storage._read_json(self.root / "lia_lifecycle.json")["unclean_shutdown"])
        self.assertGreater((self.root / ".lia-server").stat().st_size, 1)
        self.assertFalse(local_server.active(self.root)[0])


class Unit(Fixture):
    def test_g8_launch_inventory(self):
        repo = sandbox.bench.REPO
        paths = {p.relative_to(repo).as_posix() for p in (repo / "app").rglob("*")
                 if p.suffix.lower() in {".py", ".pyw"}} | {"run.py", "desktop.py"}
        self.assertFalse(LAUNCHES.keys() - paths)
        for path in sorted(paths):
            with self.subTest(path=path):
                audit_launches(path, (repo / path).read_bytes())

    def test_g8_child_env_rejects_inherited_and_explicit_keys(self):
        native = engine_process.windows_process_launch
        self.assertIs(engine_process.child_env, native.child_env)
        check_child_env(native)
        self.assertEqual(native.child_env({}), {})
        with patch.dict(os.environ, SYNTHETIC):
            self.assertEqual(lia_keys(native.child_env(os.environ)), BENCH_KEYS)

    def test_g8_coordinator_root_without_host_environment(self):
        with (patch.dict(os.environ, SYNTHETIC),
              patch.object(engine_process, "build_env", engine_process.build_env.__wrapped__),
              patch.object(run, "_service_port", return_value=8118),
              patch.object(run, "_instance", side_effect=[False, True]),
              patch.object(engine_process, "start") as start, patch.object(subprocess, "Popen") as popen):
            self.assertEqual(run.ensure(8118)["state"], "ready")
            if os.name == "nt":
                command, _, env = start.call_args.args
                popen.assert_not_called()
            else:
                command, = popen.call_args.args
                env = popen.call_args.kwargs["env"]
                start.assert_not_called()
            self.assertEqual(lia_keys(env), set())
            self.assertEqual((env["HOST"], env["PORT"]), ("127.0.0.1", "8118"))
            self.assertEqual(command[2:], ["--coordinator", "--coordinator-root", str(self.root)])
            with (patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", command[1:]),
                  patch.object(run, "default_projects_dir", side_effect=AssertionError("raiz implícita")),
                  patch.object(server, "run") as serve):
                self.assertEqual(run.main(), 0)
            self.assertEqual(serve.call_args.kwargs["projects_dir"], self.root)

    def test_g8_coordinator_root_requires_coordinator_and_absolute_path(self):
        for args in (["--stop", "--coordinator-root", str(self.root)],
                     ["--coordinator", "--coordinator-root", "relative"]):
            with (self.subTest(args=args), patch.object(sys, "argv", ["run.py", *args]),
                  patch.object(run, "_available_owner_verifier", side_effect=AssertionError("acesso à raiz")),
                  redirect_stderr(io.StringIO()) as err):
                with self.assertRaises(SystemExit) as failure:
                    run.main()
                self.assertEqual(failure.exception.code, 2)
                self.assertIn("caminho absoluto", err.getvalue())

    def test_attach_reconciles_before_preparation(self):
        store, pid, path = self.project()
        registry = self.root / "lia_lifecycle.json"
        store._write_json(registry, {"projects": {pid: {"state": "pending"}}})
        attach = runtime_owner.Lifecycle.attach

        def reconcile(kernel):
            self.assertTrue(local_server.active(self.root)[0])
            attach(kernel)
            self.assertEqual(kernel.projects[pid]["state"], "pending")
            store.archive_project(pid)
            store._write_json(registry, {"projects": {pid: {"state": "archived"}}})
            attach(kernel)

        with (patch.object(runtime_owner.Lifecycle, "attach", reconcile),
              patch.object(windows_unattended, "preparation") as preparation):
            code, _, err = self.prepare(path)
        self.assertEqual(code, 1)
        self.assertIn("arquivado", err)
        preparation.assert_not_called()

    def test_shutdown_order_with_kernel_and_draft(self):
        hooks = fakes.Hooks()

        class Kernel:
            def attach(self):
                hooks("attach")

            def close_admissions(self):
                hooks("close")

            def cancel_leases(self):
                hooks("leases")

            def mark_uncertain(self):
                hooks("uncertain")

        class Handle:
            def cancel(self):
                hooks("draft")

        store = Storage(self.root)
        store.kernel = Kernel()
        key = (str(store.projects_dir), "project", "draft")
        with (patch.object(server, "storage", store),
              patch.dict(draft_jobs._active, {key: Handle()}),
              hooks.after(engine_process, "shutdown", "engine"),
              hooks.after(runtime_owner.Runtime, "_join_activities", "joined"),
              hooks.after(local_server, "_release", "release"),
              runtime_owner.owned_runtime(self.root, None, "cli") as owner):
            with self.assertRaisesRegex(ValueError, "teste"), owner.request():
                raise ValueError("teste")
            self.assertEqual(owner.global_inflight, 0)
        self.assertEqual([name for _, name in hooks.events],
                         ["attach", "close", "leases", "draft", "engine", "joined", "uncertain", "release"])


class NegativeControls(Fixture):
    def test_g8_mutants(self):
        bypass = {"G8_GIT", "G8_COORDINATOR", "G8_COORDINATOR_POSIX", "G8_PARSER", "G8_CONTAINER",
                  "G8_COMMAND", "G8_TRANSPORT", "G8_NATIVE", "G8_NATIVE_FILTER", "G8_LATE",
                  "G8_CALLBACK", "G8_DYNAMIC", "G8_DICT"}
        extra = {"G8_EXTRA", "G8_DUPLICATE", "G8_ALIAS", "G8_CHECK_CALL", "G8_SPAWN", "G8_STARTFILE", "G8_WIN32"}
        filters = {"G8_FILTER", "G8_CASE", "G8_HOST"}
        self.assertEqual(INVENTORY_VERSION, 2)
        self.assertEqual(c1_mutants.VERSION, INVENTORY_VERSION)
        self.assertEqual(set(c1_mutants.CORPUS), {"M13", "M21"} | bypass | extra | filters)
        for mutant in sorted(bypass | extra | filters):
            with self.subTest(mutant=mutant):
                path, source = c1_mutants.mutate(mutant)
                if mutant in filters:
                    native = ModuleType(mutant)
                    exec(compile(source, path, "exec"), vars(native))
                    with self.assertRaisesRegex(AssertionError, "^ambiente indevido"):
                        check_child_env(native)
                else:
                    reason = "^inventário" if mutant in extra else "^sem child_env"
                    with self.assertRaisesRegex(AssertionError, reason):
                        audit_launches(path, source)
                print(mutant, "RED", flush=True)

    def test_b19b_mutants(self):
        for mutant in ("M13", "M21"):
            with self.subTest(mutant=mutant):
                root = self.root / mutant
                root.mkdir()
                code, out, err = child(mutant, root)
                self.assertEqual(code, 4, out + err)
                trace = json.loads(out)
                events = trace["events"]
                self.assertEqual("attach" in events, mutant != "M13")
                self.assertLess(events.index("claim_release"), events.index("write"))
                self.assertFalse(trace["file_at_release"])
                print(mutant, "RED", *events, flush=True)


if __name__ == "__main__":
    unittest.main()
