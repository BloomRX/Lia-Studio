"""Instantâneo nativo do host. Nunca exporta argumentos, ambiente ou caminhos."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
import re


class _String(ct.Structure):
    _fields_ = [("length", wt.USHORT), ("capacity", wt.USHORT), ("buffer", ct.c_void_p)]


class _Process(ct.Structure):
    # SYSTEM_PROCESS_INFORMATION até os contadores de transferência.
    _fields_ = [
        ("step", wt.ULONG), ("reserved", ct.c_byte * 28),
        ("birth", ct.c_int64), ("user", ct.c_int64), ("kernel", ct.c_int64),
        ("image", _String), ("priority", wt.LONG),
        ("pid", ct.c_size_t), ("ppid", ct.c_size_t), ("handles", wt.ULONG),
        ("session", wt.ULONG), ("key", ct.c_size_t), ("peak_virtual", ct.c_size_t),
        ("virtual", ct.c_size_t), ("faults", wt.ULONG), ("peak_set", ct.c_size_t),
        ("working_set", ct.c_size_t), ("quotas", ct.c_size_t * 7),
        ("operations", ct.c_int64 * 3), ("read", ct.c_int64), ("written", ct.c_int64),
        ("other", ct.c_int64),
    ]


def _bytes(string, buffer, size):
    start = ct.addressof(buffer)
    if (not string.buffer or string.length % 2 or string.length > string.capacity
            or not start <= string.buffer <= start + size - string.length):
        raise OSError("string de processo inválida")
    return ct.string_at(string.buffer, string.length)


def _function(dll, name, result, *args):
    call = getattr(dll, name)
    call.argtypes, call.restype = args, result
    return call


class Windows:
    def __init__(self):
        kernel = ct.WinDLL("kernel32", winmode=0x800)
        nt = ct.WinDLL("ntdll", winmode=0x800)
        self._system = _function(nt, "NtQuerySystemInformation", wt.LONG, wt.ULONG,
                                 ct.c_void_p, wt.ULONG, ct.POINTER(wt.ULONG))
        self._query = _function(nt, "NtQueryInformationProcess", wt.LONG, wt.HANDLE, wt.ULONG,
                                ct.c_void_p, wt.ULONG, ct.POINTER(wt.ULONG))
        self._open = _function(kernel, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self._close = _function(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        self._wait = _function(kernel, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
        self._times = _function(kernel, "GetProcessTimes", wt.BOOL, wt.HANDLE,
                                *([ct.POINTER(ct.c_uint64)] * 4))
        self._end = _function(kernel, "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)

    @contextmanager
    def _handle(self, pid, *, terminate=False):
        if type(pid) is not int or not 4 < pid <= 0xffffffff:
            raise PermissionError("PID protegido")
        # QUERY_LIMITED_INFORMATION | SYNCHRONIZE, mais TERMINATE só na aplicação.
        handle = self._open(0x101000 | int(terminate), False, pid)
        if not handle:
            raise PermissionError("processo indisponível")
        try:
            times = [ct.c_uint64() for _ in range(4)]
            if self._wait(handle, 0) != 258 or not self._times(handle, *map(ct.byref, times)):
                raise PermissionError("processo sem identidade confirmada")
            yield handle, times[0].value
        finally:
            self._close(handle)

    def snapshot(self):
        # Como no Alethe, validar o layout e a criação do processo atual em cada leitura.
        capacity = 1024 ** 2
        used = wt.ULONG()
        while capacity <= 64 * 1024 ** 2:
            buffer = ct.create_string_buffer(capacity)
            status = self._system(5, buffer, capacity, ct.byref(used))
            if status == 0 and 0 < used.value <= capacity:
                break
            if status & 0xffffffff != 0xc0000004:
                raise OSError("inventário indisponível")
            capacity = max(2 * capacity, used.value)
        else:
            raise OSError("inventário excedeu o limite")
        rows, offset = {}, 0
        while True:
            if offset + ct.sizeof(_Process) > used.value:
                raise OSError("inventário incompleto")
            entry = _Process.from_buffer(buffer, offset)
            if entry.pid in rows or entry.pid > 0xffffffff:
                raise OSError("PID ambíguo")
            name = (_bytes(entry.image, buffer, used.value).decode("utf-16-le", "replace")
                    if entry.image.length else "")
            rows[entry.pid] = dict(pid=entry.pid, ppid=entry.ppid, birth=entry.birth,
                                   image=name.lower(), session=entry.session,
                                   cpu_ticks=entry.user + entry.kernel, ram_bytes=entry.working_set,
                                   io_bytes=entry.read + entry.written)
            if not entry.step:
                break
            if entry.step < ct.sizeof(_Process) or entry.step % ct.sizeof(ct.c_void_p):
                raise OSError("deslocamento de processo inválido")
            offset += entry.step
        current = os.getpid()
        with self._handle(current) as (_, birth):
            if (rows.get(current, {}).get("birth") != birth
                    or not 0 < rows.get(4, {}).get("birth", 0) < birth):
                raise OSError("identidade do host divergente")
        for row in rows.values():
            row["system"] = row["pid"] <= 4 or row["session"] == 0
            row["foreign"] = row["session"] != rows[current]["session"]
        return rows

    def _command(self, handle):
        # ProcessCommandLineInformation. A impressão cobre os bytes UTF-16 exatos.
        buffer = ct.create_string_buffer(65536 + ct.sizeof(_String))
        used = wt.ULONG()
        if (self._query(handle, 60, buffer, ct.sizeof(buffer), ct.byref(used))
                or not ct.sizeof(_String) <= used.value <= ct.sizeof(buffer)):
            raise PermissionError("comando indisponível")
        raw = _bytes(_String.from_buffer(buffer), buffer, used.value)
        if not raw:
            raise PermissionError("comando ausente")
        stdin = bool(re.fullmatch(
            r'\s*(?:"[^"]*"|\S+)(?:\s+"?-[a-zA-Z]+"?)*\s+"?-"?(?:\s+.*)?',
            raw.decode("utf-16-le", "replace"), re.DOTALL))
        return hashlib.sha256(raw).hexdigest(), stdin

    def command(self, row):
        with self._handle(row["pid"]) as (handle, birth):
            if birth != row["birth"]:
                raise PermissionError("PID reutilizado")
            return self._command(handle)

    def terminate(self, row):
        # Um único handle prende a identidade entre a conferência e a confirmação.
        if (row["owner"] != "coordenacao" or row["pid"] == os.getpid()
                or row["verdict"] != "candidato" or not row["pinned"]):
            raise PermissionError("processo protegido")
        with self._handle(row["pid"], terminate=True) as (handle, birth):
            if birth != row["birth"] or self._command(handle)[0] != row["command_sha256"]:
                raise PermissionError("identidade ou comando divergente")
            if self._wait(handle, 0) != 258 or not self._end(handle, 1):
                raise PermissionError("encerramento recusado")
            if self._wait(handle, 5000) != 0:
                raise OSError("saída sem confirmação")
