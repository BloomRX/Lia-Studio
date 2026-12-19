"""Contabilidade adicional exclusiva da bancada Windows."""
import ctypes
from ctypes import wintypes

from app.lia import engine_process
from . import bench

_JOB_BASIC_PROCESS_ID_LIST = 3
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
    members = _members(process._job)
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
