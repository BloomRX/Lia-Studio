"""Offline LFS assets for the disposable, exclusively claimed Unreal copy."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from . import godot, snapshot_git
from .storage import StorageError, _root_key, _validate_root

_VERSION = b"version https://git-lfs.github.com/spec/v1"
_POINTER = re.compile(re.escape(_VERSION) + rb"\r?\noid sha256:([0-9a-f]{64})\r?\nsize (0|[1-9][0-9]{0,12})\r?\n?")
_POINTER_LIMIT = 1024
_MAX_OBJECT = 2 * 1024**3
_MAX_TOTAL = 8 * 1024**3
_MAX_POINTERS = 8192


def _check_cancelled(is_cancelled):
    if is_cancelled and is_cancelled():
        raise StorageError("a materialização local dos objetos LFS foi cancelada")


def _regular(path, *, allow_hardlinks=False):
    info = godot._local_path(path).lstat()
    if (not stat.S_ISREG(info.st_mode) or (not allow_hardlinks and info.st_nlink != 1)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise StorageError(f"arquivo LFS local inválido ou com link ({path.name})")
    return info


def _open_read(path):
    if os.name != "nt":
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    import _winapi
    import msvcrt

    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0x00200000, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise


@contextmanager
def _read(path, info, *, allow_hardlinks=False):
    with os.fdopen(_open_read(path), "rb") as stream:
        if (godot._signature(os.fstat(stream.fileno())) != godot._signature(info)
                or godot._signature(_regular(path, allow_hardlinks=allow_hardlinks)) != godot._signature(info)):
            raise StorageError(f"o arquivo LFS mudou durante a abertura ({path.name})")
        yield stream
        if godot._signature(_regular(path, allow_hardlinks=allow_hardlinks)) != godot._signature(info):
            raise StorageError(f"o arquivo LFS mudou durante a leitura ({path.name})")


def _pointers(project, is_cancelled):
    result = snapshot_git.command(project, "grep", "--cached", "--no-textconv", "--no-recurse-submodules",
                                  "-l", "-z", "-F", "-e", _VERSION.decode("ascii"), "--", timeout=90)
    if result.returncode not in (0, 1):
        raise StorageError("o Git controlado não conseguiu localizar ponteiros LFS no snapshot")
    pointers, total = [], 0
    for name in result.stdout.split(b"\0"):
        if not name:
            continue
        _check_cancelled(is_cancelled)
        relative = Path(name.decode("utf-8"))
        if relative.anchor or ".." in relative.parts or ".git" in map(str.casefold, relative.parts):
            raise StorageError("caminho de ponteiro LFS inválido")
        path = project / relative
        info = _regular(path)
        with _read(path, info) as stream:
            raw = stream.read(_POINTER_LIMIT + 1)
        if raw.split(b"\n", 1)[0].rstrip(b"\r") != _VERSION:
            continue
        match = _POINTER.fullmatch(raw)
        if not match:
            raise StorageError(f"ponteiro Git LFS inválido ou incompatível ({relative.as_posix()})")
        oid, size = match[1].decode("ascii"), int(match[2])
        total += size
        if size > _MAX_OBJECT or total > _MAX_TOTAL or len(pointers) >= _MAX_POINTERS:
            raise StorageError(f"os ponteiros LFS excedem o limite de preparação ({relative.as_posix()})")
        pointers.append((path, raw, stat.S_IMODE(info.st_mode), oid, size))
    return pointers


def snapshot_payload_size(cwd, tree):
    """Estimate the space needed to stage LFS objects from the exact snapshot tree."""
    result = snapshot_git.command(cwd, "grep", "--no-color", "--no-column", "--no-textconv", "--no-recurse-submodules",
                                  "-a", "-h", "-n", "-A2", "-F", "-e", _VERSION.decode("ascii"),
                                  tree, "--", timeout=90)
    if result.returncode not in (0, 1):
        raise StorageError("não foi possível estimar o espaço dos objetos LFS do snapshot Unreal")
    # With filenames suppressed, Git prefixes the matching line with 1: and
    # its two context lines with 2- and 3-. Only pointers at line 1 are relevant.
    lines = result.stdout.splitlines()
    total = 0
    for first, second, third in zip(lines, lines[1:], lines[2:]):
        if first.startswith(b"1:") and second.startswith(b"2-") and third.startswith(b"3-"):
            if match := _POINTER.fullmatch(b"\n".join((first[2:], second[2:], third[2:]))):
                total += int(match[2])
    return total


def _objects(project, pointers, is_cancelled):
    result = snapshot_git.command(project, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if result.returncode:
        raise StorageError("não foi possível localizar o cache LFS do repositório de origem")
    common = godot._local_path(Path(os.fsdecode(result.stdout.rstrip(b"\r\n"))))
    cache = common / "lfs" / "objects"
    objects, missing = {}, {}
    for target, _, _, oid, size in pointers:
        _check_cancelled(is_cancelled)
        path = cache / oid[:2] / oid[2:4] / oid
        try:
            # Local Git clones can share cache objects through hardlinks.
            info = _regular(path, allow_hardlinks=True)
        except StorageError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
            missing.setdefault(oid, target.relative_to(project).as_posix())
            continue
        if info.st_size != size:
            raise StorageError(f"tamanho divergente no objeto LFS sha256:{oid} ({target.relative_to(project).as_posix()})")
        objects[oid] = path, info
    if missing:
        assets = ", ".join(f"sha256:{oid} ({name})" for oid, name in missing.items())
        raise StorageError(f"objetos LFS ausentes no cache local: {assets}")
    return objects


def _verify(path, info, oid, size, is_cancelled=None, output=None, *, allow_hardlinks=False):
    digest = hashlib.sha256()
    remaining = size
    with _read(path, info, allow_hardlinks=allow_hardlinks) as stream:
        while remaining:
            _check_cancelled(is_cancelled)
            data = stream.read(min(remaining, 1024**2))
            if not data:
                break
            remaining -= len(data)
            digest.update(data)
            if output is not None:
                output.write(data)
        if remaining or stream.read(1) or digest.hexdigest() != oid:
            raise StorageError(f"conteúdo ou SHA-256 divergente no objeto LFS sha256:{oid} ({path.name})")


@contextmanager
def _scratch(work):
    # Files retain their ACL when renamed on the same Win64 volume. A normal
    # directory inherits the work ACL, including the prepared AppContainer.
    folder = godot._local_path(work) / f".lfs-{uuid4().hex}"
    folder.mkdir()
    key = _root_key(folder)
    try:
        yield folder
    finally:
        _validate_root(folder, key)
        shutil.rmtree(folder)


@contextmanager
def materialized(project, work, quarantine, is_cancelled=None):
    """Restore exact pointer bytes before the closing Git checkpoint, or quarantine."""
    changed = []
    project_key = _root_key(project)
    try:
        pointers = _pointers(project, is_cancelled)
        if pointers:
            objects = _objects(project, pointers, is_cancelled)
            _validate_root(project, project_key)
            with _scratch(work) as staged:
                for index, (_, _, mode, oid, size) in enumerate(pointers):
                    _check_cancelled(is_cancelled)
                    path, info = objects[oid]
                    copy = staged / str(index)
                    with copy.open("xb") as output:
                        _verify(path, info, oid, size, is_cancelled, output, allow_hardlinks=True)
                    copy.chmod(mode)
                for index, pointer in enumerate(pointers):
                    _check_cancelled(is_cancelled)
                    target, raw, mode, _, _ = pointer
                    info = _regular(target)
                    with _read(target, info) as stream:
                        if stream.read(_POINTER_LIMIT + 1) != raw or stat.S_IMODE(info.st_mode) != mode:
                            raise StorageError(f"o ponteiro LFS mudou antes da materialização ({target.name})")
                    _validate_root(project, project_key)
                    (staged / str(index)).replace(target)
                    changed.append(pointer)
        yield
    except (OSError, UnicodeError) as exc:
        raise StorageError("não foi possível materializar os objetos LFS locais para a Unreal") from exc
    finally:
        if changed and not quarantine.is_set():
            try:
                _validate_root(project, project_key)
                for target, _, mode, oid, size in changed:
                    info = _regular(target)
                    if info.st_size != size or stat.S_IMODE(info.st_mode) != mode:
                        raise StorageError(f"o arquivo materializado mudou durante a execução ({target.name})")
                    _verify(target, info, oid, size)
                with _scratch(work) as folder:
                    for index, (target, raw, mode, _, _) in enumerate(changed):
                        pointer = folder / str(index)
                        pointer.write_bytes(raw)
                        pointer.chmod(mode)
                        _regular(target)
                        _validate_root(project, project_key)
                        pointer.replace(target)
            except (OSError, StorageError) as exc:
                quarantine.set()
                raise StorageError("não foi possível restaurar os ponteiros LFS do snapshot com integridade") from exc
