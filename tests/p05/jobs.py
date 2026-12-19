"""Contabilidade adicional exclusiva da bancada Windows."""
import _overlapped
import _winapi
import ctypes
from ctypes import wintypes
from threading import Thread

from app.lia import engine_process
from . import bench

# As fixtures podem substituir Thread.start para provocar falhas no aplicativo.
# Vincular a partida do leitor antes dessas substituições, ainda no bootstrap.
_start_reader = Thread.start

_JOB_BASIC_PROCESS_ID_LIST = 3
_JOB_ASSOCIATE_COMPLETION_PORT = 7
_ACTIVE_PROCESS_ZERO = 4
_NEW_PROCESS = 6
_EXIT_PROCESS = 7
_ABNORMAL_EXIT_PROCESS = 8
_STOP = 0
_get_status = engine_process.windows_process_launch.bind(
    engine_process._kernel, "GetQueuedCompletionStatus", wintypes.BOOL, wintypes.HANDLE,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_size_t),
    ctypes.POINTER(wintypes.LPVOID), wintypes.DWORD,
)
_get_times = engine_process.windows_process_launch.bind(
    engine_process._kernel, "GetProcessTimes", wintypes.BOOL, wintypes.HANDLE,
    *([ctypes.POINTER(ctypes.c_ulonglong)] * 4),
)
_PROCESS_CONSOLE_HOST_PROCESS = 49
_query_process = engine_process.windows_process_launch.bind(
    ctypes.WinDLL("ntdll", winmode=0x800), "NtQueryInformationProcess",
    wintypes.LONG, wintypes.HANDLE, wintypes.ULONG, ctypes.POINTER(ctypes.c_size_t),
    wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
)


class _ProcessIds(ctypes.Structure):
    # Uma só consulta. Se a lista não couber, falhar sem pedir outra amostra.
    _fields_ = [("assigned", wintypes.DWORD), ("count", wintypes.DWORD),
                ("pids", ctypes.c_size_t * 4096)]


class _Association(ctypes.Structure):
    _fields_ = [("key", wintypes.LPVOID), ("port", wintypes.HANDLE)]


def _receive(port):
    # ACTIVE_PROCESS_ZERO tem lpOverlapped nulo, válido para o Job, mas
    # rejeitado por _overlapped.GetQueuedCompletionStatus no Python 3.11.
    message, key, pid = wintypes.DWORD(), ctypes.c_size_t(), wintypes.LPVOID()
    engine_process._check_win32(_get_status(
        port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(pid), _winapi.INFINITE))
    return message.value, pid.value


def _exit_time(handle):
    # FILETIME do kernel. Só consultar depois que o handle sinalizar.
    if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
        return None
    times = [ctypes.c_ulonglong() for _ in range(4)]
    engine_process._check_win32(_get_times(handle, *map(ctypes.byref, times)))
    return times[1].value


def _observe(process, port):
    active = {}
    try:
        return _until_root_exit(process, port, active)
    finally:
        for handle in active.values():
            if handle is not None:
                _winapi.CloseHandle(handle)


def _until_root_exit(process, port, active):
    entered = 0
    while True:
        message, pid = _receive(port)
        if message == _STOP:
            return None  # handoff ou falha antes de retomar a raiz
        if message == _NEW_PROCESS:
            if pid in active:
                raise OSError("entrada duplicada na fila do Job")
            entered += 1
            # Fixar a identidade até EXIT. A abertura pode chegar tarde para
            # processos muito curtos, cuja ordem já está na própria fila.
            try:
                active[pid] = _winapi.OpenProcess(0x00101000, False, pid)
            except OSError:
                active[pid] = None
        elif message == _ACTIVE_PROCESS_ZERO:
            # TerminateJobObject pode enviar só ZERO, sem EXITs individuais.
            if (_winapi.WaitForSingleObject(process._process, 5000) == _winapi.WAIT_OBJECT_0
                    and _winapi.GetExitCodeProcess(process._process) == engine_process.CANCEL_EXIT_CODE):
                return set(), entered
            raise OSError("saída da raiz ausente na fila do Job")
        elif message in (_EXIT_PROCESS, _ABNORMAL_EXIT_PROCESS):
            handle = active.pop(pid)
            if handle is not None:
                _winapi.CloseHandle(handle)
            if pid == process.pid:
                break

    # A lista pode ainda contar a raiz sem enumerá-la. Só precisamos dela
    # se houver algum possível descendente a conferir na saída da raiz.
    if not active:
        return set(), entered
    if len(active) == 1:
        host = _console_host(process._process)
        if host and host in active:
            return set(), entered

    # Fixar a ordem mesmo se o leitor só rodar depois da saída do filho.
    # O marcador delimita o que já estava na fila, sem janela de tolerância.
    members = _members(process._job)
    _overlapped.PostQueuedCompletionStatus(port, _STOP, 0, 0)
    while True:
        message, pid = _receive(port)
        if message in (_STOP, _ACTIVE_PROCESS_ZERO):
            break
        if message in (_EXIT_PROCESS, _ABNORMAL_EXIT_PROCESS):
            members.add(pid)

    # TerminateJobObject num Job aninhado pode omitir os EXITs no Job
    # externo. Ausência da lista não prova saída anterior. Exigir o horário
    # do handle original para descontar um PID sem evento de saída.
    survivors = set(active)
    unmatched = survivors - members
    if unmatched:
        if _winapi.WaitForSingleObject(process._process, 5000) != _winapi.WAIT_OBJECT_0:
            raise OSError("saída da raiz não confirmada")
        root_end = _exit_time(process._process)
    for pid in unmatched:
        handle = active[pid]
        if handle is not None:
            end = _exit_time(handle)
            if end and root_end and end < root_end:
                survivors.remove(pid)
    return survivors, entered


class _JobEvents:
    def __init__(self, port):
        self.port = port
        self.thread = None
        self.members = None
        self.entered = 0
        self.error = None

    def start(self, process):
        def read():
            try:
                observation = _observe(process, self.port)
                if observation is not None:
                    self.members, self.entered = observation
            except Exception as error:
                self.error = error

        reader = Thread(target=read, daemon=True)
        _start_reader(reader)
        self.thread = reader

    def result(self):
        self.thread.join(5)
        if self.error is not None or self.members is None:
            _deny("sequência de eventos do Job incompleta")
        return self.members

    def close(self):
        try:
            if self.thread is not None and self.thread.is_alive():
                _overlapped.PostQueuedCompletionStatus(self.port, _STOP, 0, 0)
                self.thread.join()
        finally:
            _winapi.CloseHandle(self.port)


def attach(job):
    # Porta privada, um único leitor e associação antes de CreateProcessW.
    port = _overlapped.CreateIoCompletionPort(_overlapped.INVALID_HANDLE_VALUE, 0, 0, 1)
    try:
        association = _Association(job, port)
        engine_process._check_win32(engine_process._kernel.SetInformationJobObject(
            job, _JOB_ASSOCIATE_COMPLETION_PORT, ctypes.byref(association), ctypes.sizeof(association)))
        return _JobEvents(port)
    except BaseException:
        _winapi.CloseHandle(port)
        raise


def install(deny):
    global _deny
    _deny = deny


def _members(job):
    ids = _ProcessIds()
    ok = engine_process._kernel.QueryInformationJobObject(
        job, _JOB_BASIC_PROCESS_ID_LIST, ctypes.byref(ids), ctypes.sizeof(ids), None)
    if not ok or ids.assigned != ids.count or ids.count > len(ids.pids):
        _deny("lista de processos do Job incompleta")
    return set(ids.pids[:ids.count])


def _console_host(handle):
    # O handle da raiz ainda está aberto. O Windows identifica seu próprio
    # conhost mesmo depois da saída, sem consultar PIDs que já podem ter saído.
    host = ctypes.c_size_t()
    status = _query_process(handle, _PROCESS_CONSOLE_HOST_PROCESS,
                            ctypes.byref(host), ctypes.sizeof(host), None)
    return host.value & ~3 if status == 0 else None  # dois bits de flags


def measure(process):
    members = process._job_events.result().copy()
    members.discard(process.pid)
    if members:
        members.discard(_console_host(process._process))
    return len(members)


def check(process, usage):
    try:
        bench.check_usage(usage)
    except bench.Violation as error:
        if (getattr(process, "_expect_descendant", False) is True and
                usage.get("job_active_processes") == 0 and usage.get("active_before_terminate", 0) > 0):
            return
        _deny(str(error))
    if getattr(process, "_expect_descendant", False) is True:
        _deny("a prova negativa não deixou descendente vivo")
    # A entrega das notificações pelo Windows não é garantida. Um zero
    # só vale se todas as entradas conferirem com a contabilidade do Job.
    if process._job_events.entered != usage.get("job_process_count"):
        _deny("total de entradas na fila do Job incompleto")
