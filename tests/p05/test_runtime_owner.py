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

import atexit
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import ctypes
import hashlib
from http.client import HTTPConnection
import io
import json
import logging
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile


def child(case, root, *, timeout=12):
    from app.lia import engine_process

    command = [*sandbox.bench.BOOT, ENTRY, "--child", case]
    from app.lia.env_contract import Profile, env_for
    env = env_for(Profile.OS_MIN, dict(os.environ, LIA_PROJECTS_DIR=str(root)))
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


def call(address, method="GET", path="/api/health", body=None, *, headers=None):
    connection = HTTPConnection(*address, timeout=6)
    try:
        connection.request(method, path, body, headers or {})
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


G8 = {*(f"L{i}" for i in range(1, 10)), *(f"V{i}" for i in range(1, 18)), "H1",
      *(f"P{i}" for i in range(1, 8)), *(f"R{i}" for i in range(1, 8)), "K1", "O1", "U1", "D1",
      "S1", "S2", "S3", "N1"}
if (__name__ == "__main__" and sys.argv[1:2] == ["--child"]
        and sys.argv[2] not in G8 and not sys.argv[2].startswith("refuse-")):
    raise SystemExit(exercise(sys.argv[2]))

from p05.c1_inventory import (FACTORIES, INVENTORY_VERSION, LAUNCHES, PROCESS, READS_COORDINATOR,
                              TEST_ONLY, UTILITY_CALLS, audit_launches)
import desktop
import run
from app import server
from app.lia import agent_accounts, agent_cli, assets, hygiene_report, resource_admission, resource_catalog
from app.lia import agent_runtime, draft_jobs, engine_process, godot_runs, local_server, runtime_owner, windows_unattended
from app.lia.storage import Storage, StorageError
from app.lia import env_contract, project_source, storage, unreal_build_execution, windows_appcontainer
from app.lia.env_contract import Profile


BENCH_KEYS = {"LIA_PROJECTS_DIR", "LIA_AGENTHUB_ROOT", "LIA_TEST_LEASE", "LIA_TEST_SANDBOX", "LIA_TEST_ROOT"}
SYNTHETIC = {"LIA_OTHER": "synthetic", "LIA_TEST_UNREAL_ROOT": "synthetic"}


def lia_keys(env):
    return {name for name in env if name.upper().startswith("LIA_")}


CONTRACT_HASH = "3b990af2492ebfebe44b2e093536b8bd49b253a435f0296b1b4098b6459948c7"
TOKEN = "X" * 43
WINDOW_TOKEN = "W" * 43
VERIFIER = hashlib.sha256(TOKEN.encode("ascii")).hexdigest().encode("ascii")
OWNER_MARKERS = tuple(value.lower().encode(encoding)
                      for value in (TOKEN, WINDOW_TOKEN, "LIA_OWNER_TOKEN", "OWNER_CREDENTIAL")
                      for encoding in ("utf-8", "utf-16-le", "utf-16-be"))


def assert_no_owner(data, sink):
    # Não incluir o conteúdo inspecionado na saída de uma falha.
    raw = data if isinstance(data, bytes) else data.encode("utf-8")
    lowered = raw.lower()
    if any(marker in lowered for marker in OWNER_MARKERS):
        raise AssertionError(f"credencial sintetica em {sink}")


def check_environment(env, sink):
    for key, value in env.items():
        assert_no_owner(key, sink)
        assert_no_owner(value, sink)


def synthetic_parent(folder, root):
    return {
        **dict.fromkeys(env_contract.CONTRACT[Profile.COORDINATOR].inherit, str(folder)),
        **dict.fromkeys(TEST_ONLY, "fixture"), **SYNTHETIC,
        "PATH": str(folder / "empty"), "GODOT_EXECUTABLE": str(folder / "outside" / "godot.exe"),
        "Godot_Executable": str(folder / "outside" / "godot.exe"),
        "LIA_RESOURCE_CATALOG_DB": str(folder / "catalog.sqlite"), "LIA_PROJECTS_DIR": str(root),
        "TEMP": str(folder), "TMP": str(folder), "HOME": str(folder), "USERPROFILE": str(folder),
        "LANG": "C", "LC_ALL": "C", "LC_CTYPE": "C", "HTTP_PROXY": "http://proxy.invalid:8000", "HTTPS_PROXY": "https://proxy.invalid:8443",
        "GIT_DIR": "foreign", "GIT_CONFIG_GLOBAL": "foreign", "CODEX_HOME": "foreign",
        "USERNAME": "fixture", "HOST": "127.0.0.1", "PORT": "8118",
    }


@contextmanager
def fresh_process(parent):
    # Simula outra entrada no mesmo intérprete. O produto não oferece reset.
    with (patch.dict(os.environ, parent, clear=True),
          patch.object(env_contract.owner_guard, "_state", None)):
        yield


def check_matrix(case, module):
    make = getattr(module.env_for, "__wrapped__", module.env_for)
    guard = module.OwnerGuard()
    with patch.object(module, "owner_guard", guard):
        for profile in module.Profile:
            with case.assertRaises(module.ContractError):
                make(profile, {})
        with case.assertRaises(module.ContractError):
            guard.arm(sandbox.ROOT, [VERIFIER], {"UNLISTED": TOKEN}, "")
        guard.arm(sandbox.ROOT, [VERIFIER], {}, "")
        with case.assertRaises(module.ContractError):
            guard.arm(sandbox.ROOT, [], {}, "")
        for profile, spec in module.CONTRACT.items():
            for key in sorted(spec.inherit):
                value = f"http://{TOKEN}.invalid" if key.endswith("_PROXY") else f"prefix{TOKEN}suffix"
                with case.assertRaises(module.ContractError, msg=f"{profile.name} herança {key}"):
                    make(profile, {key: value})
            for key in sorted(spec.overrides):
                with case.assertRaises(module.ContractError, msg=f"{profile.name} override {key}"):
                    make(profile, {}, {key: f"prefix{TOKEN}suffix"})
            with case.assertRaises(module.ContractError):
                make(profile, {TOKEN: "alias"}, windows=True)
            with case.assertRaises(module.ContractError):
                make(profile, {"TEMP": TOKEN}, verifier=None)


def check_contract(case, module):
    make = getattr(module.env_for, "__wrapped__", module.env_for)
    profiles = module.Profile
    case.assertEqual(set(module.CONTRACT), set(profiles))
    parent = synthetic_parent(sandbox.ROOT, sandbox.ROOT / "projects")
    original = parent.copy()
    check_matrix(case, module)
    allowed = {key: f"fixture-{key}" for key in module.CONTRACT[profiles.COORDINATOR].inherit}
    allowed.update(HTTP_PROXY="http://proxy.invalid:8000", HTTPS_PROXY="https://proxy.invalid:8443")
    case.assertEqual(make(profiles.COORDINATOR, allowed, verifier=VERIFIER), allowed)
    with case.assertRaises(module.ContractError):
        make(profiles.COORDINATOR, allowed, {"HOST": f"prefix{TOKEN}"}, verifier=VERIFIER)
    case.assertEqual(make(profiles.COORDINATOR, {"Godot_Executable": "fixture"}, windows=True, verifier=None),
                     {"GODOT_EXECUTABLE": "fixture"})
    case.assertFalse(make(profiles.COORDINATOR, {"Godot_Executable": "fixture"}, windows=False, verifier=None))
    with case.assertRaises(KeyError):
        make("TOOL", parent)
    for proxy in ("https://user@proxy.invalid", "user:pass@proxy.invalid:80", "https://proxy.invalid/path",
                  "https://proxy.invalid?key=fixture", "http://[invalid"):
        case.assertNotIn("HTTP_PROXY", make(profiles.AGENT, {"HTTP_PROXY": proxy}))
    for profile in profiles:
        env = make(profile, parent)
        case.assertIs(module.require_child_env(env), env)
        case.assertIs(env.profile, profile)
        case.assertEqual(make(profile, env), env)
        case.assertFalse(TEST_ONLY.intersection(env))
        case.assertNotIn("LIA_OTHER", env)
        case.assertNotIn("CODEX_HOME", env)
        case.assertFalse(any(k.startswith("GIT_") for k in env))
        case.assertEqual("HTTPS_PROXY" in env, profile in {profiles.AGENT, profiles.COORDINATOR})
        case.assertEqual("HTTP_PROXY" in env, profile in {profiles.AGENT, profiles.COORDINATOR})
        if profile == profiles.COORDINATOR:
            case.assertTrue(READS_COORDINATOR <= env.keys())
        else:
            case.assertFalse(lia_keys(env))
        with case.assertRaises(module.ContractError):
            make(profile, parent, {"LIA_X": "forbidden"})
        with case.assertRaises(TypeError):
            env["X"] = "late"
        with case.assertRaises(AttributeError):
            env.profile = profiles.TOOL
    case.assertEqual(parent, original)
    case.assertEqual(module.CONTRACT_VERSION, 1)
    case.assertEqual(module.CONTRACT_HASH, CONTRACT_HASH)


def startup(case, launcher, parent, root):
    observed = {}
    command = ["run.py", "--coordinator", "--coordinator-root", str(root)]
    with (fresh_process(parent), patch.object(sys, "argv", command),
          patch.object(launcher, "default_projects_dir", side_effect=AssertionError("raiz implícita")),
          patch.object(engine_process, "configure_headless_errors"),
          patch.object(server, "run", side_effect=lambda **kw: observed.update(os.environ)) as serve):
        case.assertEqual(launcher.main(), 0)
        case.assertEqual(serve.call_args.kwargs["projects_dir"], root)
        case.assertTrue(serve.call_args.kwargs["coordinator_only"])
    return observed


def capture(case, parent, root, *, native, cli=False):
    class Intercepted(Exception):
        pass

    with (fresh_process(parent),
          patch.object(run, "_service_port", return_value=8118),
          patch.object(run, "_instance", side_effect=[False, True]),
          patch.object(engine_process.windows_process_launch, "create_suspended", side_effect=Intercepted) as create,
          patch.object(subprocess, "Popen") as popen):
        if not cli:
            storage.resolve_root()
        if native:
            # O supervisor real chega à fronteira Win32 sem criar processo.
            with case.assertRaises(Intercepted):
                run.ensure(8118)
            command, _, env = create.call_args.args
            popen.assert_not_called()
        else:
            with patch.object(run, "os", SimpleNamespace(name="posix", environ=os.environ)):
                if cli:
                    with patch.object(sys, "argv", ["run.py", "--ensure", "--port", "8118"]):
                        case.assertEqual(run.main(), 0)
                else:
                    case.assertEqual(run.ensure(8118)["state"], "ready")
            command, = popen.call_args.args
            env = popen.call_args.kwargs["env"]
            create.assert_not_called()
    case.assertEqual(command[2:], ["--coordinator", "--coordinator-root", str(root)])
    case.assertIs(env.profile, Profile.COORDINATOR)
    return env


def desktop_startup(parent, probe=None, *, verifier=VERIFIER):
    """Janela falsa, com o claim, o verificador e o servidor reais da fixture."""
    observed = {}

    def factory(*args):
        nonlocal httpd
        httpd = server.ThreadingHTTPServer(*args)
        return httpd

    def start(**kwargs):
        channel = "available" if verifier else "unconfigured"
        if httpd.owner_channel != channel or httpd.owner_verifier != verifier:
            raise AssertionError("verificador sintético inativo")
        observed.update(os.environ)
        if probe:
            session = httpd.desktop_session
            with patch("secrets.token_urlsafe", return_value=WINDOW_TOKEN):
                cookie = session.cookie_name + "=" + session.issue(123)
            probe(httpd.server_address, {"Cookie": cookie, "Origin": f"http://127.0.0.1:{httpd.server_port}"})

    httpd = None
    view = SimpleNamespace(settings={}, create_window=lambda *a, **kw: None, start=start)
    run_window = desktop.run_window
    with (fresh_process(parent), patch.object(engine_process, "_shutting_down", False),
          patch.object(sys, "platform", "win32"), patch.dict(sys.modules, webview=view),
          patch.object(desktop, "webview2_available", return_value=True),
          patch.object(desktop, "_show_error", side_effect=AssertionError("desktop recusado")),
          patch.object(desktop, "run_window", side_effect=lambda gui: run_window(gui, server_factory=factory))):
        if desktop.main():
            raise AssertionError("a janela não iniciou")
    return observed


@contextmanager
def capture_logs():
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    logger = logging.getLogger()
    logger.addHandler(handler)
    try:
        with redirect_stdout(output), redirect_stderr(output):
            yield output
    finally:
        logger.removeHandler(handler)
        handler.close()


def stage_receipt(store, pid, folder, license_text="fixture", writer=assets):
    """Materialização real de um membro ZIP com o catálogo em memória."""
    archive = folder / "fixture.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("fixture.svg", b"<svg/>")
    info = archive.stat()
    member = resource_catalog.ArchiveMember("member", "archive", archive, "zip", info.st_size,
                                            info.st_mtime_ns, "fixture.svg", None, None, "confirmed", ())
    link = {"resource": {"resource_id": "member", "revision": "1" * 64, "license": license_text}}
    with (patch.object(writer, "_archive_link", return_value=link),
          patch.object(resource_catalog, "archive_member", return_value=member),
          patch.object(resource_admission, "reserve", return_value=nullcontext())):
        return writer.materialize_resource(store, pid, "1" * 12, {"confirm": True})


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
        self.enterContext(patch.object(env_contract.owner_guard, "_state", None))
        storage.resolve_root()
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
        engine_process.run_command(["git", "init", "-q"], env=engine_process.build_env(), cwd=Path(path), timeout=10).check_returncode()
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
        # Índice legado. A criação normal já recusa o aninhamento.
        child = store.create_project("inside")
        folder = store.project_path(pid) / "inside"
        store.project_path(child["id"]).rename(folder)
        index = store._read_index()
        index["projects"][-1].update(folder=str(folder), location=str(folder))
        store._write_index(index)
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


def snapshot(folder, *, busy=False):
    files = {}
    for path in folder.rglob("*"):
        data = None
        if path.is_file():
            with path.open("rb") as stream:
                if busy and path.name == local_server.LOCK_NAME:
                    stream.seek(1)  # O Windows reserva o byte zero durante o claim.
                data = stream.read()
        files[path.relative_to(folder)] = data
    return files


def no_artifacts(folder):
    for path, data in snapshot(folder).items():
        assert_no_owner(str(path), "caminho persistido")
        if data is not None:
            assert_no_owner(data, "artefato")


@contextmanager
def message_box():
    box = Mock()
    user32 = SimpleNamespace(MessageBoxW=box)
    with (patch.object(sys, "platform", "win32"),
          patch.object(ctypes, "windll", SimpleNamespace(user32=user32), create=True)):
        yield box


def refused_entry(case, folder, entry, *, window=desktop, dirty=None, explicit=False, busy=False, process=False):
    """Observar a recusa antes da primeira reserva ou chamada com efeitos."""
    home = folder / "home"
    home.mkdir(exist_ok=True)
    default = home / "LiaStudioProjects"
    selected = folder / ("selected" if dirty else f"selected-{TOKEN}")
    selected.mkdir(exist_ok=True)
    (selected / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
    parent = synthetic_parent(home, selected)
    parent.update(dirty or {})
    args = {"R1": [], "R2": ["--ensure"], "R3": ["--coordinator"]}.get(entry, [])
    if explicit:
        args.extend(("--coordinator-root", str(selected)))
        parent.pop("LIA_PROJECTS_DIR")
    launched = Mock(return_value={"state": "ready"})
    with (local_server.claim(selected, ("127.0.0.1", 9999)) if busy else nullcontext()):
        before = snapshot(folder, busy=busy)
        with (fresh_process(parent), patch.object(sys, "argv", ["run.py", *args]),
              (nullcontext() if process else capture_logs()) as logs, message_box() as box,
              patch.object(window, "webview2_available", return_value=True),
              patch.dict(sys.modules, webview=Mock()),
              (nullcontext() if busy else patch.object(window, "run_window", launched)),
              patch.object(run, "ensure", launched), patch.object(engine_process, "configure_headless_errors"),
              patch.object(server, "ThreadingHTTPServer", side_effect=AssertionError("reserva antes da recusa"))):
            if entry == "R4":
                code = window.main()
            elif entry == "R5":
                if process:
                    server.run(port=0)  # Exceção sem captura deve resultar em saída não zero.
                    return 0
                with case.assertRaises(env_contract.ContractError) as refusal:
                    server.run(port=0)
                assert_no_owner(str(refusal.exception), "exceção do servidor")
                code = None  # A exceção propaga até o chamador de server.run.
            else:
                with patch.object(server, "run", launched):
                    code = run.main()
            if process:
                return code
            if code is not None:
                case.assertNotEqual(code, 0)
            case.assertFalse(launched.called)
            case.assertIsNone(env_contract.owner_guard.root)
            assert_no_owner(logs.getvalue(), "saída de inicialização")
            for call in box.call_args_list:
                assert_no_owner(call.args[1], "MessageBox")
        case.assertFalse(default.exists())
        case.assertTrue(snapshot(folder, busy=busy) == before, "arquivos alterados durante a recusa")
    return logs.getvalue()


def check_roots(case, folder, module):
    selected = folder / "selected"
    selected.mkdir(exist_ok=True)
    default = folder / "LiaStudioProjects"
    default.mkdir(exist_ok=True)
    other = "z" * 43
    (selected / local_server.OWNER_VERIFIER).write_bytes(local_server._digest_owner_token(other))
    (default / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
    parent = synthetic_parent(folder, selected)
    with fresh_process(parent):
        case.assertEqual(module.resolve_root(), selected)
        os.environ["LIA_PROJECTS_DIR"] = str(default)
        case.assertEqual(module.default_projects_dir(), selected)
        case.assertEqual(module.resolve_root(), selected)
        with case.assertRaises(env_contract.ContractError):
            module.resolve_root(default)
        for value in (TOKEN, other):
            with case.assertRaises(env_contract.ContractError):
                env_contract.env_for(Profile.AGENT, {"TEMP": value})
            case.assertFalse(value in env_contract.redact(value))
    with fresh_process(dict(parent, UNLISTED=TOKEN)), case.assertRaises(env_contract.ContractError):
        module.resolve_root()


def check_named(case, folder, module):
    parent = synthetic_parent(folder, folder)
    parent.update(LIA_OWNER_TOKEN=TOKEN, OWNER_CREDENTIAL=TOKEN, SOME_OWNER_BEARER_OLD=TOKEN)
    guard = module.OwnerGuard()
    with fresh_process(parent), patch.object(module, "owner_guard", guard):
        guard.arm(folder, [VERIFIER], os.environ, str(folder))
        check_environment(os.environ, "processo")
        check_environment(module.env_for(module.Profile.COORDINATOR, os.environ), "filho")


def check_text(case, folder, *, window=desktop, launcher=run):
    (folder / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
    message = f"prefix{TOKEN}suffix / {TOKEN}{TOKEN}"
    with fresh_process(synthetic_parent(folder, folder)), capture_logs() as logs, message_box() as box:
        storage.resolve_root()
        window._show_error(message)
        case.assertEqual(box.call_count, 1)
        assert_no_owner(box.call_args.args[1], "MessageBox")
        with (patch.object(sys, "argv", ["run.py"]),
              patch.object(server, "run", side_effect=StorageError(message))):
            case.assertNotEqual(launcher.main(), 0)
        with (patch.object(sys, "argv", ["run.py", "--ensure"]),
              patch.object(launcher, "ensure", side_effect=ValueError(message))):
            case.assertNotEqual(launcher.main(), 0)
        assert_no_owner(logs.getvalue(), "stdout e stderr")
    return logs.getvalue()


def check_receipt(case, folder, writer=assets):
    # LOCALAPPDATA fica em folder. A varredura final cobre a referência e os projetos.
    root = folder / "projects"
    root.mkdir()
    (root / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
    with fresh_process(synthetic_parent(folder, root)), capture_logs() as logs:
        store = Storage(storage.resolve_root())
        pid = store.create_project("fixture")["id"]
        record = stage_receipt(store, pid, folder, f"fixture-{TOKEN}", writer)
        assert_no_owner(json.dumps(record), "recibo retornado")
        case.assertTrue((Path(record["staged_path"]).parent / "receipt.json").is_file())
        line = godot_runs._log(f"prefix{TOKEN}suffix")
        assert_no_owner(line, "log da engine")
        store._atomic_write(folder / "engine.log", f"prefix{TOKEN}suffix")
        with case.assertRaises(StorageError):
            store._atomic_write(folder / "JOURNAL.md", TOKEN)
        assert_no_owner(logs.getvalue(), "logs")
        no_artifacts(folder)


class Unit(Fixture):
    def test_root_and_environment_refused_before_startup(self):
        for entry in ("R1", "R2", "R3", "R4", "R5"):
            with self.subTest(entry=entry):
                refused_entry(self, self.folder, entry)
                for dirty in ({"UNKNOWN": TOKEN}, {TOKEN: "alias"}, {"USERNAME": TOKEN}, {"TEMP": TOKEN}):
                    refused_entry(self, self.folder, entry, dirty=dirty)
        refused_entry(self, self.folder, "R3", explicit=True)
        refused_entry(self, self.folder, "R4", busy=True)

    def test_entry_exit_codes(self):
        home = self.root / "home"
        home.mkdir()
        selected = self.root / f"selected-{TOKEN}"
        selected.mkdir()
        (selected / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
        before = snapshot(self.root)
        for entry in ("R1", "R2", "R3", "R4", "R5"):
            with self.subTest(entry=entry):
                code, out, err = child("refuse-" + entry, self.root)
                assert_no_owner(out + err, "processo de inicialização")
                self.assertEqual(code, 1)
                self.assertNotIn("AssertionError", err)
                if entry == "R5":
                    self.assertIn("ContractError", err)
                self.assertTrue(snapshot(self.root) == before)
                self.assertFalse((home / "LiaStudioProjects").exists())

    def test_frozen_root_and_both_verifiers(self):
        check_roots(self, self.folder, storage)

    def test_named_owner_removed_without_refusal(self):
        check_named(self, self.folder, env_contract)

    def test_no_owner_in_output_receipt_logs_or_artifacts(self):
        check_text(self, self.folder)
        check_receipt(self, self.folder)

    def test_first_write_rejects_lifecycle_reference_inside_projects(self):
        before = snapshot(self.root)
        with (patch.dict(os.environ, LOCALAPPDATA=str(self.root)),
              self.assertRaisesRegex(StorageError, "fora da raiz de projetos")):
            Storage(self.root).create_project("fixture")
        self.assertEqual(snapshot(self.root), before)

    def test_error_presentation(self):
        self.assertIn("raiz configurada", refused_entry(self, self.folder, "R1"))
        self.assertIn("ambiente", refused_entry(self, self.folder, "R4", dirty={"TEMP": TOKEN}))
        self.assertIn("prefix[credencial]suffix", check_text(self, self.folder))

    def test_g8_launch_inventory(self):
        repo = sandbox.bench.REPO
        paths = {p.relative_to(repo).as_posix() for p in (repo / "app").rglob("*")
                 if p.suffix.lower() in {".py", ".pyw"}} | {"run.py", "desktop.py"}
        paths.update(UTILITY_CALLS)
        self.assertFalse((LAUNCHES.keys() | FACTORIES.keys()) - paths)
        self.assertEqual(sum(len(names.split()) for names in FACTORIES.values()), 37)
        reads = set()
        for path in sorted(paths):
            with self.subTest(path=path):
                reads.update(audit_launches(path, (repo / path).read_bytes()))
        self.assertEqual(reads - TEST_ONLY - PROCESS, READS_COORDINATOR)
        self.assertEqual(reads & TEST_ONLY, TEST_ONLY - {"LIA_TEST_UNREAL_ROOT"})
        self.assertEqual(reads & PROCESS, PROCESS)
        for source in ("import os; os.getenv(unknown)",
                       "def read(key):\n    from os import environ as e\n    return e.get(key)",
                       "def read(key):\n    import os as system\n    e = system.environ\n    return e[key]"):
            with self.assertRaisesRegex(AssertionError, "dinâmica"):
                audit_launches("fixture.py", source)
        with self.assertRaisesRegex(AssertionError, "classe"):
            audit_launches("fixture.py", "from os import environ; environ['NEW_SETTING']")

    def test_g8_child_env_rejects_inherited_and_explicit_keys(self):
        check_contract(self, env_contract)
        native = engine_process.windows_process_launch
        for receiver in (lambda: engine_process.start([], self.root, {}),
                         lambda: engine_process.run_command([], env={}, timeout=1),
                         lambda: native.create_suspended([], self.root, {}, job=1, window=0),
                         lambda: windows_appcontainer.Profile.create_suspended(
                             None, [], self.root, {}, stdin=1, stdout=2, stderr=3, job=4),
                         lambda: native._environment({})):
            with self.assertRaises(TypeError):
                receiver()
        git = env_contract.env_for(Profile.GIT, {"GIT_DIR": "unsafe"}, {"GIT_ALLOW_PROTOCOL": ""})
        self.assertEqual(git, {"GIT_ALLOW_PROTOCOL": ""})

    def test_normal_start_all_profiles_and_guard_at_receivers(self):
        parent = synthetic_parent(self.folder, self.root)
        seen = []

        class Intercepted(Exception):
            pass

        def receive(argv, cwd=None, env=None, **kwargs):
            assert_no_owner(json.dumps(argv), "argv")
            check_environment(env, "receptor")
            seen.append(env)
            raise Intercepted

        def launch(env, argument="fixture"):
            argv = [sys.executable, argument]
            if os.name == "nt" and env.profile is Profile.BUILD:
                build = unreal_build_execution.UnrealBuildExecution(
                    [*argv, "export"], self.folder / "plan.json", None, env=env,
                    profile=SimpleNamespace(create_suspended=receive), memory_limit_bytes=128 * 1024**2)
                build._run_stage("export", argv, self.folder, None)
            elif os.name == "nt" and env.profile in {Profile.OS_MIN, Profile.AGENT, Profile.COORDINATOR}:
                engine_process.start(argv, self.folder, env, handoff=env.profile is Profile.COORDINATOR)
            else:
                engine_process.run_command(argv, env=env, cwd=self.folder, timeout=1)

        with (fresh_process(parent), patch.object(subprocess, "Popen", receive),
              patch.object(engine_process.windows_process_launch, "create_suspended", receive)):
            storage.resolve_root()
            self.assertEqual(env_contract.owner_guard.verifiers(), frozenset())
            for profile, spec in env_contract.CONTRACT.items():
                with self.subTest(profile=profile):
                    changes = {key: "explicit-" + key for key in spec.overrides}
                    expected = {key: parent[key] for key in spec.inherit}
                    expected.update(changes)
                    env = env_contract.env_for(profile, os.environ, changes)
                    self.assertIs(env.profile, profile)
                    self.assertEqual(env, expected)
                    with self.assertRaises(Intercepted):
                        launch(env)
                    self.assertIs(seen[-1], env)
            self.assertEqual([env.profile for env in seen], list(Profile))
        (self.root / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
        with (fresh_process(parent), patch.object(subprocess, "Popen") as popen,
              patch.object(engine_process.windows_process_launch, "create_suspended") as native):
            storage.resolve_root()
            for profile in Profile:
                clean = env_contract.env_for(profile, os.environ)
                with self.assertRaises(env_contract.ContractError):
                    launch(clean, f"prefix{TOKEN}suffix")
                with (patch.dict(os.environ, USERNAME=TOKEN, TEMP=TOKEN),
                      self.assertRaises(env_contract.ContractError)):
                    launch(env_contract.env_for(profile, os.environ))
            native.assert_not_called()
            popen.assert_not_called()

    def test_g8_coordinator_root_without_host_environment(self):
        _, pid, _ = self.project()
        parent = synthetic_parent(self.folder, self.root)
        binary = Path(parent["GODOT_EXECUTABLE"])
        binary.parent.mkdir()
        binary.touch()
        binary.chmod(0o700)
        db = sqlite3.connect(parent["LIA_RESOURCE_CATALOG_DB"])
        try:
            db.executescript("""
                PRAGMA user_version=3;
                CREATE TABLE resources(id, name, kind, category, compatibility, availability,
                                       acquisition, license, rights_class, active);
                CREATE VIRTUAL TABLE resource_search USING fts5(name);
                INSERT INTO resources VALUES ('file:1','Paisagem','file','art','','local','unknown','','RESEARCH_ONLY',1);
                INSERT INTO resource_search(rowid, name) SELECT rowid, name FROM resources;
            """)
        finally:
            db.close()
        direct = startup(self, run, parent, self.root)
        self.assertEqual(direct, run.coordinator_environment(parent, 8118))
        self.assertEqual((direct["HOST"], direct["PORT"]), ("127.0.0.1", "8118"))
        self.assertEqual({key: direct[key] for key in READS_COORDINATOR},
                         {key: parent[key] for key in READS_COORDINATOR})
        self.assertFalse((TEST_ONLY | {"LIA_OTHER", "LIA_OWNER_TOKEN"}) & direct.keys())
        self.assertFalse(any(TOKEN in k or TOKEN in v for k, v in direct.items()))
        for native in ((False, True) if os.name == "nt" else (False,)):
            launched = capture(self, parent, self.root, native=native)
            self.assertEqual(launched, direct)
            block = engine_process.windows_process_launch._environment(launched)
            self.assertEqual(dict(line.split("=", 1) for line in block[:].split("\0") if line), direct)
            self.assertEqual(startup(self, run, launched, self.root), direct)
        inherited = env_contract.CONTRACT[Profile.COORDINATOR].inherit
        self.assertEqual(len(inherited), 45)
        rows = []

        def probe(address, headers=None):
            self.assertEqual({k: os.environ[k] for k in inherited}, {k: parent[k] for k in inherited})
            base = f"/api/projects/{pid}"
            status, context = call(address, path=base + "/context", headers=headers)
            self.assertEqual(status, 200, context)
            self.assertEqual(context["engine"]["candidates"], [{"path": str(binary), "source": "GODOT_EXECUTABLE"}])
            status, result = call(address, "POST", base + "/assets/resource-catalog/search", '{"text":"Paisagem"}',
                                  headers=headers)
            self.assertEqual(status, 200, result)
            self.assertEqual([r["resource_id"] for r in result["items"]], ["file:1"])
            rows.append(result["items"])

        with (patch.object(project_source, "repository", return_value=None), capture_logs() as logs,
              patch.object(server, "ROOT_DIR", self.folder),
              patch.object(runtime_owner.Runtime, "wait", lambda owner: probe(owner.httpd.server_address))):
            ensured = capture(self, parent, self.root, native=False, cli=True)
            self.assertEqual(ensured, direct)
            for environment in (ensured, direct, parent):
                with fresh_process(environment), patch.object(engine_process, "_shutting_down", False):
                    server.run(port=0, coordinator_only=environment is not parent)
            desktop_startup(parent, probe, verifier=None)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows, [rows[0]] * 4)
        assert_no_owner(logs.getvalue(), "partida normal")

    def test_g8_coordinator_root_requires_coordinator_and_absolute_path(self):
        for args in (["--stop", "--coordinator-root", str(self.root)],
                     ["--coordinator", "--coordinator-root", "relative"]):
            with (self.subTest(args=args), patch.object(sys, "argv", ["run.py", *args]),
                  patch.object(run, "resolve_root", side_effect=AssertionError("acesso à raiz")),
                  redirect_stderr(io.StringIO()) as err):
                with self.assertRaises(SystemExit) as failure:
                    run.main()
                self.assertEqual(failure.exception.code, 2)
                self.assertIn("caminho absoluto", err.getvalue())

    def test_g8_owner_scrub_at_receivers_and_persistence(self):
        store, pid, _ = self.project()
        parent = synthetic_parent(self.folder, self.root)
        parent.update(LIA_OWNER_TOKEN=TOKEN, OWNER_CREDENTIAL="obsolete")
        del parent["LIA_HIGIENE_RELATORIO"]
        (self.root / local_server.OWNER_VERIFIER).write_bytes(VERIFIER)
        tools = Path(parent["PATH"])
        tools.mkdir()
        (tools / "git.exe").touch()
        executable = tools / "fixture.exe"
        executable.touch()
        executable.chmod(0o700)

        class Intercepted(OSError):
            pass

        def probe(address=None, headers=None):
            captured = []

            def intercept(argv, cwd=None, env=None, **kwargs):
                captured.append((argv, env))
                raise Intercepted

            # O launcher nativo é interceptado antes de criar o processo.
            # Em POSIX, run também passa pelo Popen interceptado.
            with (patch.object(engine_process.windows_process_launch, "create_suspended", intercept),
                  patch.object(subprocess, "Popen", intercept),
                  patch.object(hygiene_report, "_hub_command", return_value=["fixture-hub"]),
                  patch.object(hygiene_report, "_cached", None)):
                if address:
                    for path in (f"/api/projects/{pid}/context", "/api/supervision/hygiene"):
                        status, payload = call(address, path=path, headers=headers)
                        self.assertEqual(status, 200)
                        assert_no_owner(json.dumps(payload), "resposta HTTP")
                else:
                    project_source.context(store, pid)
                    hygiene_report.get_report()
                with self.assertRaises(agent_cli.TransportError):
                    agent_cli.run_bounded([str(executable)], cwd=self.folder, overrides={})
                for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                    with self.assertRaises(Intercepted):
                        agent_accounts._capture([str(executable), "status"], self.folder,
                                                {key: str(self.folder / key)})
            self.assertEqual([env.profile for _, env in captured],
                             [Profile.GIT, Profile.HUB, Profile.AGENT, Profile.AGENT, Profile.AGENT])
            for argv, env in captured:
                check_environment(env, env.profile.name)
                assert_no_owner(json.dumps(argv), "argumentos")
                self.assertEqual(env["PATH"], parent["PATH"])
                self.assertEqual((env["TEMP"], env["USERNAME"]), (parent["TEMP"], parent["USERNAME"]))
            for (_, env), key in zip(captured[-2:], ("CODEX_HOME", "CLAUDE_CONFIG_DIR")):
                self.assertEqual(env[key], str(self.folder / key))

        with capture_logs() as logs:
            direct = startup(self, run, parent, self.root)
            environments = [direct, capture(self, parent, self.root, native=False),
                            capture(self, parent, self.root, native=False, cli=True)]
            if os.name == "nt":
                environments.append(capture(self, parent, self.root, native=True))
            for env in environments:
                check_environment(env, "coordenador")
                with patch.dict(os.environ, env, clear=True):
                    probe()
            with (fresh_process(parent), patch.object(server, "ROOT_DIR", self.folder),
                  patch.object(engine_process, "_shutting_down", False),
                  patch.object(runtime_owner.Runtime, "wait", lambda owner: probe(owner.httpd.server_address))):
                server.run(port=0, projects_dir=self.root)
                check_environment(os.environ, "servidor")

            def inspect_desktop(address, headers):
                status, denied = call(address, path="/api/supervision/hygiene")
                self.assertEqual(status, 403)
                assert_no_owner(json.dumps(denied), "recusa HTTP")
                probe(address, headers)
                receipt = stage_receipt(store, pid, self.folder)
                assert_no_owner(json.dumps(receipt), "recibo")
                self.assertFalse(receipt["reused"])
                self.assertEqual(Path(receipt["staged_path"]).read_bytes(), b"<svg/>")

            # O desktop consulta o Git antes de abrir a janela. Exercitar a
            # construção real do ambiente sem lançar Git com o pai sintético.
            build = self.folder / "build"
            (build / ".git").mkdir(parents=True)
            queries = []
            run_command = engine_process.run_command

            def revision_git(argv, **kwargs):
                if argv[:6] != ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(build)]:
                    return run_command(argv, **kwargs)
                env = kwargs["env"]
                self.assertIs(env.profile, Profile.GIT)
                check_environment(env, "Git da revisão")
                self.assertEqual(env["PATH"], parent["PATH"])
                assert_no_owner(json.dumps(argv), "argumentos da revisão")
                queries.append(argv[6:])
                return subprocess.CompletedProcess(argv, 0, stdout=b"a" * 40 if argv[6] == "rev-parse" else b"")

            with (patch.object(server, "ROOT_DIR", build),
                  patch.object(engine_process, "run_command", revision_git)):
                observed = desktop_startup(parent, inspect_desktop)
            self.assertEqual(queries, [["rev-parse", "HEAD"], ["status", "--porcelain", "--untracked-files=no"]])
            check_environment(observed, "desktop")
            self.assertEqual({k: observed[k] for k in direct}, direct)
        assert_no_owner(logs.getvalue(), "logs")
        self.assertTrue(logs.getvalue())
        files = set()
        for path in self.folder.rglob("*"):
            assert_no_owner(str(path.relative_to(self.folder)), "caminho persistido")
            if path.is_file():
                files.add(path.name)
                assert_no_owner(path.read_bytes(), "arquivo persistido")
        self.assertTrue({"receipt.json", "fixture.svg", "lia_index.json", local_server.LOCK_NAME} <= files)

    def test_attach_reconciles_before_preparation(self):
        from app.lia.kernel import KernelError

        store, pid, path = self.project()
        registry = store.kernel.registry
        hooks = fakes.Hooks()
        hooks.actions["P1"] = Mock(side_effect=OSError("queda"))
        with patch.object(registry, "hook", hooks), self.assertRaisesRegex(KernelError, "commit_unknown"):
            store.archive_project(pid)
        self.assertFalse(store.get_entry(pid)["archived"])
        self.assertIn("transition", json.loads(registry.path.read_bytes())["projects"][pid])

        observed = []
        def observe(phase):
            observed.append((phase, local_server.active(self.root)[0], store.stage_lock.held_by_me()))

        with (patch.object(registry, "hook", observe),
              patch.object(windows_unattended, "preparation") as preparation):
            code, _, err = self.prepare(path)
        self.assertEqual(code, 1)
        self.assertEqual(observed, [(point, True, True) for point in ("P2", "P3", "P4")])
        self.assertTrue(store.get_entry(pid)["archived"])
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


def load_mutant(path, source):
    module = ModuleType("app.lia.mutant")
    module.__file__ = str(sandbox.bench.REPO / path)
    module.__package__ = "app" if path == "app/server.py" else "app.lia"
    with patch.object(sys, "path", sys.path.copy()):
        exec(compile(source, path, "exec"), vars(module))
    return module


def detect_g8(name):
    case = unittest.TestCase()
    path, source = c1_mutants.mutate(name)
    caller = c1_mutants.mutate(name, c1_mutants.CALLERS) if name in c1_mutants.CALLERS else None
    if name in {"M13", "M21"}:
        raise AssertionError("B19 exige o ensaio de fechamento")
    if path not in {c1_mutants.ENV, c1_mutants.STORAGE, "desktop.py", "app/lia/assets.py"} and name not in {"L9", "S2"}:
        for target in ([(path, source), caller] if caller else [(path, source)]):
            try:
                audit_launches(*target)
            except AssertionError:
                continue
            return 0
        return 4

    module = load_mutant(path, source)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        parent = synthetic_parent(root, root)
        if caller:  # V7 precisa comprovar que o chamador realmente introduz o override.
            module.owner_guard.arm(root, [], {}, "")
            launcher = load_mutant(*caller)
            launcher.env_for, launcher.Profile = module.env_for, module.Profile
            try:
                escaped = launcher.coordinator_environment(parent, 8118)
            except module.ContractError:
                return 0
            return 4 if "LIA_X" in escaped else 0
        try:
            if name == "N1":
                check_named(case, root, module)
            elif name == "U1":
                check_matrix(case, module)
            elif path == c1_mutants.ENV:
                module.owner_guard.arm(root, [], {}, "")
                check_contract(case, module)
            elif name in {"R6", "R7"}:
                check_roots(case, root, module)
            elif path == c1_mutants.STORAGE:
                entry = "R3" if name == "V16" else name
                target = {"R4": desktop, "R5": server}.get(entry, run)
                with patch.object(target, "resolve_root", module.resolve_root):
                    refused_entry(case, root, entry, explicit=name == "V16")
            elif name == "V14":
                refused_entry(case, root, "R4", window=module, dirty={"TEMP": TOKEN})
            elif name == "L9":
                observed = startup(case, module, parent, root)
                case.assertEqual(observed, run.coordinator_environment(parent, 8118))
            elif name == "S1":
                check_text(case, root, window=module)
            elif name == "S2":
                check_text(case, root, launcher=module)
            elif name == "S3":
                check_receipt(case, root, module)
        except AssertionError as exc:
            if name == "S3" and str(exc) != "credencial sintetica em recibo retornado":
                raise
            return 4
    return 0


class NegativeControls(Fixture):
    def test_g8_mutants(self):
        self.assertEqual(INVENTORY_VERSION, 5)
        self.assertEqual(c1_mutants.VERSION, INVENTORY_VERSION)
        self.assertEqual(set(c1_mutants.CORPUS), {"M13", "M21"} | G8)
        for mutant in sorted(G8):
            with self.subTest(mutant=mutant):
                code, out, err = child(mutant, self.root)
                self.assertEqual(code, 4, out + err)
                print(mutant, "RED", code, flush=True)
        for name in c1_mutants.SCANNER:
            with self.subTest(scanner=name), self.assertRaisesRegex(AssertionError, "^inventário|^ambiente"):
                audit_launches(*c1_mutants.mutate(name, c1_mutants.SCANNER))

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
                print(mutant, "RED", code, *events, flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        if sys.argv[2].startswith("refuse-"):
            raise SystemExit(refused_entry(unittest.TestCase(), storage.default_projects_dir(),
                                           sys.argv[2].removeprefix("refuse-"), process=True))
        raise SystemExit(detect_g8(sys.argv[2]))
    unittest.main()
