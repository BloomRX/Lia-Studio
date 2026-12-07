"""One Studio server per local store, with discovery via its live file lock."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import os
import stat

from .storage import StorageError

LOCK_NAME = ".lia-server"
MAX_INFO = 512


def _file(root, *, create):
    path = root / LOCK_NAME
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        before = path.lstat()
    except FileNotFoundError:
        if not create:
            return None
        before = None
    if before is not None and (not stat.S_ISREG(before.st_mode)
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise StorageError("registro local do serviço inválido")
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    stream = os.fdopen(fd, "r+b", buffering=0)
    if path.is_symlink() or not stat.S_ISREG(os.fstat(fd).st_mode):
        stream.close()
        raise StorageError("registro local do serviço inválido")
    return stream


def _acquire(stream):
    stream.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        return False
    return True


def _release(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def active(root):
    stream = _file(root, create=False)
    if stream is None:
        return False, None
    with stream:
        if _acquire(stream):
            _release(stream)
            return False, None
        stream.seek(1)
        content = stream.read(MAX_INFO + 1)
        try:
            info = json.loads(content) if len(content) <= MAX_INFO else None
        except ValueError:
            info = None
        if not isinstance(info, dict) or info.keys() != {"host", "port"} or type(info["port"]) is not int:
            info = None
        return True, info


@contextmanager
def claim(root, address):
    root.mkdir(parents=True, exist_ok=True)
    with _file(root, create=True) as stream:
        if not _acquire(stream):
            raise StorageError("já existe um Studio ativo para este armazenamento")
        try:
            host, port = address
            stream.seek(1)
            stream.write(json.dumps({"host": host, "port": port}).encode("ascii"))
            stream.truncate()
            yield
        finally:
            stream.truncate(0)
            _release(stream)
