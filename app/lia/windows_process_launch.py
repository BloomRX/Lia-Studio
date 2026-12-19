"""Create a suspended Windows process whose Job is attached at creation."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
import subprocess

# Set only by the offline test harness. The AppContainer uses this same
# entry point, before any native process or attribute list is created.
launch_policy = None


def child_env(source):
    """Copia a seleção do chamador sem repassar configurações do Studio."""
    return {name: source[name] for name in source if not name.upper().startswith("LIA_")}


_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_LIST = 0x00020002
_JOB_LIST = 0x0002000D
_ERROR_INSUFFICIENT_BUFFER = 122


class _StartupInfo(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR), ("title", W.LPWSTR),
        ("x", W.DWORD), ("y", W.DWORD), ("x_size", W.DWORD), ("y_size", W.DWORD),
        ("x_chars", W.DWORD), ("y_chars", W.DWORD), ("fill", W.DWORD), ("flags", W.DWORD),
        ("show_window", W.WORD), ("reserved_bytes", W.WORD), ("reserved_data", C.c_void_p),
        ("stdin", W.HANDLE), ("stdout", W.HANDLE), ("stderr", W.HANDLE),
    ]


class _StartupInfoEx(C.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", C.c_void_p)]


class _ProcessInformation(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


def bind(library, name, result, *arguments):
    call = getattr(library, name)
    call.restype = result
    call.argtypes = arguments
    return call


def check_win32(result):
    if not result:
        raise C.WinError(C.get_last_error())


class _LaunchApi:
    def __init__(self):
        kernel = C.WinDLL("kernel32", use_last_error=True, winmode=0x00000800)  # System32
        pointer = C.c_void_p
        self.init = bind(kernel, "InitializeProcThreadAttributeList", W.BOOL,
                         pointer, W.DWORD, W.DWORD, C.POINTER(C.c_size_t))
        self.update = bind(kernel, "UpdateProcThreadAttribute", W.BOOL,
                           pointer, W.DWORD, C.c_size_t, pointer, C.c_size_t, pointer, pointer)
        self.delete = bind(kernel, "DeleteProcThreadAttributeList", None, pointer)
        self.create = bind(kernel, "CreateProcessW", W.BOOL,
                           W.LPCWSTR, W.LPWSTR, pointer, pointer, W.BOOL, W.DWORD,
                           pointer, W.LPCWSTR, C.POINTER(_StartupInfoEx), C.POINTER(_ProcessInformation))


@lru_cache(maxsize=1)
def _api():
    return _LaunchApi()


def _environment(env):
    seen = set()
    entries = []
    for key, value in env.items():
        if not key or "=" in key or "\0" in key or "\0" in value or key.casefold() in seen:
            raise ValueError("variável de ambiente inválida ou duplicada")
        seen.add(key.casefold())
        entries.append(f"{key}={value}")
    return C.create_unicode_buffer("\0".join(sorted(entries, key=str.casefold)) + "\0\0")


def elevated():
    """Read TOKEN_ELEVATION on the Studio process. Never request a new token."""
    kernel = C.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    advapi = C.WinDLL("advapi32", use_last_error=True, winmode=0x800)
    handle = W.HANDLE()
    current = bind(kernel, "GetCurrentProcess", W.HANDLE)
    open_token = bind(advapi, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    query = bind(advapi, "GetTokenInformation", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD))
    close = bind(kernel, "CloseHandle", W.BOOL, W.HANDLE)
    check_win32(open_token(current(), 0x0008, C.byref(handle)))
    try:
        elevation, returned = W.DWORD(), W.DWORD()
        check_win32(query(handle, 20, C.byref(elevation), C.sizeof(elevation), C.byref(returned)))
        if returned.value != C.sizeof(elevation):
            raise OSError("não foi possível confirmar os privilégios do processo")
        return bool(elevation.value)
    finally:
        close(handle)


def create_suspended(argv, cwd, env, *, job, window, stdio=None, security=()):
    env = child_env(env)
    if launch_policy is not None:
        argv, cwd, env = launch_policy(argv, cwd, env, contained=bool(security))
    if any("\0" in argument for argument in argv) or "\0" in str(cwd):
        raise ValueError("caractere nulo em argumento ou pasta do processo")
    api = _api()
    attributes = [(_JOB_LIST, (W.HANDLE * 1)(job)), *security]
    startup = _StartupInfoEx()
    startup.startup.cb = C.sizeof(startup)
    if stdio is not None:
        startup.startup.flags = _STARTF_USESTDHANDLES
        startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = stdio
        handles = tuple(dict.fromkeys(stdio))
        attributes.append((_HANDLE_LIST, (W.HANDLE * len(handles))(*handles)))

    size = C.c_size_t()
    if api.init(None, len(attributes), 0, C.byref(size)) or C.get_last_error() != _ERROR_INSUFFICIENT_BUFFER:
        raise OSError("não foi possível determinar o tamanho dos atributos do processo")
    buffer = C.create_string_buffer(size.value)
    check_win32(api.init(buffer, len(attributes), 0, C.byref(size)))
    try:
        for attribute, value in attributes:
            check_win32(api.update(buffer, 0, attribute, C.byref(value), C.sizeof(value), None, None))
        startup.attributes = C.cast(buffer, C.c_void_p)
        command = C.create_unicode_buffer(subprocess.list2cmdline(argv))
        process = _ProcessInformation()
        flags = _CREATE_SUSPENDED | window | _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
        check_win32(api.create(argv[0], command, None, None, stdio is not None, flags, _environment(env), str(cwd),
                               C.byref(startup), C.byref(process)))
    finally:
        api.delete(buffer)
    return process.process, process.thread, process.pid, process.tid
