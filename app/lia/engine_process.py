"""Windows process supervision for a trusted engine binary/workspace.

A Job Object controls lifetime and descendants. Callers that need filesystem
and network restrictions must supply a verified AppContainer profile and ACLs.
"""
from __future__ import annotations

import atexit
import os
import subprocess
import threading
import time
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

from . import windows_process_launch

if os.name == "nt":
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("per_process_time", ctypes.c_longlong), ("per_job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t), ("active_process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "read_count", "write_count", "other_count", "read_bytes", "write_bytes", "other_bytes",
        )]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", _BasicLimits), ("io", _IoCounters),
            ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
        ]

    class _JobAccounting(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in ("user_time", "kernel_time", "period_user", "period_kernel")] + [
            (name, wintypes.DWORD) for name in ("page_faults", "total_processes", "active_processes", "terminated_processes")
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    )
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                                  ctypes.POINTER(wintypes.DWORD))
    _kernel.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel.IsProcessInJob.argtypes = (wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
    _kernel.IsProcessInJob.restype = wintypes.BOOL
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.ResumeThread.argtypes = (wintypes.HANDLE,)
    _kernel.ResumeThread.restype = wintypes.DWORD

_JOB_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_EXTENDED_LIMIT_INFORMATION = 9
_JOB_KILL_ON_CLOSE = 0x00002000
_JOB_MEMORY_LIMIT = 0x00000200
CANCEL_EXIT_CODE = 1223  # ERROR_CANCELLED
_ERROR_BROKEN_PIPE = 109
_ERROR_NO_DATA = 232  # a pipe endpoint is closing
_ERROR_PIPE_NOT_CONNECTED = 233
_OUTPUT_LIMIT = 256 * 1024  # bytes per stream, including output from descendants
_READ_SIZE = 64 * 1024
_TAIL_LIMIT = 64 * 1024
_jobs_lock = threading.Lock()
_active_jobs: set[EngineProcess] = set()
_shutting_down = False


class InteractionRequired(OSError):
    """A supervised unattended operation needs an owner's action."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@lru_cache(maxsize=1)
def _dialog_api():
    user = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    bind = windows_process_launch.bind
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    enumerate_windows = bind(user, "EnumWindows", wintypes.BOOL, callback_type, wintypes.LPARAM)
    visible = bind(user, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
    enabled = bind(user, "IsWindowEnabled", wintypes.BOOL, wintypes.HWND)
    control = bind(user, "GetDlgItem", wintypes.HWND, wintypes.HWND, ctypes.c_int)
    window_class = bind(user, "GetClassNameW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    owner = bind(user, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    return callback_type, enumerate_windows, visible, enabled, control, window_class, owner


def _job_prompts(job):
    """Return identifiable decisions in this Job, without reading or operating the UI."""
    callback_type, enumerate_windows, visible, enabled, control, window_class, owner = _dialog_api()
    found = set()

    @callback_type
    def inspect(hwnd, _):
        name = ctypes.create_unicode_buffer(32)
        if not visible(hwnd) or not window_class(hwnd, name, len(name)) or name.value != "#32770":
            return True
        pid = wintypes.DWORD()
        if owner(hwnd, ctypes.byref(pid)) and pid.value:
            try:
                handle = _winapi.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            except OSError:
                return True
            try:
                member = wintypes.BOOL()
                if _kernel.IsProcessInJob(handle, job, ctypes.byref(member)) and member.value:
                    # A progress dialog often offers Cancel alone. Standard Win32
                    # answer buttons identify decisions without inspecting captions.
                    for button_id in (1, 3, 4, 5, 6, 7, 10, 11):
                        button = control(hwnd, button_id)
                        if (button and visible(button) and enabled(button)
                                and window_class(button, name, len(name)) and name.value.casefold() == "button"):
                            found.add((pid.value, hwnd, button))
                            break
            finally:
                _winapi.CloseHandle(handle)
        return True

    enumerate_windows(inspect, 0)
    return found


def _environment(keys):
    env = {key: os.environ[key] for key in keys if os.environ.get(key)}
    if os.environ.get("LIA_TEST_SANDBOX") == "1":
        # Preserve inclusive a lista vazia de protocolos permitidos pelo Git.
        sandbox_keys = ("LIA_TEST_SANDBOX", "LIA_TEST_ROOT", "LIA_TEST_LEASE", "LIA_PROJECTS_DIR",
                        "LIA_AGENTHUB_ROOT", "HOME", "PATH", "GIT_CONFIG_GLOBAL",
                        "GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES", "GIT_ALLOW_PROTOCOL")
        env.update({key: os.environ[key] for key in sandbox_keys if key in os.environ})
    return env


def minimal_env() -> dict[str, str]:
    """Allow only OS discovery, temporary and user-data directories for Godot."""
    keys = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
    return _environment(keys)


def configure_headless_errors():
    """Set inherited Win32 error handling once in the headless executable's entry point."""
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32")
        # SEM_FAILCRITICALERRORS and SEM_NOOPENFILEERRORBOX preserve the errors
        # as return codes in this process and its children, without changing WER.
        kernel.SetErrorMode(kernel.GetErrorMode() | 0x0001 | 0x8000)


_BUILD_KEYS = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "APPDATA",
               "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
               "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "ALLUSERSPROFILE", "PUBLIC",
               "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "COMPUTERNAME", "COMSPEC",
               "PATHEXT", "PATH", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")


def build_env() -> dict[str, str]:
    """Ambiente para UBT/MSVC: caminhos do sistema e do usuário, sem variáveis arbitrárias.

    Não repassa chaves de API, tokens nem o restante do ambiente do Studio; o PATH é
    necessário às ferramentas do compilador. Não é sandbox: o processo ainda lê o disco
    como o usuário.
    """
    return _environment(_BUILD_KEYS)


def _check_win32(success):
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())


def _new_job(memory_limit_bytes=None):
    handle = _kernel.CreateJobObjectW(None, None)
    _check_win32(handle)
    limits = _ExtendedLimits()
    limits.basic.flags = _JOB_KILL_ON_CLOSE
    if memory_limit_bytes is not None:
        limits.basic.flags |= _JOB_MEMORY_LIMIT
        limits.job_memory = memory_limit_bytes
    try:
        _check_win32(_kernel.SetInformationJobObject(
            handle, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits),
        ))
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return handle


def _inheritable(handle):
    process = _winapi.GetCurrentProcess()
    return _winapi.DuplicateHandle(process, handle, process, 0, True, _winapi.DUPLICATE_SAME_ACCESS)


def _terminate_startup(process):
    if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
        try:
            _winapi.TerminateProcess(process, 1)
        except OSError:
            if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
                raise
        _winapi.WaitForSingleObject(process, 5000)


# Set only by the isolated verifier, before launching any application jobs.
_job_observer = None


def _reap_job(job, process=None):
    accounting = _JobAccounting()

    def active():
        _check_win32(_kernel.QueryInformationJobObject(job, _JOB_BASIC_ACCOUNTING_INFORMATION,
                                                       ctypes.byref(accounting), ctypes.sizeof(accounting), None))
        return accounting.active_processes

    if _job_observer is None:
        if not active():
            return accounting
    else:
        accounting.active_before_terminate = _job_observer.measure(process, active)
        if not accounting.active_before_terminate:
            return accounting
    _check_win32(_kernel.TerminateJobObject(job, CANCEL_EXIT_CODE))
    deadline = time.monotonic() + 5
    while active():
        if time.monotonic() >= deadline:
            raise OSError("o encerramento dos descendentes supervisionados não foi confirmado")
        time.sleep(.02)
    return accounting


class _Capture:
    def __init__(self, pipe):
        self.pipe = pipe
        self.data = bytearray()
        self.truncated = False
        self.tail = bytearray()  # últimos bytes: o evento final pode vir após o limite do início
        self.eof = pipe is None

    def read(self):
        if self.eof:
            return False
        try:
            available = _winapi.PeekNamedPipe(self.pipe)[0]
            if not available:
                return False
            block, error = _winapi.ReadFile(self.pipe, min(available, _READ_SIZE))
            if error:
                raise ctypes.WinError(error)
        except OSError as exc:
            if exc.winerror not in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA, _ERROR_PIPE_NOT_CONNECTED):
                raise
            self.eof = True
            return False
        remaining = _OUTPUT_LIMIT - len(self.data)
        self.data.extend(block[:remaining])
        self.tail.extend(block)
        del self.tail[:-_TAIL_LIMIT]
        self.truncated |= len(block) > remaining
        return block

    def text(self):
        return self.data.decode("utf-8", errors="replace")


class EngineProcess:
    def __init__(self, process, pid, job, stdout, stderr, stdin=None, *, handoff=False, unattended=False):
        self._process = process
        self.pid = pid
        self._job = job
        self._stdout = _Capture(stdout)
        self._stderr = _Capture(stderr)
        self._stdin = stdin
        self._handoff = handoff
        self._unattended = unattended
        self._stdin_lock = threading.Lock()
        self._job_lock = threading.Lock()
        self._wait_lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self._result = None
        self._last_output = None
        self._started = time.monotonic()
        self._resource_usage = None

    def is_running(self) -> bool:
        with self._job_lock:
            return self._job is not None and _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_TIMEOUT

    def cancel(self) -> bool:
        """Terminate a running job and report whether the supervisor sent the signal."""
        with self._job_lock:
            if self._job is None or _winapi.WaitForSingleObject(self._process, 0) != _winapi.WAIT_TIMEOUT:
                return False
            _check_win32(_kernel.TerminateJobObject(self._job, CANCEL_EXIT_CODE))
            if _job_observer is not None:
                self._cancel_requested = True
            return True

    def _close_job(self):
        with self._job_lock:
            if self._job is not None:
                try:
                    accounting = _reap_job(self._job) if _job_observer is None else _reap_job(self._job, self)
                    self._resource_usage = {
                        "elapsed_ms": round((time.monotonic() - self._started) * 1000),
                        "job_cpu_ms": (accounting.user_time + accounting.kernel_time) // 10_000,
                        "job_process_count": accounting.total_processes,
                        "job_active_processes": accounting.active_processes,
                    }
                    if _job_observer is not None:
                        self._resource_usage["active_before_terminate"] = accounting.active_before_terminate
                        _job_observer.check(self, self._resource_usage)
                    limits = _ExtendedLimits()
                    queried = _kernel.QueryInformationJobObject(
                        self._job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits), None,
                    )
                    if queried and limits.peak_job_memory:
                        self._resource_usage["job_peak_memory_bytes"] = limits.peak_job_memory
                finally:
                    with _jobs_lock:
                        self._release_job()

    def _release_job(self):
        # The caller holds both the per-process lock and the registry lock.
        _winapi.CloseHandle(self._job)
        self._job = None
        _active_jobs.discard(self)

    def resource_usage(self) -> dict[str, int] | None:
        """Return final Windows job accounting, where available."""
        with self._job_lock:
            return self._resource_usage.copy() if self._resource_usage is not None else None

    def _dispose(self):
        if self._process is None:
            return
        try:
            if _winapi.WaitForSingleObject(self._process, 5000) != _winapi.WAIT_OBJECT_0:
                raise OSError("o encerramento do processo supervisionado não foi confirmado")
        finally:
            _winapi.CloseHandle(self._process)
            self._process = None
            self.close_stdin()
            for capture in (self._stdout, self._stderr):
                if capture.pipe is not None:
                    _winapi.CloseHandle(capture.pipe)
                    capture.pipe = None

    def close(self):
        """Reap this job even if its caller never started a waiting thread."""
        try:
            self.cancel()
        finally:
            try:
                self._close_job()
            finally:
                with self._wait_lock:
                    self._dispose()

    def handoff(self):
        """Release a persistent service after its caller verifies readiness."""
        with self._wait_lock, self._job_lock, _jobs_lock:
            if not self._handoff:
                raise ValueError("esta execução não permite transferência de supervisão")
            if (_shutting_down or self._job is None
                    or _winapi.WaitForSingleObject(self._process, 0) != _winapi.WAIT_TIMEOUT):
                return False
            limits = _ExtendedLimits()
            _check_win32(_kernel.SetInformationJobObject(self._job, _JOB_EXTENDED_LIMIT_INFORMATION,
                                                          ctypes.byref(limits), ctypes.sizeof(limits)))
            self._release_job()
            _winapi.CloseHandle(self._process)
            self._process = None
            return True

    def tail_text(self) -> str:
        """Final do stdout (até 64 KB), útil quando o início foi truncado."""
        with self._capture_lock:
            return self._stdout.tail.decode("utf-8", errors="replace")

    def snapshot(self) -> dict:
        """Copy the bounded, in-memory output read by the waiting thread."""
        with self._capture_lock:
            return {"stdout": self._stdout.text(), "stderr": self._stderr.text(),
                    "truncated": self._stdout.truncated or self._stderr.truncated}

    def output_silence_ms(self) -> int | None:
        """Time since last bytes reached the supervisor, independent of CLI activity."""
        with self._capture_lock:
            if self._last_output is None:
                return None
            return round((time.monotonic() - self._last_output) * 1000)

    def write_stdin(self, data: bytes) -> None:
        with self._stdin_lock:
            if self._stdin is None:
                raise OSError("entrada de processo indisponível")
            size, error = _winapi.WriteFile(self._stdin, data)
            if error or size != len(data):
                raise OSError("escrita incompleta na entrada do processo")

    def close_stdin(self) -> None:
        with self._stdin_lock:
            if self._stdin is not None:
                _winapi.CloseHandle(self._stdin)
                self._stdin = None

    def _drain(self, on_stdout=None, on_stderr=None):
        with self._capture_lock:
            stdout = self._stdout.read()
            stderr = self._stderr.read()
            if stdout or stderr:
                self._last_output = time.monotonic()
        if stdout and on_stdout is not None:
            on_stdout(stdout)
        if stderr and on_stderr is not None:
            on_stderr(stderr)
        return bool(stdout or stderr)

    def _drain_after_exit(self, on_stdout=None, on_stderr=None):
        deadline = time.monotonic() + 2
        while not (self._stdout.eof and self._stderr.eof):
            if time.monotonic() >= deadline:
                with self._capture_lock:
                    self._stdout.truncated |= not self._stdout.eof
                    self._stderr.truncated |= not self._stderr.eof
                return False
            if not self._drain(on_stdout, on_stderr):
                time.sleep(0.01)
        return True

    def wait(self, timeout: float | None = None, *, on_stdout=None, on_stderr=None, on_tick=None,
             require_eof=False) -> dict:
        """Wait once, reaping the job and returning bounded stdout/stderr text."""
        with self._wait_lock:
            if self._result is not None:
                return self._result.copy()
            if self._process is None:
                raise RuntimeError("os recursos desta execução já foram encerrados")
            try:
                deadline = None if timeout is None else time.monotonic() + timeout
                next_dialog_check = time.monotonic() + 1
                previous_prompts = set()
                while _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_TIMEOUT:
                    if self._unattended and time.monotonic() >= next_dialog_check:
                        with self._job_lock:
                            prompts = _job_prompts(self._job) if self._job is not None else set()
                        if previous_prompts & prompts:
                            self._drain(on_stdout, on_stderr)
                            raise InteractionRequired("windows_dialog_required")
                        previous_prompts = prompts
                        next_dialog_check = time.monotonic() + 1
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("tempo limite do processo da engine excedido")
                    if on_tick is not None:
                        on_tick()
                    if not self._drain(on_stdout, on_stderr):
                        time.sleep(0.02)
                exit_code = _winapi.GetExitCodeProcess(self._process)
                # A successful launcher can leave descendants alive and hold pipes open.
                self._close_job()
                if not self._drain_after_exit(on_stdout, on_stderr) and require_eof:
                    raise OSError("não foi possível confirmar a captura completa da saída da ferramenta")
                self._result = {"exit_code": exit_code, **self.snapshot()}
                return self._result.copy()
            finally:
                try:
                    if _job_observer is not None:
                        self.cancel()
                    self._close_job()
                finally:
                    self._dispose()


@atexit.register
def shutdown():
    """Close every owned Job and prevent launches during Studio shutdown."""
    global _shutting_down
    with _jobs_lock:
        _shutting_down = True
        active = tuple(_active_jobs)

    errors = []
    for process in active:
        try:
            if _job_observer is not None:
                process.cancel()
            process._close_job()
        except OSError as exc:
            errors.append(exc)
    for process in active:
        # A waiter owns the handles and may be inside a caller's callback.
        if process._wait_lock.acquire(blocking=False):
            try:
                if process._job is None:
                    process._dispose()
            except OSError as exc:
                errors.append(exc)
            finally:
                process._wait_lock.release()
    if errors:
        raise errors[0]


def _start(argv: list[str], cwd: Path, env: dict[str, str] | None = None, *, console=False, stdin_pipe=False,
           memory_limit_bytes: int | None = None, handoff=False, appcontainer=None, unattended=None) -> EngineProcess:
    """Start an absolute executable, with no shell and no unsupervised fallback."""
    if os.name != "nt":
        raise OSError("execução supervisionada de engine disponível somente no Windows")
    if (not argv or not Path(argv[0]).is_absolute()
        or Path(argv[0]).suffix.casefold() != ".exe" or not cwd.is_absolute()):
        raise ValueError("executável .exe e pasta de trabalho devem ser caminhos absolutos")

    if console and stdin_pipe:
        raise ValueError("console interativo e entrada por pipe são exclusivos")
    if unattended is None:
        unattended = not console and not handoff
    if unattended and (console or handoff):
        raise ValueError("execução não assistida exige supervisão contínua e console fechado")
    if handoff and (console or stdin_pipe or memory_limit_bytes is not None):
        raise ValueError("o bootstrap persistente usa execução headless sem pipes ou limite de Job")
    if appcontainer is not None and (console or handoff or env is None):
        raise ValueError("o AppContainer exige processo headless supervisionado e ambiente explícito")
    if memory_limit_bytes is not None and (type(memory_limit_bytes) is not int
                                           or not 0 < memory_limit_bytes <= ctypes.c_size_t(-1).value):
        raise ValueError("limite de memória do Job inválido")
    stdin_writer = None
    # Keep inheritable handles private to this launch and publish the Job before
    # shutdown can take its snapshot.
    with _jobs_lock, ExitStack() as failure, ExitStack() as temporary:
        if _shutting_down:
            raise OSError("o Studio está encerrando a supervisão de processos")
        job = _new_job(memory_limit_bytes)
        failure.callback(_winapi.CloseHandle, job)
        with ExitStack() as child_handles:
            if console:
                stdout = stderr = None
                window = subprocess.CREATE_NEW_CONSOLE
                stdio = None
            else:
                if stdin_pipe:
                    reader, stdin_writer = _winapi.CreatePipe(None, 8192)
                    child_handles.callback(_winapi.CloseHandle, reader)
                    failure.callback(_winapi.CloseHandle, stdin_writer)
                    stdin = _inheritable(reader)
                else:
                    stdin_fd = os.open(os.devnull, os.O_RDONLY | os.O_BINARY)
                    child_handles.callback(os.close, stdin_fd)
                    stdin = _inheritable(msvcrt.get_osfhandle(stdin_fd))
                child_handles.callback(_winapi.CloseHandle, stdin)

                def output_pipe():
                    reader, writer = _winapi.CreatePipe(None, 0)
                    failure.callback(_winapi.CloseHandle, reader)
                    child_handles.callback(_winapi.CloseHandle, writer)
                    inherited = _inheritable(writer)
                    child_handles.callback(_winapi.CloseHandle, inherited)
                    return reader, inherited

                if handoff:
                    stdout = stderr = None
                    devnull = os.open(os.devnull, os.O_WRONLY | os.O_BINARY)
                    child_handles.callback(os.close, devnull)
                    child_stdout = child_stderr = _inheritable(msvcrt.get_osfhandle(devnull))
                    child_handles.callback(_winapi.CloseHandle, child_stdout)
                else:
                    stdout, child_stdout = output_pipe()
                    stderr, child_stderr = output_pipe()
                stdio = (stdin, child_stdout, child_stderr)
                window = subprocess.CREATE_NO_WINDOW
            if appcontainer is not None:
                process, thread, pid, _ = appcontainer.create_suspended(argv, cwd, env, stdin=stdin,
                                                                         stdout=child_stdout, stderr=child_stderr, job=job)
            else:
                process, thread, pid, _ = windows_process_launch.create_suspended(
                    argv, cwd, minimal_env() if env is None else env, job=job, window=window, stdio=stdio,
                )
            temporary.callback(_winapi.CloseHandle, thread)
            failure.callback(_winapi.CloseHandle, process)
            failure.callback(_terminate_startup, process)
        member = wintypes.BOOL()
        _check_win32(_kernel.IsProcessInJob(process, job, ctypes.byref(member)))
        if not member.value:
            raise OSError("o processo não foi associado ao Job antes da execução")
        result = EngineProcess(process, pid, job, stdout, stderr, stdin_writer, handoff=handoff, unattended=unattended)
        resume_count = _kernel.ResumeThread(thread)
        _check_win32(resume_count != 0xFFFFFFFF)
        if resume_count != 1:
            raise OSError("estado inesperado ao iniciar processo supervisionado")
        temporary.close()
        failure.callback(_active_jobs.discard, result)
        _active_jobs.add(result)
        failure.pop_all()
        return result


start = _start


def path_executable(command, env):
    name = command if Path(command).suffix else f"{command}.exe"
    entries = (Path(entry.strip('"')) for entry in env.get("PATH", "").split(os.pathsep))
    return next((folder / name for folder in entries if folder.is_absolute() and (folder / name).is_file()), None)


def run_command(argv: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None,
                timeout: float, on_windows_tick=None, input_data: bytes | None = None) -> subprocess.CompletedProcess:
    """Run an existing one-shot tool contract, returning its exact output bytes."""
    if input_data is not None and len(input_data) > 4096:
        raise ValueError("entrada da ferramenta excede o limite do pipe supervisionado")
    if os.name != "nt":
        # The Win32 supervisor is unavailable here. Preserve native byte capture.
        stdin = {"stdin": subprocess.DEVNULL} if input_data is None else {"input": input_data}
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, **stdin,
                              timeout=timeout, check=False)

    directory = Path.cwd() if cwd is None else cwd.resolve()
    environment = dict(os.environ) if env is None else env
    executable = Path(argv[0])
    if not executable.is_absolute():
        if executable.name != argv[0]:
            raise ValueError("informe uma ferramenta do PATH ou o caminho absoluto do executável")
        executable = path_executable(executable.name, environment)
        if executable is None:
            raise FileNotFoundError("executável da ferramenta indisponível no PATH autorizado")
    if executable.suffix.casefold() != ".exe":
        raise OSError("a ferramenta supervisionada deve ser um executável .exe")

    stdout, stderr = bytearray(), bytearray()
    process = _start([str(executable), *argv[1:]], directory, environment, stdin_pipe=input_data is not None)
    try:
        if input_data is not None:
            if input_data:
                process.write_stdin(input_data)
            process.close_stdin()
        result = process.wait(timeout, on_stdout=stdout.extend, on_stderr=stderr.extend,
                              on_tick=on_windows_tick, require_eof=True)
    except TimeoutError as exc:
        raise subprocess.TimeoutExpired(argv, timeout, bytes(stdout), bytes(stderr)) from exc
    finally:
        process.close()
    if _job_observer is not None:
        _job_observer.check(process, process.resource_usage())
    return subprocess.CompletedProcess(argv, result["exit_code"], bytes(stdout), bytes(stderr))
