"""Read the optional local Resource Catalog SQLite v3 contract."""
from contextlib import contextmanager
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
    with _connection() as db:
        rows = db.execute(
            f"SELECT {_COLUMNS} FROM resource_search JOIN resources r ON r.rowid=resource_search.rowid "
            f"WHERE resource_search MATCH ? AND {_FILTER} ORDER BY bm25(resource_search), r.id LIMIT ? OFFSET ?",
            (match, *KINDS, PAGE_SIZE + 1, offset),
        ).fetchall()
    more = offset + PAGE_SIZE
    return {"items": [_item(row) for row in rows[:PAGE_SIZE]],
            "next_offset": more if len(rows) > PAGE_SIZE and more <= 500 else None}


def lookup(resource_id):
    if type(resource_id) is not str or not RESOURCE_ID.fullmatch(resource_id):
        raise StorageError("identificador de recurso inválido")
    with _connection() as db:
        row = db.execute(f"SELECT {_COLUMNS} FROM resources r WHERE r.id=? AND {_FILTER}",
                         (resource_id, *KINDS)).fetchone()
    if row is None:
        raise StorageError("recurso indisponível no catálogo atual; pesquise novamente")
    return _item(row)
