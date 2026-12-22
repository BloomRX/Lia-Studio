"""Exclusão entre processos pela identidade da pasta, sem escrever no perfil."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
import os
import stat

from . import godot
from .storage import StorageError


class Busy(StorageError):
    pass


def identity(path):
    try:
        info = godot._local_path(path).lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_ino:
            return f"{info.st_dev:x}-{info.st_ino:x}"
    except OSError:
        pass
    raise StorageError("perfil local indisponível")


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _windows(key, path):
    # A CLI waiter may finish on another thread. Reserve by the lifetime of
    # the non-inheritable kernel object so any thread can close the handle.
    kernel = _kernel()
    create = kernel.CreateMutexW
    create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    ctypes.set_last_error(0)
    handle = create(None, False, "Global\\LiaStudioProfile-" + key)
    error = ctypes.get_last_error()
    if not handle:
        raise StorageError("não foi possível reservar o perfil local")
    if error == 183:  # ERROR_ALREADY_EXISTS
        close(handle)
        raise Busy("perfil em uso em outra janela")
    try:
        pin = kernel.CreateFileW
        pin.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        pin.restype = wintypes.HANDLE
        # OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT. Allow CLI
        # reads/writes but never share DELETE (rename or replacement).
        # FILE_LIST_DIRECTORY participates in sharing checks. An attributes-only
        # handle does not prevent the directory from being renamed on Windows.
        folder = pin(str(path), 0x01, 1 | 2, None, 3, 0x02200000, None)
        if folder in (None, wintypes.HANDLE(-1).value):
            raise StorageError("não foi possível proteger a pasta do perfil")
    except BaseException:
        close(handle)
        raise

    def release():
        close(folder)
        close(handle)

    return release


def _posix(path):
    import fcntl
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Busy("perfil em uso em outra janela") from None
    except BaseException:
        os.close(fd)
        raise
    return lambda: os.close(fd)


@contextmanager
def reserve(path, expected=None):
    key = identity(path)
    if expected is not None and expected != key:
        raise StorageError("a pasta do perfil mudou")
    release = _windows(key, path) if os.name == "nt" else _posix(path)
    try:
        if identity(path) != key:
            raise StorageError("a pasta do perfil mudou")
        yield key
    finally:
        release()


def busy(path):
    if os.name == "nt":
        kernel = _kernel()
        query = kernel.OpenMutexW
        query.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
        query.restype = wintypes.HANDLE
        handle = query(0x00100000, False, "Global\\LiaStudioProfile-" + identity(path))
        if not handle:
            if ctypes.get_last_error() == 2:  # ERROR_FILE_NOT_FOUND
                return False
            raise StorageError("não foi possível consultar a reserva do perfil")
        kernel.CloseHandle(handle)
        return True
    try:
        with reserve(path):
            return False
    except Busy:
        return True
