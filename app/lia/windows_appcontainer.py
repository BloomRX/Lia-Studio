"""Launch suspended Windows processes in a per-run AppContainer.

The caller owns filesystem ACLs and the Job. It resumes the verified child and
closes the profile only after the Job is reaped.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from contextlib import ExitStack
from functools import lru_cache
import os
from pathlib import Path
import subprocess
from threading import Lock
import uuid

if os.name == "nt":
    import _winapi

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESTDHANDLES = 0x00000100
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY = 0x0002000F
_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT = 1
_TOKEN_DUPLICATE = 2
_TOKEN_QUERY = 8
_SECURITY_IMPERSONATION = 2
_TOKEN_IS_APP_CONTAINER = 29
_TOKEN_CAPABILITIES = 30
_TOKEN_APP_CONTAINER_SID = 31
_ERROR_INSUFFICIENT_BUFFER = 122
_SYSTEM32_ONLY = 0x00000800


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


class _SecurityCapabilities(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("capabilities", C.c_void_p), ("count", W.DWORD), ("reserved", W.DWORD)]


class _GenericMapping(C.Structure):
    _fields_ = [("read", W.DWORD), ("write", W.DWORD), ("execute", W.DWORD), ("all", W.DWORD)]


def _bind(library, name, result, *arguments):
    call = getattr(library, name)
    call.restype = result
    call.argtypes = arguments
    return call


class _WindowsApi:
    def __init__(self):
        kernel = C.WinDLL("kernel32", use_last_error=True, winmode=_SYSTEM32_ONLY)
        security = C.WinDLL("advapi32", use_last_error=True, winmode=_SYSTEM32_ONLY)
        profiles = C.WinDLL("userenv", use_last_error=True, winmode=_SYSTEM32_ONLY)
        pointer = C.c_void_p
        self.create_profile = _bind(profiles, "CreateAppContainerProfile", C.c_long,
                                    W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, pointer, W.DWORD, C.POINTER(pointer))
        self.delete_profile = _bind(profiles, "DeleteAppContainerProfile", C.c_long, W.LPCWSTR)
        self.sid_text = _bind(security, "ConvertSidToStringSidW", W.BOOL, pointer, C.POINTER(pointer))
        self.free_sid = _bind(security, "FreeSid", pointer, pointer)
        self.local_free = _bind(kernel, "LocalFree", W.HLOCAL, W.HLOCAL)
        self.equal_sid = _bind(security, "EqualSid", W.BOOL, pointer, pointer)
        self.init_attributes = _bind(kernel, "InitializeProcThreadAttributeList", W.BOOL,
                                     pointer, W.DWORD, W.DWORD, C.POINTER(C.c_size_t))
        self.update_attributes = _bind(kernel, "UpdateProcThreadAttribute", W.BOOL,
                                       pointer, W.DWORD, C.c_size_t, pointer, C.c_size_t, pointer, pointer)
        self.delete_attributes = _bind(kernel, "DeleteProcThreadAttributeList", None, pointer)
        self.create_process = _bind(kernel, "CreateProcessW", W.BOOL,
                                    W.LPCWSTR, W.LPWSTR, pointer, pointer, W.BOOL, W.DWORD,
                                    pointer, W.LPCWSTR, C.POINTER(_StartupInfoEx), C.POINTER(_ProcessInformation))
        self.open_token = _bind(security, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
        self.token_info = _bind(security, "GetTokenInformation", W.BOOL,
                                W.HANDLE, C.c_int, pointer, W.DWORD, C.POINTER(W.DWORD))
        self.duplicate_token = _bind(security, "DuplicateToken", W.BOOL,
                                     W.HANDLE, C.c_int, C.POINTER(W.HANDLE))
        self.security_descriptor = _bind(security, "ConvertStringSecurityDescriptorToSecurityDescriptorW", W.BOOL,
                                          W.LPCWSTR, W.DWORD, C.POINTER(pointer), pointer)
        self.access_check = _bind(security, "AccessCheck", W.BOOL, pointer, W.HANDLE, W.DWORD,
                                  C.POINTER(_GenericMapping), pointer, C.POINTER(W.DWORD),
                                  C.POINTER(W.DWORD), C.POINTER(W.BOOL))


@lru_cache(maxsize=1)
def _api():
    if os.name != "nt":
        raise OSError("AppContainer está disponível somente no Windows")
    return _WindowsApi()


def _check_win32(result):
    if not result:
        raise C.WinError(C.get_last_error())


def _check_hresult(result, operation):
    if result < 0:
        raise OSError(f"{operation} falhou (HRESULT 0x{result & 0xFFFFFFFF:08X})")


def _sid_string(api, sid):
    value = C.c_void_p()
    _check_win32(api.sid_text(sid, C.byref(value)))
    try:
        return C.wstring_at(value)
    finally:
        api.local_free(value)


def _token_data(api, token, info_class):
    size = W.DWORD()
    if api.token_info(token, info_class, None, 0, C.byref(size)) or C.get_last_error() != _ERROR_INSUFFICIENT_BUFFER:
        raise OSError("não foi possível determinar o tamanho dos dados do token AppContainer")
    value = C.create_string_buffer(size.value)
    _check_win32(api.token_info(token, info_class, value, len(value), C.byref(size)))
    return value


def _can_read(api, token, package_sid):
    """Probe the user and package halves of the access check without a filesystem object."""
    descriptor = C.c_void_p()
    sddl = f"O:SYG:SYD:(A;;0x1;;;WD)(A;;0x1;;;{package_sid})"
    _check_win32(api.security_descriptor(sddl, 1, C.byref(descriptor), None))
    try:
        mapping = _GenericMapping(1, 2, 4, 7)
        privileges = (W.DWORD * 16)()
        size = W.DWORD(C.sizeof(privileges))
        granted = W.DWORD()
        allowed = W.BOOL()
        _check_win32(api.access_check(descriptor, token, 1, C.byref(mapping), privileges, C.byref(size),
                                     C.byref(granted), C.byref(allowed)))
        return bool(allowed.value and granted.value & 1)
    finally:
        api.local_free(descriptor)


def _verify_token(api, process, sid, sid_text, least_privileged):
    with ExitStack() as cleanup:
        token = W.HANDLE()
        _check_win32(api.open_token(process, _TOKEN_QUERY | _TOKEN_DUPLICATE, C.byref(token)))
        cleanup.callback(_winapi.CloseHandle, token.value)
        app_container = _token_data(api, token, _TOKEN_IS_APP_CONTAINER)
        package = _token_data(api, token, _TOKEN_APP_CONTAINER_SID)
        capabilities = _token_data(api, token, _TOKEN_CAPABILITIES)
        token_sid = C.c_void_p.from_buffer(package).value
        if (W.DWORD.from_buffer(app_container).value != 1 or not token_sid or not api.equal_sid(token_sid, sid)
                or W.DWORD.from_buffer(capabilities).value):
            raise OSError("token AppContainer diferente do perfil solicitado")

        # The documented LPAC property is exclusion from ALL APPLICATION PACKAGES.
        # Query it via AccessCheck, with an exact-SID positive control, because the
        # Win32 TokenIsLessPrivilegedAppContainer query has no stable buffer contract.
        impersonation = W.HANDLE()
        _check_win32(api.duplicate_token(token, _SECURITY_IMPERSONATION, C.byref(impersonation)))
        cleanup.callback(_winapi.CloseHandle, impersonation.value)
        if not _can_read(api, impersonation, sid_text) or _can_read(api, impersonation, "AC") == least_privileged:
            raise OSError("o acesso efetivo do token AppContainer não corresponde à política solicitada")


def _environment(env):
    if env is None:
        raise ValueError("informe explicitamente o ambiente do AppContainer")
    seen = set()
    entries = []
    for key, value in env.items():
        if not key or "=" in key or "\0" in key or "\0" in value or key.casefold() in seen:
            raise ValueError("variável de ambiente inválida ou duplicada")
        seen.add(key.casefold())
        entries.append(f"{key}={value}")
    return C.create_unicode_buffer("\0".join(sorted(entries, key=str.casefold)) + "\0\0")


class Profile:
    """A fresh package identity with zero capability SIDs and no uncontained fallback."""

    def __init__(self, *, least_privileged=True):
        if type(least_privileged) is not bool:
            raise ValueError("selecione explicitamente o tipo de AppContainer")
        self._name = f"LiaStudio.{uuid.uuid4().hex}"
        self._least_privileged = least_privileged
        self._sid = None
        self._sid_text = None
        self._used = False
        self._lock = Lock()

    @property
    def name(self):
        return self._name

    @property
    def sid(self):
        if self._sid_text is None:
            raise RuntimeError("o perfil AppContainer não foi aberto")
        return self._sid_text

    @property
    def least_privileged(self):
        return self._least_privileged

    def __enter__(self):
        with self._lock:
            if self._used:
                raise RuntimeError("o perfil AppContainer só pode ser aberto uma vez")
            api = _api()
            sid = C.c_void_p()
            _check_hresult(api.create_profile(self.name, "Lia Studio", "Lia Studio disposable execution", None, 0,
                                              C.byref(sid)), "CreateAppContainerProfile")
            try:
                self._sid_text = _sid_string(api, sid)
            except BaseException:
                api.free_sid(sid)
                _check_hresult(api.delete_profile(self.name), "DeleteAppContainerProfile")
                raise
            self._sid = sid
            self._used = True
        return self

    def close(self):
        """Remove exactly this profile after all processes using it have been reaped."""
        with self._lock:
            if self._sid is None:
                return
            api = _api()
            _check_hresult(api.delete_profile(self.name), "DeleteAppContainerProfile")
            api.free_sid(self._sid)
            self._sid = self._sid_text = None

    def __exit__(self, *_):
        self.close()

    def create_suspended(self, argv, cwd, env, *, stdin, stdout, stderr, job):
        """Create a verified suspended process already associated with the supplied Job."""
        if (not argv or not Path(argv[0]).is_absolute() or Path(argv[0]).suffix.casefold() != ".exe"
                or not Path(cwd).is_absolute()):
            raise ValueError("o executável e a pasta do AppContainer devem ser absolutos")
        if any("\0" in argument for argument in argv) or "\0" in str(cwd):
            raise ValueError("caractere nulo em argumento ou pasta do AppContainer")
        if not all(type(handle) is int and handle > 0 for handle in (stdin, stdout, stderr)):
            raise ValueError("o AppContainer exige os três handles explícitos de E/S")
        if type(job) is not int or job <= 0:
            raise ValueError("o AppContainer exige um Job explícito")
        with self._lock:
            if self._sid is None:
                raise RuntimeError("o perfil AppContainer não foi aberto")
            return self._create_suspended(argv, cwd, env, stdin, stdout, stderr, job)

    def _create_suspended(self, argv, cwd, env, stdin, stdout, stderr, job):
        api = _api()
        items = tuple(dict.fromkeys((stdin, stdout, stderr)))
        handles = (W.HANDLE * len(items))(*items)
        jobs = (W.HANDLE * 1)(job)
        security = _SecurityCapabilities(self._sid, None, 0, 0)
        attributes = [(_PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles),
                      (_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, security),
                      (_PROC_THREAD_ATTRIBUTE_JOB_LIST, jobs)]
        if self.least_privileged:
            attributes.append((_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
                               W.DWORD(_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT)))
        size = C.c_size_t()
        if api.init_attributes(None, len(attributes), 0, C.byref(size)) or C.get_last_error() != _ERROR_INSUFFICIENT_BUFFER:
            raise OSError("não foi possível determinar o tamanho dos atributos do AppContainer")
        buffer = C.create_string_buffer(size.value)
        _check_win32(api.init_attributes(buffer, len(attributes), 0, C.byref(size)))
        try:
            for attribute, value in attributes:
                _check_win32(api.update_attributes(buffer, 0, attribute, C.byref(value), C.sizeof(value), None, None))
            startup = _StartupInfoEx()
            startup.startup.cb = C.sizeof(startup)
            startup.startup.flags = _STARTF_USESTDHANDLES
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = stdin, stdout, stderr
            startup.attributes = C.cast(buffer, C.c_void_p)
            command = C.create_unicode_buffer(subprocess.list2cmdline(argv))
            process = _ProcessInformation()
            flags = _CREATE_SUSPENDED | _CREATE_NO_WINDOW | _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT
            _check_win32(api.create_process(argv[0], command, None, None, True, flags, _environment(env), str(cwd),
                                           C.byref(startup), C.byref(process)))
        finally:
            api.delete_attributes(buffer)
        try:
            _verify_token(api, process.process, self._sid, self.sid, self.least_privileged)
        except BaseException:
            from .engine_process import _terminate_startup
            try:
                _terminate_startup(process.process)
            finally:
                _winapi.CloseHandle(process.thread)
                _winapi.CloseHandle(process.process)
            raise
        return process.process, process.thread, process.pid, process.tid
