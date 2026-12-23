"""C2 / CA-2. Executar por verify_alpha.check com tests/p05/test_locks.py.

A §5.13 numera as travas. Aqui usamos seus nomes reais no observador C0.
O grafo é cumulativo por cenário. A pilha identifica a instância e a thread
nos pontos de escrita, inclusive quando já existe uma aresta válida.
"""
from p05 import sandbox

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import faulthandler
import inspect
import os
from pathlib import Path
import random
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from p05 import fakes, lockdep
from app.lia import agent_accounts as accounts, engine_process, headless, local_server
from app.lia import godot, storage, windows_appcontainer, worker_engine
from app.lia.env_contract import Profile, env_for, require_child_env

SEED = 20261218
ITERATIONS = 1000
PAIRS = 4
WATCHDOG = 30
PROGRESS_LIMIT = 5
STAGE = "storage.stage_lock"
ACCOUNT = "agent_accounts._LOCK"
REFRESH = "headless.refresh_lock"
WAITER = "engine_process._wait_lock"


def held():
    # A C0 publica o grafo por nome e mantém a pilha por thread.
    return getattr(lockdep._local, "held", ())


def project():
    store = storage.Storage(Path(os.environ["LIA_PROJECTS_DIR"]) / uuid.uuid4().hex)
    pid = store.create_project("B20")["id"]
    return store, pid


class CallbackTests(unittest.TestCase):
    """B20b. Só o processo, os pré-requisitos da engine e a autorização inicial são simulados."""

    def setUp(self):
        self.store, self.pid = project()
        self.workspace = self.store.project_path(self.pid)
        self.clock = fakes.Clock()
        self.enterContext(patch.object(headless, "monotonic", self.clock))
        # A geração sintética corresponde à da autorização na raiz descartável.
        self.enterContext(patch.object(headless, "_owner_generation", return_value=None))
        runtime = headless.runtime
        scope = dict(agents=["codex"], account_ids=[], engine_actions=["build"], write_roots=["src"])
        grant, _ = headless._write_development_grant(
            self.store, self.pid, scope, self.workspace, runtime._load_config(self.store, self.pid), None)
        self.grant = grant
        policy = dict(unreal_contained=True, authority_id=grant["id"], engine_actions=["build"], base_commit="0" * 40)
        self.record = dict(id="1" * 12, mode="edit", workspace=str(self.workspace), cwd=str(self.workspace),
                           agent="codex", finished_at="fixture", execution_policy=policy)
        self.enterContext(patch.object(headless.project_source, "source_of",
                                       return_value=({}, None, "unreal", self.workspace)))
        self.enterContext(patch.object(runtime, "get_run", return_value=self.record))
        self.enterContext(patch.object(headless, "_approved_workspace", return_value=(None, None, self.workspace)))
        self.authority = self.enterContext(patch.object(headless, "_grant", return_value=grant))
        lockdep.reset()

    def validate(self):
        return headless.validate_edit(self.store, self.pid, self.record["id"],
                                      dict(action="build", target="FixtureEditor", confirm=True))

    def check_reviewed_build(self):
        # _ReviewedBuild._start chama o callback de validate_edit já com L1.
        # Interromper na segunda autorização, antes de descobrir qualquer engine.
        class StopBuild(Exception):
            pass

        self.authority.side_effect = [self.grant, StopBuild]
        with (patch.object(worker_engine, "discover_prepared_inputs", return_value=object()),
              patch.object(headless, "approval_status", wraps=headless.approval_status) as status,
              self.assertRaises(StopBuild)):
            self.validate()
        status.assert_called_once_with(self.store, self.pid, self.grant["id"])
        self.assertFalse(held())
        ordered_edges()

    def test_b20b_reviewed_build_does_not_invert_refresh(self):
        self.check_reviewed_build()

    def test_b20b_rejects_reverse_edge_from_worker(self):
        with (mutant(headless, "validate_edit", "if owns_stage():", "if False:"),
              self.assertRaisesRegex(LockViolation, "inversão .*storage.stage_lock.*headless.refresh_lock")):
            self.check_reviewed_build()

    def test_b20b_refresh_releases_on_error_and_caches_revocation(self):
        checks = []
        locks = []

        def status(*args):
            checks.append(self.clock())
            locks[:] = held()
            if len(checks) == 1:
                raise WriteFailed
            return dict(state="revoked")

        def build(*args):
            cancelled = args[-1]
            with self.assertRaises(WriteFailed):
                cancelled()
            self.assertEqual([lock.name for lock in locks], [REFRESH, STAGE])
            self.assertTrue(free_on_another_thread(*locks))
            self.assertTrue(cancelled())
            self.clock.advance(2)
            self.assertTrue(cancelled())

        with (patch.object(headless, "approval_status", status),
              patch.object(worker_engine, "build_reviewed_checkpoint", build)):
            self.validate()
        self.assertEqual(checks, [0, 0])
        self.assertEqual(ordered_edges(), {(REFRESH, STAGE)})
        self.assertFalse(held())

    def test_b20b_tick_waits_for_stage_then_progresses(self):
        # Usar o wait e o tick de produção. O processo não tem handles do SO,
        # Job, pipes ou engine. O primeiro poll dispara o tick e o segundo sai.
        waiter = engine_process.EngineProcess(object(), 0, None, None, None)
        api = Mock(WAIT_TIMEOUT=258, WAIT_OBJECT_0=0)
        api.WaitForSingleObject.side_effect = [258, 0, 0]
        api.GetExitCodeProcess.return_value = 0
        waiting = threading.Event()
        attempted = []
        acquire = self.store.stage_lock.acquire

        def at_stage(*args, **kwargs):
            attempted.append(tuple(lock.name for lock in held()))
            waiting.set()
            return acquire(*args, **kwargs)

        def command(argv, *, env, on_windows_tick, **kwargs):
            self.assertIs(require_child_env(env).profile, Profile.TOOL)
            # A checagem síncrona de _workspace_acl acabou. Forçar nova leitura
            # no tick e descartar as arestas da checagem anterior.
            self.clock.advance(2)
            lockdep.reset()
            with ThreadPoolExecutor(1) as pool:
                with self.store.stage_lock, patch.object(self.store.stage_lock, "acquire", at_stage):
                    pending = pool.submit(waiter.wait, PROGRESS_LIMIT, on_tick=on_windows_tick)
                    self.assertTrue(waiting.wait(PROGRESS_LIMIT))
                    self.assertEqual(attempted, [(WAITER, REFRESH)])
                    self.assertFalse(pending.done())
                    self.assertNotIn((REFRESH, STAGE), lockdep.edges())
                # O controlador solta L1 antes de aguardar o resultado do waiter.
                self.assertFalse(held())
                self.assertEqual(pending.result(PROGRESS_LIMIT)["exit_code"], 0)
            return Mock(returncode=0)

        def build(*args):
            windows_appcontainer._workspace_acl(self.workspace, "/grant:r", "fixture", entries=1,
                                                is_cancelled=args[-1])

        def system_directory(buffer, size):
            buffer.value = str(self.workspace)
            return len(buffer.value)

        with (patch.object(worker_engine, "build_reviewed_checkpoint", build),
              patch.object(windows_appcontainer, "_api") as win,
              patch.object(godot, "_executable", Path),
              patch.object(engine_process, "_winapi", api, create=True),
              patch.object(engine_process, "run_command", command),
              patch.object(headless, "approval_status", wraps=headless.approval_status) as status):
            win.return_value.system_directory.side_effect = system_directory
            self.validate()
        self.assertEqual(status.call_count, 2)
        self.assertTrue(TICK <= ordered_edges())
        self.assertFalse(waiter._wait_lock.locked())
        self.assertFalse(held())


class AccountUnitTests(unittest.TestCase):
    def test_login_rotation_after_logout(self):
        fixture, _ = project()

        class Previous(type(Path())):
            """Permite simular a remoção pela CLI mesmo com a pasta protegida no Windows."""

        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                aid, profile = "1" * 32, "2" * 32
                row = dict(agent="codex", profile=profile, name="fixture", identity=None,
                           enabled=True, default=False, subscription_only=True)
                store = Mock(projects_dir=fixture.projects_dir, stage_lock=threading.RLock())
                store.read_structured_global.side_effect = lambda _: {"accounts": {aid: row.copy()}}
                previous = Previous(fixture.projects_dir / profile)
                previous.mkdir(exist_ok=True)
                previous.is_dir = Mock(return_value=True)

                def profile_path(storage, value, *, create=False, row=None):
                    path = previous if value == profile else storage.projects_dir / value
                    if create:
                        path.mkdir()
                    return path

                def login(key, agent, action, cmd, cwd, overrides):
                    self.assertEqual(key, accounts._key(store, aid))
                    self.assertEqual((agent, action, cmd[-1]), ("codex", "login", "login"))
                    self.assertNotEqual(cwd, previous)
                    self.assertEqual(overrides, {"CODEX_HOME": str(cwd)})
                    self.assertTrue(accounts.profile_lock.busy(previous))
                    self.assertTrue(accounts.profile_lock.busy(cwd))

                def logout(cmd, cwd, overrides):
                    self.assertEqual(cmd[-1], "logout")
                    self.assertIs(cwd, previous)
                    self.assertTrue(accounts.profile_lock.busy(previous))
                    self.assertEqual(overrides, {"CODEX_HOME": str(previous)})
                    previous.is_dir.return_value = False
                    if replaced:
                        row["profile"] = "3" * 32
                    return Mock(returncode=0)

                with (patch.object(accounts, "find_executable", return_value="codex.exe"),
                      patch.object(accounts, "profile_path", side_effect=profile_path),
                      patch.object(accounts, "_capture", side_effect=logout) as capture,
                      patch.object(accounts, "_launch_console", side_effect=login) as launch,
                      patch.object(accounts, "_SIGN_INS", set())):
                    args = (store, aid, "login", {"confirm": True}, {})
                    if replaced:
                        with self.assertRaisesRegex(accounts.StorageError, "perfil da conta mudou"):
                            accounts.operate(*args)
                        store.write_structured_global.assert_not_called()
                        launch.assert_not_called()
                    else:
                        accounts.operate(*args)
                        store.write_structured_global.assert_called_once()
                        saved = store.write_structured_global.call_args.args[1]["accounts"][aid]
                        self.assertNotEqual(saved["profile"], profile)
                        launch.assert_called_once()
                        new_profile = fixture.projects_dir / saved["profile"]
                        self.assertEqual(launch.call_args.args[4], new_profile)
                        self.assertFalse(accounts.profile_lock.busy(new_profile))
                    capture.assert_called_once()
                    previous.is_dir.assert_called_once()
                    self.assertNotIn(accounts._key(store, aid), accounts._IN_USE)
                    self.assertNotIn(accounts._key(store, aid), accounts._RESERVATIONS)
                    self.assertFalse(accounts.profile_lock.busy(previous))

    def test_m12_rejects_unrelated_failures(self):
        reader = (b"\nThread 0x1\n  File l in acquire\n  File l in __enter__"
                  b"\n  File a in policy_accounts\n  File h in development_policy")
        writer = (b"\nThread 0x2\n  File l in acquire\n  File s in acquire\n  File t in stage_attempt"
                  b"\n  File s in __enter__\n  File a in _load\n  File a in create")
        trace = TIMEOUT + reader + writer
        self.assertTrue(create_deadlock(Mock(returncode=1, stdout=BARRIER, stderr=trace)))
        for status, output, error in ((1, b"", b"setup failed"), (1, BARRIER, b"failure after rendezvous"),
                                      (1, BARRIER, TIMEOUT + reader), (1, BARRIER, TIMEOUT + writer),
                                      (1, BARRIER, trace.replace(b"in create", b"in update")),
                                      (1, BARRIER, trace.replace(b"in _load", b"in read_structured_global\n  File a in _load")),
                                      (1, BARRIER, trace.replace(b"in acquire", b"in sleep")),
                                      (1, BARRIER, TIMEOUT),
                                      (1, BARRIER, reader + writer), (1, b"", trace), (2, BARRIER, trace)):
            with self.subTest(status=status, output=output, error=error):
                self.assertFalse(create_deadlock(Mock(returncode=status, stdout=output, stderr=error)))


@contextmanager
def mutant(module, name, old, new):
    """Alterar só a função no processo descartável. Âncora ambígua invalida a prova."""
    original = getattr(module, name)
    lines, number = inspect.getsourcelines(original)
    source = "\n" * (number - 1) + "".join(lines)
    if source.count(old) != 1 or old == new:
        raise AssertionError(f"âncora do mutante divergente em {name}")
    namespace = {}
    exec(compile(source.replace(old, new), module.__file__, "exec"), vars(module), namespace)
    with patch.object(module, name, namespace[name]):
        yield


PAIR = "with storage.stage_lock, _LOCK:"


class ConsoleIntercepted(Exception):
    pass


class LockViolation(AssertionError):
    pass


# Guardas breves da tabela de Storage e de _PENDING. O JSON das contas, por
# sua vez, requer E/S sob L1 e _LOCK para manter a atualização atômica.
GUARDS = (storage._LOCK_GUARD, headless._LOCK)

# §5.13: 6 → 7, exceção 24 → 3 → 6 e folhas do EngineProcess.
# A C0 registra também os pares transitivos da pilha.
TICK = {(WAITER, REFRESH), (REFRESH, STAGE), (WAITER, STAGE)}
JOB = "engine_process._job_lock"
JOBS = "engine_process._jobs_lock"
ALLOWED = TICK | {
    (STAGE, ACCOUNT), (WAITER, JOB), (WAITER, JOBS), (JOB, JOBS),
    (WAITER, "engine_process._capture_lock"), (WAITER, "engine_process._stdin_lock"),
}


def ordered_edges():
    edges = lockdep.edges()
    if edges - ALLOWED:
        raise LockViolation(f"inversão {sorted(edges - ALLOWED)}")
    return edges


IO = {"open", "read", "readinto", "readline", "write", "flush", "fsync", "stat", "lstat",
      "scandir", "listdir", "replace", "rename", "unlink", "remove", "mkdir", "send", "recv"}
WAIT = {threading.Event.wait.__code__, threading.Condition.wait.__code__, threading.Thread.join.__code__,
        engine_process.EngineProcess.wait.__code__, engine_process.run_command.__code__,
        accounts._capture.__code__, accounts.probe.__code__, accounts._launch_console.__code__}


@contextmanager
def observe(store=None, *, declaration=False):
    """Uma operação por grafo. Registrar violações mesmo quando a aplicação captura erros."""
    if held():
        raise AssertionError("trava herdada de outra prova")
    lockdep.reset()
    acquired, writes, errors = set(), [], []
    boundaries = {fn.__code__: fn.__name__ for fn in (
        accounts._save, storage.Storage.write_structured_global,
        storage.Storage._write_json, storage.Storage._atomic_write)}

    def record(frame, event, arg):
        if event not in ("call", "c_call", "return"):
            return
        stack = held()
        if not stack and not (event == "call" and frame.f_code in boundaries):
            return
        if event == "return":
            if frame.f_code is lockdep.ObservedLock.acquire.__code__ and arg:
                acquired.add(stack[-1])
            return
        short = any(lock in GUARDS for lock in stack)
        if event == "c_call":
            if arg is time.sleep or (short and arg.__name__ == "acquire"):
                errors.append("espera")
            elif short and arg.__name__ in IO and (arg.__module__ in {"nt", "posix", "io", "_io"}
                    or type(arg.__self__).__module__ in {"_io", "_socket", "socket"}):
                errors.append("E/S")
        elif frame.f_code in WAIT:
            errors.append("espera")
        elif store is not None and frame.f_code in boundaries:
            name = boundaries[frame.f_code]
            sidecar = name == "_atomic_write" and frame.f_locals["path"].name == accounts.DECLARATIONS
            writes.append("declaration" if sidecar else name)
            # _write_json adquire L1 outra vez para gravar o arquivo e o backup.
            expected = (store.stage_lock, accounts._LOCK)
            if name == "_atomic_write" and not sidecar:
                expected += (store.stage_lock,)
            if stack != expected:
                errors.append("proteção " + name)

    previous = sys.getprofile()
    try:
        sys.setprofile(record)
        yield acquired
    finally:
        sys.setprofile(previous)
    if held():
        raise LockViolation("não liberada")
    edges = ordered_edges()
    if errors:
        raise LockViolation(errors[0])
    if store is not None:
        expected = ["_save", "write_structured_global", "_write_json", "_atomic_write", "_atomic_write"]
        if declaration:
            expected.append("declaration")
        if writes != expected:
            raise LockViolation("sequência de escrita")
        if edges != {(STAGE, ACCOUNT)}:
            raise LockViolation("aresta ausente")


def free_on_another_thread(*locks):
    def probe(lock):
        if not lock.acquire(blocking=False):
            return False
        lock.release()
        return True

    with ThreadPoolExecutor(1) as pool:
        return all(pool.map(probe, locks))


# Corpus C2 v1. As três seções de operate têm âncoras distintas. Exigir a
# falha específica no caminho exercitado impede aprovar um mutante não atingido.
LOAD = PAIR + "\n                data = _load(storage)\n                "
ROW = LOAD + "row = _row(data, account_id)\n                "
WRITERS = {
    "create": ("create", PAIR),
    "update": ("update", PAIR),
    "login": ("operate", ROW + "if row"),
    "logout": ("operate", ROW + "row.update"),
    "remove": ("operate", LOAD + "del data"),
    "identity": ("_remember_identity", PAIR),
}


class WriteFailed(OSError):
    pass


def check_write(test, action, *, failure=False, change=None):
    store, _ = project()
    account = accounts.create(store, {"agent": "codex", "name": "original"})["id"]
    options = dict(name="alterada", enabled=True, default=False, subscription_only=True)
    accounts._remember_identity(store, account, {"state": "connected", "_identity": "1" * 64})
    before = accounts._load(store)["accounts"]
    path = store.projects_dir / accounts.NAME
    previous = path.read_bytes()
    candidates = {"codex": str(sandbox.ROOT / "bin" / "codex.exe")}

    def write():
        if action == "create":
            accounts.create(store, {"agent": "codex", "name": "nova"})
        elif action == "update":
            accounts.update(store, account, options)
        elif action == "identity":
            accounts._remember_identity(store, account, {"state": "disconnected"})
        elif action in ("check_execution", "confirm_identity"):
            result = getattr(accounts, action)(store, account, before[account], candidates["codex"])
            test.assertTrue(result)
        else:
            accounts.operate(store, account, action, {"confirm": True}, candidates)

    replace = os.replace

    def fail_replace(src, dst):
        if Path(dst) == path:
            raise WriteFailed
        return replace(src, dst)

    def intercept_console(*args):
        if held():
            raise LockViolation("console sob trava")
        raise ConsoleIntercepted

    # Injetar a falha na troca do principal, já na reentrada de _write_json.
    fault = patch.object(os, "replace", fail_replace) if failure else nullcontext()
    with (change or nullcontext(), fault, patch.object(accounts, "_native", side_effect=intercept_console) as console,
          observe(store, declaration=action == "update" and not failure)):
        if failure and WRITERS[action][0] == "operate":
            with test.assertRaises(storage.StorageError) as caught:
                write()
            test.assertIsInstance(caught.exception.__cause__, WriteFailed)
        elif failure:
            with test.assertRaises(WriteFailed):
                write()
        elif action == "login":
            with test.assertRaises(ConsoleIntercepted):
                write()
        else:
            write()
    test.assertEqual(console.call_count, int(action == "login" and not failure))
    test.assertTrue(free_on_another_thread(store.stage_lock, accounts._LOCK))
    test.assertNotIn(accounts._key(store, account), accounts._IN_USE)
    test.assertNotIn("codex", accounts._SIGN_INS)
    after = accounts._load(store)["accounts"]
    if failure:
        test.assertEqual(path.read_bytes(), previous)
    elif action == "create":
        test.assertEqual({row["name"] for row in after.values()}, {"original", "nova"})
    elif action == "update":
        test.assertEqual(after[account]["name"], "alterada")
    elif action == "remove":
        test.assertEqual(after, {})
    elif action in ("login", "logout"):
        test.assertIsNone(after[account]["identity"])
        test.assertNotIn("last_verification", after[account])
        if action == "logout":
            test.assertNotEqual(after[account]["profile"], before[account]["profile"])
    else:
        test.assertEqual(after[account]["last_verification"]["state"],
                         "disconnected" if action == "identity" else "limited" if action == "status" else "connected")


class AccountIntegrationTests(unittest.TestCase):
    def test_global_read_preserves_outer_locks(self):
        store, _ = project()
        with store.stage_lock, accounts._LOCK:
            accounts._load(store)
            self.assertEqual(held(), (store.stage_lock, accounts._LOCK))
        self.assertFalse(held())

    def test_b20b_each_writer(self):
        for action in WRITERS:
            with self.subTest(action=action):
                check_write(self, action)

    def test_b20b_release_after_failure(self):
        for action in WRITERS:
            with self.subTest(action=action):
                check_write(self, action, failure=True)

    def test_b20b_short_guards(self):
        store, pid = project()
        key = (str(store.projects_dir), pid)
        with observe() as acquired:
            other = storage.Storage(store.projects_dir)
            with self.assertRaises(WriteFailed), headless._submission(key):
                raise WriteFailed
        self.assertIs(other.stage_lock, store.stage_lock)
        self.assertEqual(acquired, set(GUARDS))
        self.assertNotIn(key, headless._PENDING)
        self.assertTrue(free_on_another_thread(*GUARDS))


class ProbeUnitTests(unittest.TestCase):
    def test_b20b_indirect_writers(self):
        for action in ("status", "check_execution", "confirm_identity"):
            def probe(*args):
                self.assertFalse(held())
                return dict(state="limited" if action == "status" else "connected",
                            _identity="1" * 64, limits=[{}])

            with self.subTest(action=action), patch.object(accounts, "probe", probe):
                check_write(self, action)


class MutationTests(unittest.TestCase):
    def test_b20b_order_and_omissions(self):
        for action, (name, anchor) in WRITERS.items():
            for replacement, reason in (
                ("with _LOCK, storage.stage_lock:", "inversão"),
                ("with _LOCK:", "inversão"),
                ("with storage.stage_lock:", "proteção _save"),
            ):
                with self.subTest(action=action, mutation=replacement):
                    change = mutant(accounts, name, anchor, anchor.replace(PAIR, replacement))
                    with self.assertRaisesRegex(LockViolation, f"^{reason}"):
                        check_write(self, action, change=change)

    def test_b20b_unreleased_on_exception(self):
        for lock in ("_LOCK", "storage.stage_lock"):
            save = "_save(storage, data)"
            leak = f"try:\n            {save}\n        except OSError:\n            {lock}.acquire()\n            raise"
            with self.subTest(lock=lock):
                try:
                    with self.assertRaisesRegex(LockViolation, "^não liberada$"):
                        check_write(self, "create", failure=True, change=mutant(accounts, "create", save, leak))
                    self.assertEqual(len(held()), 1)
                    self.assertFalse(free_on_another_thread(*held()))
                finally:
                    for remaining in reversed(held()):
                        remaining.release()

    def test_b20b_good_edge_does_not_mask_missing_lock(self):
        replacement = PAIR + "\n        pass\n    with storage.stage_lock:"
        with self.assertRaisesRegex(LockViolation, "^proteção _save$"):
            check_write(self, "create", change=mutant(accounts, "create", PAIR, replacement))

    def test_b20b_indirect_alias(self):
        call = "_remember_identity(storage, account_id, status, enroll=False)"
        wrapped = "with globals()['_LOCK']:\n        " + call
        change = mutant(accounts, "confirm_identity", call, wrapped)
        status = dict(state="connected", _identity="1" * 64)
        with patch.object(accounts, "probe", return_value=status), self.assertRaisesRegex(LockViolation, "^inversão"):
            check_write(self, "confirm_identity", change=change)

    def test_b20b_rejects_missing_save(self):
        change = mutant(accounts, "create", "_save(storage, data)", "storage.write_structured_global(NAME, data)")
        with self.assertRaisesRegex(LockViolation, "^sequência de escrita$"):
            check_write(self, "create", change=change)

    def test_b20b_console_under_lock(self):
        line = "process = _native(argv, cwd, env)"
        change = mutant(accounts, "_launch_console", line, "with _LOCK:\n        " + line)
        with self.assertRaisesRegex(LockViolation, "^console sob trava$"):
            check_write(self, "login", change=change)

    def test_b20b_wait_in_writer(self):
        # Variante local de M4. A transição B5 pertence à C3b/C5a.
        change = mutant(accounts, "create", PAIR,
                        "with storage.stage_lock:\n        threading.Event().wait(.001)\n    " + PAIR)
        with self.assertRaisesRegex(LockViolation, "^espera$"):
            check_write(self, "create", change=change)

    def test_b20b_short_guard_io_and_wait(self):
        store, pid = project()
        key = (str(store.project_path(pid)), pid)
        for injected, reason in (
                ("threading.Event().wait(.001)", "espera"),
                ("__import__('time').sleep(.001)", "espera"),
                ("Path(key[0]).stat()", "E/S"),
                ("(Path(key[0]) / 'fixture').write_bytes(b'x')", "E/S")):
            line = "_PENDING.add(key)"
            change = mutant(headless, "_submission", line, injected + "\n        " + line)
            with (self.subTest(injected=injected), change,
                  self.assertRaisesRegex(LockViolation, f"^{reason}$"), observe(), headless._submission(key)):
                pass


BARRIER = b"B20 create: policy_accounts(L1) and _load(_LOCK) rendezvous"
TIMEOUT = f"Timeout (0:00:{WATCHDOG})!".encode()


def create_deadlock(result):
    """Require the actual watchdog exit, rendezvous and both blocked stacks."""
    if result.returncode != 1 or result.stdout.strip() != BARRIER or not result.stderr.startswith(TIMEOUT):
        return False
    stacks = [[line.rsplit(b" in ", 1)[1] for line in block.splitlines() if b" in " in line]
              for block in result.stderr.split(b"Thread ")[1:]]
    # A C0 observa as duas esperas. Desde e7f7332, _load pede L1 antes
    # de chegar a read_structured_global. Só o mutante já detém _LOCK aqui.
    reader = [b"acquire", b"__enter__", b"policy_accounts", b"development_policy"]
    writer = [b"acquire", b"acquire", b"stage_attempt", b"__enter__", b"_load", b"create"]
    return all(any(stack[:len(prefix)] == prefix for stack in stacks) for prefix in (reader, writer))


def run_b20(*args):
    command = [*sandbox.bench.BOOT, "tests/p05/test_locks.py", "--worker", *args]
    return engine_process.run_command(command, cwd=sandbox.ROOT, env=env_for(Profile.TOOL, os.environ), timeout=180)


MISSING_ENV = rb"^TypeError: .*missing .*argument: 'env'$"
B20_MUTANTS = {
    "worker-git": ("run_b20", "Profile.TOOL", "Profile.GIT", rb"^AssertionError: .*B20 esperava TOOL$"),
    "git-tool": ("exercise", "Profile.GIT", "Profile.TOOL", rb"^AssertionError: .*B20 esperava GIT$"),
    "worker-no-env": ("run_b20", "env=env_for(Profile.TOOL, os.environ), ", "", MISSING_ENV),
    "git-no-env": ("exercise", "env=env_for(Profile.GIT, os.environ),", "", MISSING_ENV),
}


class BarrierTests(unittest.TestCase):
    def check_b20_profiles(self):
        # Interromper no receptor antes do spawn e da corrida. A bancada
        # pode emitir as mesmas chaves para TOOL e GIT. Preservar a assinatura.
        class Captured(Exception):
            pass

        with patch.object(engine_process, "run_command", autospec=True, side_effect=Captured) as command:
            for launch, expected in ((run_b20, Profile.TOOL), (lambda: exercise(False), Profile.GIT)):
                with self.assertRaises(Captured):
                    launch()
                env = require_child_env(command.call_args.kwargs["env"])
                self.assertIs(env.profile, expected, f"B20 esperava {expected.name}")

    def test_b20_policy_and_accounts(self):
        self.check_b20_profiles()
        for name, (_, _, _, reason) in B20_MUTANTS.items():
            with self.subTest(mutant=name):
                probe = run_b20("--env-mutant", name)
                self.assertEqual(probe.returncode, 1, probe.stderr)
                error = probe.stderr.strip().splitlines()[-1]
                self.assertRegex(error, reason)
                print(f"B20 {name} rc={probe.returncode} {error.decode()}", flush=True)
        result = run_b20()
        if create_deadlock(result):
            self.fail("B20 watchdog 30s: development_policy holds L1, create holds _LOCK")
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(result.stdout.strip(), b"B20 complete")

    def test_m12_watchdog(self):
        result = run_b20("--m12")
        self.assertTrue(create_deadlock(result),
                        f"M12 inconclusivo ({result.returncode}): {result.stderr.decode(errors='replace')}")


def exercise(invert):
    project = sandbox.ROOT / uuid.uuid4().hex
    project.mkdir()
    engine_process.run_command(["git", "init", "-q"], cwd=project, env=env_for(Profile.GIT, os.environ),
                               timeout=5).check_returncode()
    descriptor = project / "project.godot"
    descriptor.write_text("config_version=5\n", encoding="utf-8")
    exe = sandbox.ROOT / "bin" / "codex.exe"
    if invert:
        with mutant(accounts, "create", PAIR, "with _LOCK:"):
            race(descriptor, exe, 0, 1)
        raise AssertionError("M12 sobreviveu")
    lockdep.reset()
    # Force each site once in isolation (login is exclusive per agent).
    race(descriptor, exe, 0, 1)
    # Every preview runs real git discovery. Overlap the remaining 999
    # across stores, each with its own two threads and barrier.
    with ThreadPoolExecutor(max_workers=PAIRS) as pool:
        jobs = [pool.submit(race, descriptor, exe, i, len(range(i, ITERATIONS, PAIRS)))
                for i in range(1, PAIRS + 1)]
        for job in jobs:
            job.result()
    edges = ordered_edges()
    if (STAGE, ACCOUNT) not in edges:
        raise AssertionError(edges)
    print("B20 complete")


def race(descriptor, exe, pair, rounds):
    store, _ = project()
    (store.projects_dir / local_server.OWNER_VERIFIER).write_bytes(b"0" * 64)
    policy = {"path": str(descriptor), "accounts": ["B20"], "write_roots": ["src"], "engine_actions": []}
    options = {"name": "B20", "enabled": True, "default": False, "subscription_only": True}
    owner = accounts.create(store, {"agent": "codex", "name": "B20"})["id"]
    accounts._remember_identity(store, owner, {"state": "connected", "_identity": "1" * 64})
    accounts.update(store, owner, options)

    # A enters policy_accounts holding L1. B starts only then. Rendezvous
    # again immediately before B's first L1 acquisition. The mutant blocks
    # already in _load while holding _LOCK, since reads now validate under L1.
    barrier = threading.Barrier(2, timeout=PROGRESS_LIMIT)
    errors = []
    expected = {owner}
    actions = ["create"] * rounds
    if pair == 0:
        login_id = accounts.create(store, {"agent": "codex", "name": "login"})["id"]
        expected.add(login_id)
        actions.extend(["update", "identity", "logout", "remove", "login"])

    def policy_trace(frame, event, arg):
        if event == "call" and frame.f_code is accounts.policy_accounts.__code__:
            if held() != (store.stage_lock,):
                raise AssertionError("policy_accounts sem L1")
            barrier.wait()
            barrier.wait()

    def previews():
        try:
            sys.settrace(policy_trace)
            for _ in actions:
                preview = headless.development_policy(store, policy)
                if preview["state"] != "preview" or preview["accounts"] != [{"agent": "codex", "name": "B20"}]:
                    raise AssertionError("unexpected policy preview")
                barrier.wait()
        except BaseException as exc:
            errors.append(exc)
            barrier.abort()

    ready = loaded = saved = False
    acquire = store.stage_lock.acquire
    writer = threading.current_thread()

    def stage_attempt(*args, **kwargs):
        nonlocal ready
        if not ready and threading.current_thread() is writer:
            ready = True
            barrier.wait()
            if pair == 0 and action == "create" and loaded and held() == (accounts._LOCK,):
                print(BARRIER.decode(), flush=True)
        return acquire(*args, **kwargs)

    def writer_trace(frame, event, arg):
        nonlocal loaded, saved
        if event == "call":
            if frame.f_code is accounts._load.__code__:
                loaded = True
            elif frame.f_code is accounts._save.__code__:
                saved = True

    store.stage_lock.acquire = stage_attempt
    thread = threading.Thread(target=previews, daemon=True)
    thread.start()
    rng = random.Random(SEED + pair)
    try:
        for action in actions:
            barrier.wait()
            started = time.monotonic()
            ready = loaded = saved = False
            if pair == 0:
                faulthandler.dump_traceback_later(WATCHDOG, exit=True)
            sys.settrace(writer_trace)
            try:
                if action == "create":
                    name = f"fixture-{rng.getrandbits(64):016x}"
                    aid = accounts.create(store, {"agent": "codex", "name": name})["id"]
                elif action == "update":
                    accounts.update(store, aid, {**options, "name": "updated"})
                elif action == "identity":
                    accounts._remember_identity(store, aid, {"state": "disconnected"})
                else:
                    target = login_id if action == "login" else aid
                    accounts.operate(store, target, action, {"confirm": True}, {"codex": str(exe)})
            except ConsoleIntercepted:
                if action != "login":
                    raise
            finally:
                sys.settrace(None)
                if pair == 0:
                    faulthandler.cancel_dump_traceback_later()
            if not ready or not loaded or not saved:
                raise AssertionError(f"missed rendezvous or write for {action}")
            if pair != 0:
                accounts.operate(store, aid, "remove", {"confirm": True}, {"codex": str(exe)})
            barrier.wait()
            if time.monotonic() - started >= PROGRESS_LIMIT:
                raise AssertionError(f"B20 exceeded {PROGRESS_LIMIT}s for {action}")
        thread.join(PROGRESS_LIMIT)
        if thread.is_alive() or set(accounts._load(store)["accounts"]) != expected:
            raise AssertionError("incomplete B20 run")
    finally:
        barrier.abort()
        thread.join(PROGRESS_LIMIT)
        del store.stage_lock.acquire
        if errors:
            raise errors[0]


if __name__ == "__main__":
    if sys.argv[1:3] == ["--worker", "--env-mutant"]:
        name, old, new, _ = B20_MUTANTS[sys.argv[3]]
        with mutant(sys.modules[__name__], name, old, new):
            BarrierTests().check_b20_profiles()
    elif sys.argv[1:] in (["--worker"], ["--worker", "--m12"]):
        with patch.object(accounts, "_native", side_effect=ConsoleIntercepted):
            exercise(sys.argv[2:] == ["--m12"])
    else:
        unittest.main()
