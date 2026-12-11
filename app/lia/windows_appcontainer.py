"""Launch suspended Windows processes in a per-run AppContainer.

The caller owns the disposable filesystem and the Job. It resumes the verified
child and closes the profile only after the Job is reaped.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from contextlib import ExitStack
from functools import lru_cache
import os
from pathlib import Path
import stat
import subprocess
from threading import Lock
import uuid

from . import windows_process_launch
from .storage import StorageError
from .windows_process_launch import bind as _bind, check_win32 as _check_win32

if os.name == "nt":
    import _winapi

_CREATE_NO_WINDOW = 0x08000000
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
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


class _SecurityCapabilities(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("capabilities", C.c_void_p), ("count", W.DWORD), ("reserved", W.DWORD)]


class _GenericMapping(C.Structure):
    _fields_ = [("read", W.DWORD), ("write", W.DWORD), ("execute", W.DWORD), ("all", W.DWORD)]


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
        self.system_directory = _bind(kernel, "GetSystemDirectoryW", W.UINT, W.LPWSTR, W.UINT)
        self.equal_sid = _bind(security, "EqualSid", W.BOOL, pointer, pointer)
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


def _reject_workspace_links(folder: Path, is_cancelled=None):
    pending = [folder]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if is_cancelled and is_cancelled():
                        raise StorageError("preparação do AppContainer cancelada")
                    info = os.stat(entry.path, follow_symlinks=False)
                    if (stat.S_ISLNK(info.st_mode)
                            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            or stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
                        raise StorageError("a árvore do AppContainer não pode conter links, junctions ou hardlinks")
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
    except OSError as exc:
        raise StorageError("não foi possível verificar a árvore descartável do AppContainer") from exc


def _workspace_acl(path, *args):
    from . import engine_process, godot

    system = C.create_unicode_buffer(1024)
    length = _api().system_directory(system, len(system))
    if not 0 < length < len(system):
        raise OSError("diretório do icacls do Windows indisponível")
    icacls = godot._executable(str(Path(system.value) / "icacls.exe"))
    try:
        result = engine_process.run_command([str(icacls), str(godot._local_path(path)), *args, "/L"],
                                            cwd=icacls.parent, env=engine_process.build_env(), timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise OSError("a alteração da ACL do AppContainer excedeu o prazo") from exc
    if result.returncode:
        raise OSError(f"não foi possível alterar a ACL do AppContainer (icacls {result.returncode})")


def _directory_identity(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise OSError("não foi possível identificar o diretório da ACL do AppContainer")
    return info.st_dev, info.st_ino


def prepare_workspace(profile: Profile, root: Path, work: Path, home: Path, *read_only: Path, is_cancelled=None) -> Path:
    """Set ACLs on a caller-owned disposable tree before launching contained code.

    The caller must prevent concurrent writes during preparation. A reusable
    root requires release_workspace even after a partial preparation failure.
    """
    from . import godot

    root, work, home = (godot._local_path(path) for path in (root, work, home))
    read_only = tuple(godot._local_path(path) for path in read_only)
    trees = (work, *read_only)
    if root.parent == root or not all(path.is_dir() for path in (root, home, *trees)):
        raise StorageError("informe diretórios locais em uma raiz descartável do AppContainer")
    if not all(root in tree.parents for tree in trees) or not home.is_relative_to(work):
        raise StorageError("as árvores devem ficar dentro da raiz descartável e o home dentro da árvore de trabalho")
    for index, tree in enumerate(trees):
        if any(tree.is_relative_to(other) or other.is_relative_to(tree) for other in trees[:index]):
            raise StorageError("as árvores de escrita e de leitura do AppContainer devem ser separadas")
        _reject_workspace_links(tree, is_cancelled)

    with profile._workspace_lock:
        sid = f"*{profile.sid}"
        if profile._workspace is not None:
            raise OSError("o perfil AppContainer já tem uma área de trabalho preparada")
        profile._workspace = (root, work, *read_only)
        package_temp = home
        for name in ("Packages", profile.name.casefold(), "AC", "Temp"):
            package_temp /= name
            package_temp.mkdir(exist_ok=True)
            godot._local_path(package_temp)

        grants = [(root, "(RX)")]
        grants.extend((tree, "(OI)(CI)(RX)") for tree in read_only)
        grants.append((work, "(OI)(CI)(M)"))
        for path, permissions in grants:
            if is_cancelled and is_cancelled():
                raise StorageError("preparação do AppContainer cancelada")
            # Even a failed ACL command can have applied part of the change.
            profile._workspace_grants[path] = _directory_identity(godot._local_path(path))
            _workspace_acl(path, "/grant:r", f"{sid}:{permissions}")
        _workspace_acl(work, "/setintegritylevel", "(OI)(CI)L")
        return package_temp


def release_workspace(profile: Profile, root: Path, work: Path, *read_only: Path) -> None:
    """Revoke the recorded package grants after its Jobs exit, before closing the profile.

    The caller keeps exclusive access until release completes. If cleanup
    fails, quarantine the root until cleanup can be confirmed. The writable
    tree remains disposable and keeps its low integrity label.
    """
    from . import godot

    with profile._workspace_lock:
        sid = f"*{profile.sid}"
        if profile._workspace is None:
            return
        if profile._workspace != (root, work, *read_only):
            raise OSError("a liberação da ACL exige o escopo preparado do mesmo AppContainer")
        try:
            for path, identity in profile._workspace_grants.items():
                if _directory_identity(godot._local_path(path)) != identity:
                    raise OSError("o diretório da ACL do AppContainer mudou")
                if path != root:
                    _reject_workspace_links(path)
        except StorageError as exc:
            raise OSError("a área do AppContainer mudou durante a execução") from exc

        failure = None
        for path in reversed(tuple(profile._workspace_grants)):
            try:
                _workspace_acl(path, "/remove:g", sid)
            except (OSError, StorageError) as exc:
                failure = failure or exc
            else:
                del profile._workspace_grants[path]
        if failure is not None:
            raise OSError("não foi possível revogar todas as ACLs do AppContainer; preserve a área em quarentena") from failure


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
        self._workspace_lock = Lock()
        self._workspace: tuple[Path, ...] | None = None
        self._workspace_grants: dict[Path, tuple[int, int]] = {}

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
        with self._workspace_lock, self._lock:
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
        attributes = [(_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, _SecurityCapabilities(self._sid, None, 0, 0))]
        if self.least_privileged:
            attributes.append((_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
                               W.DWORD(_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT)))
        if env is None:
            raise ValueError("informe explicitamente o ambiente do AppContainer")
        process, thread, pid, tid = windows_process_launch.create_suspended(
            argv, cwd, env, job=job, window=_CREATE_NO_WINDOW, stdio=(stdin, stdout, stderr), security=attributes,
        )
        try:
            _verify_token(api, process, self._sid, self.sid, self.least_privileged)
        except BaseException:
            from .engine_process import _terminate_startup
            try:
                _terminate_startup(process)
            finally:
                _winapi.CloseHandle(thread)
                _winapi.CloseHandle(process)
            raise
        return process, thread, pid, tid
