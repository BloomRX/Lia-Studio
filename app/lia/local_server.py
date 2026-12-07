"""One Studio server per local store, with discovery via its live file lock."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import subprocess

from .storage import StorageError

LOCK_NAME = ".lia-server"
MAX_INFO = 512
OWNER_VERIFIER = ".lia-owner-verifier"
OWNER_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def enroll_owner(root):
    token = secrets.token_urlsafe(32)
    with claim(root, ("127.0.0.1", 0)):
        path = root / OWNER_VERIFIER
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise StorageError("este armazenamento já tem uma credencial do proprietário") from None
        with os.fdopen(fd, "wb") as stream:
            stream.write(hashlib.sha256(token.encode("ascii")).hexdigest().encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
    return token


def owner_verifier(root):
    path = root / OWNER_VERIFIER
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_size != 64
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise StorageError("verificador local do proprietário inválido")
    with path.open("rb") as stream:
        value = stream.read(65)
    if not re.fullmatch(rb"[0-9a-f]{64}", value):
        raise StorageError("verificador local do proprietário inválido")
    return value


def owner_authorized(header, verifier):
    scheme, _, token = (header or "").partition(" ")
    return bool(verifier and scheme == "Bearer" and OWNER_TOKEN.fullmatch(token)
                and hmac.compare_digest(hashlib.sha256(token.encode("ascii")).hexdigest().encode("ascii"), verifier))


def source_revision(root):
    """Snapshot once per server startup. Packaged installs without Git report unknown."""
    identity = {"revision": None, "revision_dirty": None}
    if not (root / ".git").exists():
        return identity
    prefix = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root)]
    from .engine_process import build_env
    try:
        head = subprocess.run([*prefix, "rev-parse", "HEAD"], capture_output=True, check=True,
                              timeout=3, env=build_env()).stdout.strip()
        if re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", head):
            identity["revision"] = head.decode("ascii")
        status = subprocess.run([*prefix, "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                                check=True, timeout=3, env=build_env()).stdout
        identity["revision_dirty"] = bool(status.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return identity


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
