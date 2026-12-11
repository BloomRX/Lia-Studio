"""Read materialized Skills only when their complete tree matches the Hub lock."""
from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / ".agents" / "skills"
LOCK_PATH = ROOT / "desktop" / "hub-skills.lock.json"
RECEIPT = SKILLS_DIR / ".hub-install.json"
ID = re.compile(r"lia-[a-z0-9-]+\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
MAX_FILE = 256 * 1024


def _lock():
    try:
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        ids = [item["file"].removesuffix(".lock.json") for item in lock["locks"]]
        if (lock["schemaVersion"] != 1 or
                not re.fullmatch(r"[0-9a-f]{40}", lock["sourceCommit"]) or
                not HASH.fullmatch(lock["manifestSha256"]) or
                len(ids) != 16 or len(set(ids)) != 16 or
                any(not ID.fullmatch(name) or item["file"] != name + ".lock.json" or
                    not HASH.fullmatch(item["sha256"]) or not HASH.fullmatch(item["treeSha256"])
                    for name, item in zip(ids, lock["locks"]))):
            return None
        return lock, {name: item["treeSha256"] for name, item in zip(ids, lock["locks"])}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return None


def _tree_sha256(files: dict[str, str]) -> str:
    """Lia Agent Hub tree hash: UTF-8 path, NUL, hex SHA-256, newline."""
    digest = hashlib.sha256()
    for name, sha256 in sorted(files.items()):
        digest.update(name.encode("utf-8") + b"\0" + sha256.encode("ascii") + b"\n")
    return digest.hexdigest()


def _local_stat(path: Path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("redirecionamento na instalação de Skill")
    return info


def _payload_paths(folder: Path) -> dict[str, Path]:
    pending = [folder]
    files = {}
    while pending:
        for path in pending.pop().iterdir():
            info = _local_stat(path)
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_size <= MAX_FILE:
                files[path.relative_to(folder).as_posix()] = path
            else:
                raise OSError("arquivo inválido na instalação de Skill")
    return files


def verified_paths(skill_id: str) -> dict[str, Path]:
    """Only exact, unchanged files of an allowlisted Hub installation are visible."""
    locked = _lock()
    if not locked or not isinstance(skill_id, str) or skill_id not in locked[1]:
        return {}
    lock, pins = locked
    try:
        folder = SKILLS_DIR / skill_id
        if any(not stat.S_ISDIR(_local_stat(path).st_mode) for path in (SKILLS_DIR.parent, SKILLS_DIR, folder)):
            return {}
        info = _local_stat(RECEIPT)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            return {}
        with RECEIPT.open("rb") as stream:
            raw = stream.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            return {}
        receipt = json.loads(raw.decode("utf-8"))
        if (receipt["schemaVersion"] != 1 or
                receipt["sourceCommit"] != lock["sourceCommit"] or
                receipt["manifestSha256"] != lock["manifestSha256"] or
                set(receipt["skills"]) != pins.keys()):
            return {}
        files = receipt["skills"][skill_id]
        if (not isinstance(files, dict) or "SKILL.md" not in files or
                any(not HASH.fullmatch(expected) for expected in files.values()) or
                _tree_sha256(files) != pins[skill_id]):
            return {}
        found = _payload_paths(folder)
        if found.keys() != files.keys():
            return {}
        for rel, path in found.items():
            with path.open("rb") as stream:
                data = stream.read(MAX_FILE + 1)
            if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != files[rel]:
                return {}
        return found
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}
