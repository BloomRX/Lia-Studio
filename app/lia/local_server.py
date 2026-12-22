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
import sys
import tempfile

from .env_contract import Profile, env_for, redact
from .storage import StorageError, _root_key, _validate_root

LOCK_NAME = ".lia-server"
MAX_INFO = 512
OWNER_VERIFIER = ".lia-owner-verifier"
_OWNER_TOKEN_LENGTH = 43
OWNER_TOKEN = re.compile(rf"[A-Za-z0-9_-]{{{_OWNER_TOKEN_LENGTH}}}\Z")
OWNER_GENERATION = re.compile(r"[0-9a-f]{32}\Z")
_OWNER_DIGEST = re.compile(rb"[0-9a-f]{64}\Z")
_OWNER_TOKEN_RUN = re.compile(rf"[A-Za-z0-9_-]{{{_OWNER_TOKEN_LENGTH},}}")


def _digest_owner_token(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest().encode("ascii")


def enroll_owner(root):
    token = secrets.token_urlsafe(32)
    with claim(root, ("127.0.0.1", 0)) as check_root:
        check_root()
        _create_verifier(root, _digest_owner_token(token))
    return token


def _create_verifier(root, data):
    try:
        fd = os.open(root / OWNER_VERIFIER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise StorageError("este armazenamento já tem uma credencial do proprietário; use --reset-owner se a perdeu") from None
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def ensure_desktop_owner(root):
    """Under the runtime's exclusive claim. Never return or retain a new bearer."""
    credential = owner_credential(root)
    if credential is None:
        # A fresh generation also invalidates grants orphaned by a missing verifier.
        record = {"version": 2, "generation": secrets.token_hex(16),
                  "verifier": _digest_owner_token(secrets.token_urlsafe(32)).decode("ascii")}
        # Empty, generation-specific marker. Older servers ignore it and a reset
        # (including one by an old server) automatically supersedes it.
        _desktop_marker(root, record["generation"]).touch(exist_ok=False)
        _create_verifier(root, json.dumps(record).encode("ascii"))
        credential = owner_credential(root)
    if credential is None:
        raise StorageError("verificador local do proprietário ausente")
    return credential


def _desktop_marker(root, generation):
    return root / (".lia-owner-desktop-" + generation)


def _owner_file(root):
    path = root / OWNER_VERIFIER
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise StorageError("verificador local do proprietário inválido")
    return path, info


def owner_credential(root, *, terminal=False):
    """Desktop enrollment uses v2 with a discarded bearer. Read earlier v3 builds too."""
    found = _owner_file(root)
    if found is None:
        return None
    path, info = found
    if not 0 < info.st_size <= MAX_INFO:
        raise StorageError("verificador local do proprietário inválido")
    with path.open("rb") as stream:
        value = stream.read(MAX_INFO + 1)
    if _OWNER_DIGEST.fullmatch(value):
        return value, None
    try:
        record = json.loads(value)
    except (ValueError, RecursionError):
        raise StorageError("verificador local do proprietário inválido") from None
    if (len(value) > MAX_INFO or type(record) is not dict or record.keys() != {"version", "verifier", "generation"}
            or type(record["version"]) is not int or record["version"] not in (2, 3)
            or not isinstance(record["verifier"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", record["verifier"])
            or not isinstance(record["generation"], str) or not OWNER_GENERATION.fullmatch(record["generation"])):
        raise StorageError("verificador local do proprietário inválido")
    if terminal and (record["version"] == 3 or _desktop_marker(root, record["generation"]).exists()):
        return None
    return record["verifier"].encode("ascii"), record["generation"]


def owner_verifier(root, *, terminal=False):
    credential = owner_credential(root, terminal=terminal)
    return credential[0] if credential else None


def reset_owner(root, *, confirm):
    """Rotate offline under the existing storage lock, only after Windows verifies its owner."""
    if os.name != "nt":
        raise StorageError("a redefinição local exige Windows 11 com Windows Hello")
    from . import windows_consent
    with claim(root, ("127.0.0.1", 0)) as check_root:
        found = _owner_file(root)
        if found is None:
            raise StorageError("este armazenamento ainda não tem credencial; use --init-owner")
        path, original = found
        windows_consent.require_current_file_owner(path)
        if not confirm():
            raise StorageError("redefinição cancelada")
        windows_consent.verify_at_desktop("Lia Studio: redefinir a credencial do proprietário e suspender autorizações anteriores.")
        check_root()
        current = _owner_file(root)
        if current is None or current[1] != original or current[1].st_mtime_ns != original.st_mtime_ns:
            raise StorageError("o verificador mudou durante a confirmação; revise o armazenamento e repita")
        windows_consent.require_current_file_owner(path)
        token = secrets.token_urlsafe(32)
        replacement = {"version": 2, "verifier": _digest_owner_token(token).decode("ascii"),
                       "generation": secrets.token_hex(16)}
        temporary = None
        try:
            check_root()
            with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=root, prefix=".lia-owner-", delete=False) as stream:
                temporary = stream.name
                json.dump(replacement, stream)
                stream.flush()
                os.fsync(stream.fileno())
            check_root()
            os.replace(temporary, path)
        finally:
            if temporary is not None and os.path.exists(temporary):
                check_root()
                os.unlink(temporary)
        return token


def owner_authorized(header, verifier):
    scheme, _, token = (header or "").partition(" ")
    return bool(verifier and scheme == "Bearer" and OWNER_TOKEN.fullmatch(token)
                and hmac.compare_digest(_digest_owner_token(token), verifier))


def contains_owner_token(value, verifier):
    """Recognize the current credential in inherited input without retaining it."""
    return next(owner_token_spans(value, verifier), None) is not None


def owner_token_spans(value, verifier):
    if not verifier:
        return
    for match in _OWNER_TOKEN_RUN.finditer(value):
        start, end = match.span()
        for offset in range(start, end - _OWNER_TOKEN_LENGTH + 1):
            if hmac.compare_digest(_digest_owner_token(value[offset:offset + _OWNER_TOKEN_LENGTH]), verifier):
                yield offset, offset + _OWNER_TOKEN_LENGTH


def source_revision(root):
    """The PyInstaller runtime hook and the PE resource share one build snapshot."""
    identity = {"revision": None, "revision_dirty": None}
    if getattr(sys, "frozen", False):
        revision, dirty = getattr(sys, "_lia_revision", (None, None))
        if (type(revision) is str and re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", revision)
                and type(dirty) is bool):
            return {"revision": revision, "revision_dirty": dirty}
        return identity
    if not (root / ".git").exists():
        return identity
    prefix = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root)]
    from .engine_process import run_command
    try:
        env = env_for(Profile.GIT, os.environ, {"GIT_TERMINAL_PROMPT": "0"})
        revision = run_command([*prefix, "rev-parse", "HEAD"], timeout=3, env=env)
        revision.check_returncode()
        head = revision.stdout.strip()
        if re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", head):
            identity["revision"] = head.decode("ascii")
        status = run_command([*prefix, "status", "--porcelain", "--untracked-files=no"], timeout=3, env=env)
        status.check_returncode()
        identity["revision_dirty"] = bool(status.stdout.strip())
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
    key = _root_key(root)

    def check_root():
        _validate_root(root, key)

    with _file(root, create=True) as stream:
        if not _acquire(stream):
            raise StorageError("já existe um Studio ativo para este armazenamento")
        try:
            check_root()
            host, port = address
            stream.seek(1)
            stream.write(redact(json.dumps({"host": host, "port": port})).encode("ascii"))
            stream.truncate()
            yield check_root
        finally:
            stream.truncate(0)
            _release(stream)
