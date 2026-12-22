"""Read the optional local Resource Catalog SQLite v3 contract."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from . import godot
from .storage import StorageError

ENV_PATH = "LIA_RESOURCE_CATALOG_DB"
RESOURCE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
KINDS = ("file", "component", "package", "product")
FIELDS = ("name", "kind", "category", "compatibility", "availability", "acquisition", "license", "rights_class")
_COLUMNS = "r.id," + ",".join(f"substr(r.{field},1,256) AS {field}" for field in FIELDS)
_KINDS_SQL = ",".join("?" for _ in KINDS)
_FILTER = f"r.active=1 AND r.kind IN ({_KINDS_SQL})"
PAGE_SIZE = 20
ARCHIVE_FORMATS = {"zip", "rar", "7z"}
ACQUISITIONS = {"confirmed", "owner_attested"}


@dataclass(frozen=True)
class ArchiveMember:
    resource_id: str
    archive_id: str
    archive: Path
    archive_format: str
    archive_bytes: int
    archive_mtime_ns: int
    member: str
    size: int | None
    crc32: str | None
    acquisition: str
    verified_rights: tuple[str, ...]


def configured():
    return bool(os.environ.get(ENV_PATH))


@contextmanager
def _connection():
    value = os.environ.get(ENV_PATH)
    if not value:
        raise StorageError("configure o Resource Catalog local antes de pesquisar")
    try:
        path = godot._local_path(Path(value))
        if path.suffix.casefold() != ".sqlite" or not path.is_file():
            raise StorageError("base inválida")
    except (StorageError, ValueError) as exc:
        raise StorageError("base do Resource Catalog indisponível ou caminho local inválido") from exc
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA user_version").fetchone()[0] != 3:
                raise StorageError("esta versão do Studio requer Resource Catalog SQLite v3")
            deadline = time.monotonic() + 3
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            yield db
        finally:
            db.close()
    except sqlite3.Error as exc:
        raise StorageError("não foi possível consultar o Resource Catalog local") from exc


def _item(row):
    item = {"resource_id": row["id"]}
    for key in FIELDS:
        value = row[key]
        item[key] = " ".join(value.split()) if isinstance(value, str) else ""
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return {**item, "revision": hashlib.sha256(raw).hexdigest()}


def search(data):
    if (type(data) is not dict or set(data) - {"text", "offset"}
        or type(data.get("text")) is not str or not 1 <= len(data["text"]) <= 120
        or type(data.get("offset", 0)) is not int or not 0 <= data.get("offset", 0) <= 500):
        raise StorageError("informe um termo de busca de até 120 caracteres")
    tokens = list(dict.fromkeys(re.findall(r"[^\W_]+", data["text"], re.UNICODE)))
    if not 1 <= len(tokens) <= 8:
        raise StorageError("informe de um a oito termos de busca")
    offset = data.get("offset", 0)
    match = " AND ".join(f'"{token}"' for token in tokens)
    items = _matching_items(match, PAGE_SIZE + 1, offset)
    more = offset + PAGE_SIZE
    return {"items": items[:PAGE_SIZE],
            "next_offset": more if len(items) > PAGE_SIZE and more <= 500 else None}


def _matching_items(match, limit, offset=0):
    with _connection() as db:
        rows = db.execute(
            f"SELECT {_COLUMNS} FROM resource_search JOIN resources r ON r.rowid=resource_search.rowid "
            f"WHERE resource_search MATCH ? AND {_FILTER} ORDER BY bm25(resource_search), r.id LIMIT ? OFFSET ?",
            (match, *KINDS, limit, offset),
        ).fetchall()
    return [_item(row) for row in rows]


def task_candidates(terms):
    """One optional ranked lookup for a task. Only literal words enter FTS."""
    if not configured():
        return []
    tokens = [word for word in dict.fromkeys(terms) if re.fullmatch(r"[a-z0-9]{2,64}", word)][:8]
    if not tokens:
        return []
    try:
        return _matching_items(" OR ".join(f'"{token}"' for token in tokens), PAGE_SIZE)
    except StorageError:
        return []


def lookup(resource_id):
    if type(resource_id) is not str or not RESOURCE_ID.fullmatch(resource_id):
        raise StorageError("identificador de recurso inválido")
    with _connection() as db:
        row = db.execute(f"SELECT {_COLUMNS} FROM resources r WHERE r.id=? AND {_FILTER}",
                         (resource_id, *KINDS)).fetchone()
    if row is None:
        raise StorageError("recurso indisponível no catálogo atual; pesquise novamente")
    return _item(row)


def archive_member(resource_id, revision):
    """Resolve an indexed member internally. Catalog archive paths never leave the service."""
    if type(resource_id) is not str or not RESOURCE_ID.fullmatch(resource_id):
        raise StorageError("identificador de recurso inválido")
    with _connection() as db:
        row = db.execute(
            f"SELECT {_COLUMNS},r.size,r.details,p.id AS archive_id,p.path AS archive_path,"
            "p.size AS archive_bytes,p.mtime_ns AS archive_mtime_ns,p.format AS archive_format,"
            "p.acquisition AS archive_acquisition FROM resources r JOIN resources p ON p.id=r.parent_id "
            "WHERE r.id=? AND r.active=1 AND r.kind='component' AND r.availability='in_archive' "
            "AND p.active=1 AND p.kind='package' AND p.availability='local'",
            (resource_id,),
        ).fetchone()
        if row is None:
            raise StorageError("o recurso não é um membro indexado de um pacote local ativo")
        if _item(row)["revision"] != revision:
            raise StorageError("metadados do recurso mudaram; pesquise e confirme novamente")
        rights = db.execute(
            "SELECT layer FROM rights WHERE id=? AND status='verified' "
            "AND terms_url IS NOT NULL AND trim(terms_url)!='' AND evidence IS NOT NULL AND trim(evidence)!='' "
            "AND length(layer) BETWEEN 1 AND 64 ORDER BY layer LIMIT 16",
            (resource_id,),
        ).fetchall()
    acquisition = row["acquisition"]
    if acquisition in (None, "unknown"):
        acquisition = row["archive_acquisition"]
    if acquisition not in ACQUISITIONS or row["archive_acquisition"] not in ACQUISITIONS:
        raise StorageError("o pacote e o recurso exigem aquisição confirmada ou declarada pelo proprietário")
    if (row["archive_format"] not in ARCHIVE_FORMATS or type(row["archive_path"]) is not str
            or not 1 <= len(row["archive_path"]) <= 4096 or type(row["archive_bytes"]) is not int
            or row["archive_bytes"] <= 0 or type(row["archive_mtime_ns"]) is not int):
        raise StorageError("metadados do pacote ZIP, RAR ou 7Z indisponíveis")
    try:
        raw = row["details"]
        if type(raw) is not str or len(raw) > 8192:
            raise ValueError("dados inválidos")
        details = json.loads(raw)
        member = details.get("member") if type(details) is dict else None
        crc = details.get("crc32") if type(details) is dict else None
        if (type(member) is not str or crc is not None
                and (type(crc) is not str or not re.fullmatch(r"[0-9a-fA-F]{8}", crc))):
            raise ValueError("membro inválido")
    except (ValueError, RecursionError) as exc:
        raise StorageError("metadados do membro de arquivo compactado inválidos") from exc
    return ArchiveMember(resource_id, row["archive_id"], Path(row["archive_path"]), row["archive_format"],
                         row["archive_bytes"], row["archive_mtime_ns"], member, row["size"], crc, acquisition,
                         tuple(right["layer"] for right in rights))
