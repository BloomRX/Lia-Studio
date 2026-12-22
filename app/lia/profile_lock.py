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


def _windows(key):
    # A CLI waiter may finish on another thread. Reserve by the lifetime of
    # the non-inheritable kernel object so any thread can close the handle.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    create = kernel.CreateMutexW
    create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    ctypes.set_last_error(0)
    handle = create(None, False, "Global\\LiaStudioProfile-" + key)
    error = ctypes.get_last_error()
    if not handle:
        raise StorageError("não foi possível reservar o perfil local")
    if error == 183:  # ERROR_ALREADY_EXISTS
        close(handle)
        raise Busy("perfil em uso em outra janela")
    return lambda: close(handle)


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
    release = _windows(key) if os.name == "nt" else _posix(path)
    try:
        if identity(path) != key:
            raise StorageError("a pasta do perfil mudou")
        yield key
    finally:
        release()


def busy(path):
    try:
        with reserve(path):
            return False
    except Busy:
        return True
