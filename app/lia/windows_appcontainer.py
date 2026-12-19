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
import re
import stat
import struct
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
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 4
_LABEL_SECURITY_INFORMATION = 0x10
_ACL_SIZE_INFORMATION = 2
_LOW_DIRECTORY_LABEL = "(ML;OICI;NW;;;LW)"
_READ_CONTROL = 0x20000
_FILE_READ_DATA = 1  # FILE_LIST_DIRECTORY on directories
_FILE_READ_ATTRIBUTES = 0x80
_FILE_SHARE_READ = 1
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ID_BOTH_DIRECTORY_INFO = 10
_FILE_ID_BOTH_DIRECTORY_RESTART_INFO = 11
_ERROR_NO_MORE_FILES = 18
# FILE_ID_BOTH_DIR_INFO up to FileName: NextEntryOffset, FileNameLength, FileId.
_DIRECTORY_RECORD = struct.Struct("<I56xI32xQ")
_MAX_TREE_ENTRIES = 200_000
_MAX_WORKSPACE_HANDLES = 250_000  # All trees together, including ancestors.
_INVALID_COMPONENT = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*\ud800-\udfff]')
_DEVICE_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³]) *(?:\.|$)",
                          re.IGNORECASE | re.ASCII)


class _SecurityAttributes(C.Structure):
    _fields_ = [("length", W.DWORD), ("descriptor", C.c_void_p), ("inherit", W.BOOL)]


class _SecurityCapabilities(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("capabilities", C.c_void_p), ("count", W.DWORD), ("reserved", W.DWORD)]


class _GenericMapping(C.Structure):
    _fields_ = [("read", W.DWORD), ("write", W.DWORD), ("execute", W.DWORD), ("all", W.DWORD)]


class _AclSize(C.Structure):
    _fields_ = [("count", W.DWORD), ("used", W.DWORD), ("free", W.DWORD)]


class _FileInfo(C.Structure):
    """BY_HANDLE_FILE_INFORMATION."""
    _fields_ = [
        ("attributes", W.DWORD), ("created", W.FILETIME), ("accessed", W.FILETIME),
        ("written", W.FILETIME), ("volume", W.DWORD), ("size_high", W.DWORD),
        ("size_low", W.DWORD), ("links", W.DWORD), ("index_high", W.DWORD), ("index_low", W.DWORD),
    ]

    @property
    def identity(self):
        return self.volume, (self.index_high << 32) | self.index_low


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
        self.sid_length = _bind(security, "GetLengthSid", W.DWORD, pointer)
        self.create_directory = _bind(kernel, "CreateDirectoryW", W.BOOL, W.LPCWSTR, C.POINTER(_SecurityAttributes))
        self.file_info = _bind(kernel, "GetFileInformationByHandle", W.BOOL, W.HANDLE, C.POINTER(_FileInfo))
        self.directory_info = _bind(kernel, "GetFileInformationByHandleEx", W.BOOL,
                                    W.HANDLE, C.c_int, pointer, W.DWORD)
        self.final_path = _bind(kernel, "GetFinalPathNameByHandleW", W.DWORD,
                                W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD)
        self.get_security = _bind(security, "GetSecurityInfo", W.DWORD, W.HANDLE, W.DWORD, W.DWORD,
                                  pointer, pointer, C.POINTER(pointer), C.POINTER(pointer), C.POINTER(pointer))
        self.descriptor_text = _bind(security, "ConvertSecurityDescriptorToStringSecurityDescriptorW", W.BOOL,
                                     pointer, W.DWORD, W.DWORD, C.POINTER(pointer), pointer)
        self.acl_info = _bind(security, "GetAclInformation", W.BOOL, pointer, C.POINTER(_AclSize), W.DWORD, W.DWORD)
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


def _check_component(name):
    if (not name or name.endswith((" ", ".")) or _INVALID_COMPONENT.search(name) or _DEVICE_NAME.match(name)):
        raise StorageError("nome não canônico na árvore do AppContainer")


def _directory_entries(handle, buffer):
    """Get names and IDs together from the pinned parent, without reopening each entry for stat."""
    query = _api().directory_info
    mode = _FILE_ID_BOTH_DIRECTORY_RESTART_INFO
    while query(handle, mode, buffer, len(buffer)):
        mode = _FILE_ID_BOTH_DIRECTORY_INFO
        offset = 0
        while True:
            step, size, index = _DIRECTORY_RECORD.unpack_from(buffer, offset)
            start = offset + _DIRECTORY_RECORD.size
            end = offset + step if step else len(buffer)
            if (not size or size % 2 or start + size > end
                    or step and (step % 8 or end + _DIRECTORY_RECORD.size > len(buffer))):
                raise StorageError("registro de diretório inválido na árvore do AppContainer")
            try:
                name = buffer[start:start + size].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise StorageError("nome inválido na árvore do AppContainer") from exc
            # Native directory queries include the two navigation records.
            if name not in (".", ".."):
                yield name, index
            if not step:
                break
            offset = end
    error = C.get_last_error()
    if error != _ERROR_NO_MORE_FILES:
        raise C.WinError(error)


class _WorkspaceHandles:
    """Pin every component while icacls operates by name. Never inherit these handles."""

    def __init__(self):
        self._handles = {}
        self._final_path = C.create_unicode_buffer(32768)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        while self._handles:
            _winapi.CloseHandle(self._handles.popitem()[1])

    def open(self, name, *, existing=False):
        if not re.match(r"^[A-Za-z]:\\", name):
            raise StorageError("caminho local inválido na árvore do AppContainer")
        if len(name) > 3:
            for component in name[3:].split("\\"):
                _check_component(component)
        return self._pin(name, existing)

    def child(self, parent, component, index, volume, *, existing):
        _check_component(component)
        if parent not in self._handles or not index:
            raise StorageError("identidade ausente na árvore do AppContainer")
        name = parent + "\\" + component
        handle, info = self._pin(name, existing)
        if info.identity != (volume, index):
            raise StorageError("a identidade da entrada do AppContainer mudou durante a enumeração")
        return name, handle, info

    def _pin(self, name, existing):
        handle = self._handles.get(name)
        if handle is None:
            if existing:
                raise OSError("a árvore do AppContainer mudou durante a operação de ACL")
            if len(self._handles) >= _MAX_WORKSPACE_HANDLES:
                raise StorageError("limite de handles da área do AppContainer excedido")
            extended = "\\\\?\\" + name
            # Data/list access makes Windows enforce sharing against rename and
            # delete. Security changes (WRITE_DAC/WRITE_OWNER) remain possible.
            handle = _winapi.CreateFile(
                extended, _READ_CONTROL | _FILE_READ_ATTRIBUTES | _FILE_READ_DATA, _FILE_SHARE_READ, 0,
                _OPEN_EXISTING, _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, 0,
            )
            try:
                # Compare the normalized spelling exactly, including case. Check once per pin.
                length = _api().final_path(handle, self._final_path, len(self._final_path), 0)
                if not 0 < length < len(self._final_path) or self._final_path.value != extended:
                    raise StorageError("caminho final diferente do enumerado na árvore do AppContainer")
                self._handles[name] = handle
            except BaseException:
                _winapi.CloseHandle(handle)
                raise
        info = _FileInfo()
        _check_win32(_api().file_info(handle, C.byref(info)))
        directory = bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
        if info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not directory and info.links != 1:
            raise StorageError("a árvore do AppContainer não pode conter links, junctions ou hardlinks")
        return handle, info

    def directory(self, path):
        for component in (*reversed(path.parents), path):
            handle, info = self.open(str(component))
            if not info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY or not info.identity[1]:
                raise OSError("não foi possível identificar o diretório da ACL do AppContainer")
        return handle, info.identity


def _low_integrity(path, handle, *, directory):
    """Read only the mandatory label. Require no-write-up and directory inheritance."""
    api = _api()
    descriptor, text = C.c_void_p(), C.c_void_p()
    error = api.get_security(handle, _SE_FILE_OBJECT, _LABEL_SECURITY_INFORMATION,
                             None, None, None, None, C.byref(descriptor))
    if error:
        raise OSError(f"falha ao consultar a integridade de {path} (Win32 {error})")
    try:
        if not api.descriptor_text(descriptor, 1, _LABEL_SECURITY_INFORMATION, C.byref(text), None):
            raise OSError(f"falha ao ler a integridade de {path} (Win32 {C.get_last_error()})")
        # Ignore SACL control flags, but require exactly one effective label.
        _, start, body = C.wstring_at(text).partition("(")
        label = start + body
        if directory:
            return label in (_LOW_DIRECTORY_LABEL, "(ML;OICIID;NW;;;LW)")
        return label in ("(ML;;NW;;;LW)", "(ML;ID;NW;;;LW)")
    finally:
        if text:
            api.local_free(text)
        api.local_free(descriptor)


def create_work_directory(path: Path) -> None:
    """Create only a fresh disposable work directory, inheriting the parent's DACL."""
    from . import godot

    godot._local_path(path.parent)
    api = _api()
    descriptor = C.c_void_p()
    # Setting an existing object's label needs WRITE_OWNER. A creator with
    # Modify may have WRITE_DAC as owner but still lack WRITE_OWNER.
    if not api.security_descriptor("S:" + _LOW_DIRECTORY_LABEL, 1, C.byref(descriptor), None):
        raise OSError(f"falha ao preparar a integridade baixa de {path} (Win32 {C.get_last_error()})")
    try:
        attributes = _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, False)
        if not api.create_directory(str(path), C.byref(attributes)):
            raise OSError(f"falha ao criar {path} com integridade baixa (Win32 {C.get_last_error()})")
    finally:
        api.local_free(descriptor)
    with _WorkspaceHandles() as handles:
        handle, _ = handles.directory(godot._local_path(path))
        if not _low_integrity(path, handle, directory=True):
            raise OSError(f"integridade baixa não confirmada ao criar {path}")


def _check_workspace_tree(folder: Path, handles, is_cancelled=None, *, check_entry=None, expected=None) -> int:
    seen = set()
    buffer = C.create_string_buffer(64 * 1024)
    try:
        root, info = handles.open(str(folder), existing=expected is not None)
        volume = info.volume
        pending = [(str(folder), root)]
        while pending:
            parent, parent_handle = pending.pop()
            for component, index in _directory_entries(parent_handle, buffer):
                if is_cancelled and is_cancelled():
                    raise StorageError("preparação do AppContainer cancelada")
                if len(seen) >= _MAX_TREE_ENTRIES:
                    raise StorageError("limite de entradas da árvore do AppContainer excedido")
                if index in seen:
                    raise StorageError("identidade duplicada na árvore do AppContainer")
                seen.add(index)
                name, handle, info = handles.child(parent, component, index, volume, existing=expected is not None)
                directory = bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
                if directory:
                    pending.append((name, handle))
                if check_entry:
                    check_entry(name, handle, directory=directory)
        if expected is not None and len(seen) != expected:
            raise StorageError("a árvore do AppContainer mudou durante a operação de ACL")
    except OSError as exc:
        raise StorageError(f"falha ao verificar a árvore do AppContainer em {folder} ({exc})") from exc
    return len(seen)


def _acl_timeout(entries: int, *, revoke=False) -> int:
    # Inheritance costs one security update per object, regardless of file size.
    # Allow 10 ms per descendant and extra time for cleanup, capped per command.
    return min(900, (60 if revoke else 30) + (entries + 99) // 100)


def _workspace_acl(path, operation, value, *, entries, is_cancelled=None):
    from . import engine_process, godot

    system = C.create_unicode_buffer(1024)
    length = _api().system_directory(system, len(system))
    if not 0 < length < len(system):
        raise OSError(f"diretório do icacls indisponível para {operation} em {path}")
    icacls = godot._executable(str(Path(system.value) / "icacls.exe"))
    timeout = _acl_timeout(entries, revoke=operation == "/remove:g")

    def check_cancelled():
        if is_cancelled():
            raise StorageError("preparação do AppContainer cancelada")

    if is_cancelled:
        check_cancelled()
    try:
        result = engine_process.run_command([str(icacls), str(godot._local_path(path)), operation, value, "/L"],
                                            cwd=icacls.parent, env=engine_process.child_env(engine_process.build_env()),
                                            timeout=timeout,
                                            on_windows_tick=check_cancelled if is_cancelled else None)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"icacls {operation} em {path} excedeu o prazo de {timeout} s") from exc
    except OSError as exc:
        raise OSError(f"falha ao executar icacls {operation} em {path} ({exc})") from exc
    if result.returncode:
        detail = ""
        if result.returncode == 5:
            right = "WRITE_OWNER" if operation == "/setintegritylevel" else "WRITE_DAC"
            detail = f", acesso negado (verifique {right})"
        raise OSError(f"icacls {operation} em {path} falhou com código {result.returncode}{detail}")


def _ensure_work_integrity(work, entries, is_cancelled, handles):
    # Legacy callers may supply an existing, unlabelled directory.
    handle, _ = handles.directory(work)
    if not _low_integrity(work, handle, directory=True):
        _workspace_acl(work, "/setintegritylevel", "(OI)(CI)L", entries=entries, is_cancelled=is_cancelled)
        if not _low_integrity(work, handle, directory=True):
            raise OSError(f"integridade baixa não confirmada após /setintegritylevel em {work}")

    def verify(path, handle, *, directory):
        if not _low_integrity(path, handle, directory=directory):
            raise OSError(f"falha na herança de integridade baixa em {path}")

    return _check_workspace_tree(work, handles, is_cancelled, check_entry=verify)


def _verify_revocation(profile, path, handles, *, entries=None):
    """Check the pinned object and every descendant of an inheritable grant."""
    api = _api()
    sid = C.string_at(profile._sid, api.sid_length(profile._sid))

    def check_entry(name, handle, *, directory):
        descriptor, dacl = C.c_void_p(), C.c_void_p()
        error = api.get_security(handle, _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION, None, None,
                                 C.byref(dacl), None, C.byref(descriptor))
        if error:
            raise C.WinError(error)
        try:
            if not dacl:
                raise OSError("DACL ausente na área do AppContainer")
            size = _AclSize()
            _check_win32(api.acl_info(dacl, C.byref(size), C.sizeof(size), _ACL_SIZE_INFORMATION))
            # Search only occupied bytes. A matching package SID in any ACE
            # prevents reuse, even if the parent grant has already disappeared.
            if sid in C.string_at(dacl, size.used):
                raise OSError("a DACL ainda contém o SID do AppContainer")
        finally:
            api.local_free(descriptor)

    handle, _ = handles.open(str(path), existing=True)
    check_entry(path, handle, directory=True)
    if entries is not None:
        _check_workspace_tree(path, handles, check_entry=check_entry, expected=entries)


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
    with profile._workspace_lock, _WorkspaceHandles() as handles:
        sid = f"*{profile.sid}"
        if profile._workspace is not None:
            raise OSError("o perfil AppContainer já tem uma área de trabalho preparada")
        counts = {}
        handles.directory(root)
        for index, tree in enumerate(trees):
            if any(tree.is_relative_to(other) or other.is_relative_to(tree) for other in trees[:index]):
                raise StorageError("as árvores de escrita e de leitura do AppContainer devem ser separadas")
            handles.directory(tree)
            counts[tree] = _check_workspace_tree(tree, handles, is_cancelled)
        profile._workspace = (root, work, *read_only)
        package_temp = home
        for name in ("Packages", profile.name.casefold(), "AC", "Temp"):
            package_temp /= name
            package_temp.mkdir(exist_ok=True)
            handles.directory(godot._local_path(package_temp))

        counts[work] = _ensure_work_integrity(work, counts[work], is_cancelled, handles)
        counts[root] = sum(counts.values())
        grants = [(root, "(RX)")]
        grants.extend((tree, "(OI)(CI)(RX)") for tree in read_only)
        grants.append((work, "(OI)(CI)(M)"))
        try:
            for path, permissions in grants:
                # Even a failed ACL command can have applied part of the change.
                _, identity = handles.directory(path)
                profile._workspace_grants[path] = identity
                _workspace_acl(path, "/grant:r", f"{sid}:{permissions}", entries=counts[path],
                               is_cancelled=is_cancelled)
                if path != root:
                    _check_workspace_tree(path, handles, is_cancelled, expected=counts[path])
        except TimeoutError:
            # Also roll back for disposable callers without a release callback.
            _release_grants(profile, root, handles)
            raise
        return package_temp


def release_workspace(profile: Profile, root: Path, work: Path, *read_only: Path) -> None:
    """Revoke the recorded package grants after its Jobs exit, before closing the profile.

    The caller keeps exclusive access until release completes. If cleanup
    fails, quarantine the root until cleanup can be confirmed. The writable
    tree remains disposable and keeps its low integrity label.
    """
    with profile._workspace_lock:
        if profile._workspace is None:
            return
        if profile._workspace != (root, work, *read_only):
            raise OSError("a liberação da ACL exige o escopo preparado do mesmo AppContainer")
        with _WorkspaceHandles() as handles:
            _release_grants(profile, root, handles)


def _release_grants(profile, root, handles):
    """Called under the workspace lock, including on preparation timeout."""
    from . import godot

    sid = f"*{profile.sid}"
    counts = {}
    try:
        for path, identity in profile._workspace_grants.items():
            _, current = handles.directory(godot._local_path(path))
            if current != identity:
                raise OSError("o diretório da ACL do AppContainer mudou")
            if path != root:
                counts[path] = _check_workspace_tree(path, handles)
    except (OSError, StorageError) as exc:
        raise OSError(f"a área do AppContainer mudou ou está inacessível ({exc}), preserve a área em quarentena") from exc
    counts[root] = sum(counts.values())

    failure = None
    for path in reversed(tuple(profile._workspace_grants)):
        try:
            try:
                _workspace_acl(path, "/remove:g", sid, entries=counts[path])
            except TimeoutError as exc:
                # One bounded cleanup retry after the supervisor reaped icacls.
                # Report the timeout even if the retry removes the last ACE.
                failure = failure or exc
                _workspace_acl(path, "/remove:g", sid, entries=counts[path])
            # Root has RX only. Each inheritable tree is checked exactly once,
            # including outputs created since preparation, even on clean exit.
            _verify_revocation(profile, path, handles, entries=None if path == root else counts[path])
        except (OSError, StorageError) as exc:
            failure = failure or exc
        else:
            del profile._workspace_grants[path]
    if failure is not None:
        raise OSError(f"falha na revogação das ACLs do AppContainer ({failure}), preserve a área em quarentena") from failure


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
            if env is None:
                raise ValueError("informe explicitamente o ambiente do AppContainer")
            return self._create_suspended(argv, cwd, windows_process_launch.child_env(env), stdin, stdout, stderr, job)

    def _create_suspended(self, argv, cwd, env, stdin, stdout, stderr, job):
        api = _api()
        attributes = [(_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, _SecurityCapabilities(self._sid, None, 0, 0))]
        if self.least_privileged:
            attributes.append((_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
                               W.DWORD(_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT)))
        process, thread, pid, tid = windows_process_launch.create_suspended(
            argv, cwd, windows_process_launch.child_env(env), job=job, window=_CREATE_NO_WINDOW,
            stdio=(stdin, stdout, stderr), security=attributes,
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
