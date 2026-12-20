"""Catálogo local de assets já existentes no projeto, sem upload ou integração de engine.

Fonte, licença e categoria são DECLARAÇÕES do usuário. Hash verifica apenas
integridade dos bytes, nunca direitos, qualidade visual, build ou uso no jogo.
"""
from __future__ import annotations
from contextlib import ExitStack
import hashlib
import json
import os
import re
from tempfile import TemporaryDirectory
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from . import evidence, godot, qa, resource_admission, resource_archive, resource_catalog
from .env_contract import redact
from .storage import Storage, StorageError

NAME = "assets.json"
TYPES = {"image", "audio", "model_3d", "video", "other"}
SOURCES = {"own", "third_party", "unknown"}
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ase", ".aseprite",
              ".wav", ".ogg", ".mp3", ".flac", ".glb", ".gltf", ".obj", ".fbx",
              ".blend", ".mp4", ".webm", ".ttf", ".otf"}
FIELDS = {"id", "path", "category", "source_kind", "source_ref", "license_note",
          "target_ref", "note", "sha256", "bytes", "recorded_at"}
INPUT = {"path", "category", "source_kind", "source_ref", "license_note", "target_ref", "note"}
UPDATE = INPUT - {"path"}
ID = re.compile(r"[0-9a-f]{12}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
REFERENCE_FIELDS = {"id", "resource", "target_ref", "recorded_at"}
RESOURCE_FIELDS = set(resource_catalog.FIELDS) | {"resource_id", "revision"}


def _text(value: Any, limit: int, required: bool = False) -> bool:
    return (type(value) is str and len(value) <= limit and "\x00" not in value
            and (not required or bool(value.strip())))


def _path(path: Any) -> None:
    if not _text(path, 512, True) or Path(path).suffix.lower() not in EXTENSIONS:
        raise StorageError("use caminho relativo para um asset de mídia suportado (até 50 MB)")
    evidence._relative_path(path)


def _metadata(data: Any) -> None:
    if type(data) is not dict or set(data) != INPUT:
        raise StorageError("informe caminho, categoria, origem, licença, alvo e nota")
    _path(data["path"])
    if (type(data["category"]) is not str or data["category"] not in TYPES
        or type(data["source_kind"]) is not str or data["source_kind"] not in SOURCES
        or not _text(data["source_ref"], 300) or not _text(data["license_note"], 300)
        or not _text(data["target_ref"], 64) or not _text(data["note"], 600)):
        raise StorageError("metadados de asset inválidos")
    if data["source_kind"] == "third_party" and not _text(data["source_ref"], 300, True):
        raise StorageError("asset de terceiro exige origem declarada")


def validate_entries(entries: Any) -> None:
    if type(entries) is not list:
        raise StorageError("catálogo de assets inválido")
    ids, paths, links = set(), set(), set()
    for record in entries:
        if type(record) is not dict or set(record) not in (FIELDS, REFERENCE_FIELDS):
            raise StorageError("registro de asset desconhecido ou incompleto")
        rid = record["id"]
        if type(rid) is not str or not ID.fullmatch(rid) or rid in ids:
            raise StorageError("ID inválido ou duplicado no catálogo de assets")
        ids.add(rid)
        if "resource" in record:
            _validate_reference(record)
            link = (record["resource"]["resource_id"], record["target_ref"])
            if link in links:
                raise StorageError("recurso já vinculado a este alvo")
            links.add(link)
        else:
            _metadata({k: record[k] for k in INPUT})
            if record["path"] in paths:
                raise StorageError("caminho duplicado no catálogo de assets")
            paths.add(record["path"])
            if (type(record["sha256"]) is not str or not SHA.fullmatch(record["sha256"])
                    or type(record["bytes"]) is not int or not 0 <= record["bytes"] <= evidence.MAX_BYTES):
                raise StorageError("hash ou tamanho de asset inválido")
        try:
            moment = datetime.fromisoformat(record["recorded_at"])
            if moment.tzinfo is None or moment.utcoffset() is None: raise ValueError()
        except (ValueError, TypeError, OverflowError) as exc:
            raise StorageError("data do asset inválida") from exc


def _validate_reference(record):
    resource = record["resource"]
    target = record["target_ref"]
    if (type(resource) is not dict or set(resource) != RESOURCE_FIELDS
        or not _text(target, 64, True) or not target.startswith(("module:", "task:"))
        or any(not _text(resource[k], 256) for k in RESOURCE_FIELDS)
        or not resource_catalog.RESOURCE_ID.fullmatch(resource["resource_id"])
        or not SHA.fullmatch(resource["revision"]) or resource["kind"] not in resource_catalog.KINDS):
        raise StorageError("referência do Resource Catalog inválida")


def _load(storage: Storage, project_id: str) -> list[dict]:
    records = storage.read_structured(project_id, NAME)
    validate_entries(records)
    return records


def _revision(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode()).hexdigest()


def _present(storage: Storage, project_id: str, record: dict) -> dict:
    try:
        digest, size = evidence._hash_file(evidence._file(storage, project_id, record["path"]))
        integrity = "intact" if (digest, size) == (record["sha256"], record["bytes"]) else "changed"
    except StorageError:
        integrity = "unavailable"
    return {**record, "integrity": integrity, "metadata_revision": _revision(record),
            "license_verified": False, "engine_integrated": False}


def list_assets(storage: Storage, project_id: str) -> list[dict]:
    return [_present(storage, project_id, r) for r in _load(storage, project_id) if "path" in r]


def list_resource_links(storage: Storage, project_id: str) -> list[dict]:
    return [r for r in _load(storage, project_id) if "resource" in r]


def link_resource(storage: Storage, project_id: str, data):
    if (type(data) is not dict or set(data) != {"resource_id", "revision", "target_ref", "confirm"}
        or data["confirm"] is not True or not _text(data["target_ref"], 64, True)
        or type(data["revision"]) is not str or not SHA.fullmatch(data["revision"])):
        raise StorageError("confirme o recurso selecionado e sua associação à Task ou módulo")
    with storage.stage_lock:
        if (storage.get_entry(project_id) or {}).get("archived"):
            raise StorageError("reabra o projeto para vincular recursos")
        _validate_target(storage, project_id, data["target_ref"])
        resource = resource_catalog.lookup(data["resource_id"])
        if resource["revision"] != data["revision"]:
            raise StorageError("metadados do recurso mudaram; pesquise e confirme novamente")
        records = _load(storage, project_id)
        for link in records:
            if (link.get("resource", {}).get("resource_id"), link["target_ref"]) == (data["resource_id"], data["target_ref"]):
                raise StorageError("recurso já vinculado a este alvo")
        record = {"id": uuid.uuid4().hex[:12], "resource": resource, "target_ref": data["target_ref"],
                  "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        records.append(record)
        validate_entries(records)
        storage.write_history(project_id, NAME, records)
        return record


def unlink_resource(storage: Storage, project_id: str, link_id, data):
    if (type(link_id) is not str or not ID.fullmatch(link_id) or type(data) is not dict
        or set(data) != {"confirm"} or data["confirm"] is not True):
        raise StorageError("confirme a remoção da referência do projeto")
    with storage.stage_lock:
        if (storage.get_entry(project_id) or {}).get("archived"):
            raise StorageError("reabra o projeto para desvincular recursos")
        records = _load(storage, project_id)
        remaining = [r for r in records if not ("resource" in r and r["id"] == link_id)]
        if len(remaining) == len(records):
            raise StorageError("referência do Resource Catalog não encontrada")
        storage.write_history(project_id, NAME, remaining)
        return {"id": link_id, "removed": True}


def _archive_link(storage, project_id, link_id):
    if (storage.get_entry(project_id) or {}).get("archived"):
        raise StorageError("reabra o projeto para preparar recursos")
    link = next((item for item in list_resource_links(storage, project_id) if item["id"] == link_id), None)
    if link is None:
        raise StorageError("referência do Resource Catalog não encontrada")
    return link


def _staging_parent(storage, project_id):
    owner = godot._local_path(storage.projects_dir)
    for name in (".resource-staging", project_id):
        path = owner / name
        path.mkdir(exist_ok=True)
        owner = godot._local_path(path)
    return owner


def _staged_asset(directory, leaf, provenance):
    """Validate a published receipt against current catalog metadata and file contents."""
    directory = godot._local_path(directory)
    receipt = godot._local_path(directory / "receipt.json")
    if not receipt.is_file() or receipt.stat().st_size > 8192:
        raise StorageError("recibo do recurso preparado inválido")
    try:
        record = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise StorageError("não foi possível ler o recibo do recurso preparado") from exc
    if type(record) is not dict or record.keys() != provenance.keys() | {"sha256", "bytes"}:
        raise StorageError("recibo do recurso preparado inválido")
    if any(record[key] != value for key, value in provenance.items()):
        raise StorageError("a preparação anterior corresponde a outros metadados; crie um vínculo atualizado")
    artifact = godot._local_path(directory / leaf)
    if not artifact.is_file() or evidence._hash_file(artifact) != (record["sha256"], record["bytes"]):
        raise StorageError("a integridade do recurso preparado mudou")
    return {**record, "staged_path": str(artifact), "reused": True}


def materialize_resource(storage: Storage, project_id: str, link_id, data):
    """Stage one linked archive member atomically, outside game and agent worktrees."""
    if (type(project_id) is not str or not ID.fullmatch(project_id) or type(link_id) is not str
            or not ID.fullmatch(link_id) or type(data) is not dict or set(data) != {"confirm"}
            or data["confirm"] is not True):
        raise StorageError("confirme a preparação privada de um recurso vinculado")
    with storage.stage_lock:
        link = _archive_link(storage, project_id, link_id)
    resource = link["resource"]
    source = resource_catalog.archive_member(resource["resource_id"], resource["revision"])
    leaf = resource_archive.member_name(source.member).name
    provenance = {"link_id": link_id, "resource_id": source.resource_id, "resource_revision": resource["revision"],
                  "archive_id": source.archive_id, "archive_format": source.archive_format,
                  "archive_bytes": source.archive_bytes, "archive_mtime_ns": source.archive_mtime_ns,
                  "member": source.member, "acquisition": source.acquisition, "license": resource["license"],
                  "verified_license_layers": list(source.verified_rights), "purpose": "private_local_review",
                  "engine_integrated": False}
    if redact(leaf) != leaf:
        raise StorageError("nome de recurso inválido")
    provenance = json.loads(redact(json.dumps(provenance, ensure_ascii=False)))
    try:
        with storage.stage_lock:
            parent = _staging_parent(storage, project_id)
        final = parent / link_id
        if os.path.lexists(final):
            return _staged_asset(final, leaf, provenance)
        with resource_admission.reserve("archive"), ExitStack() as stack:
            storage._check_root()
            temporary = stack.enter_context(TemporaryDirectory(prefix=".archive-", dir=parent))
            stage = Path(temporary) / "ready"
            stage.mkdir()
            result = resource_archive.copy_member(source, stage / leaf)
            record = {**provenance, **result}
            storage._check_root()
            with (stage / "receipt.json").open("x", encoding="utf-8") as stream:
                stream.write(redact(json.dumps(record, ensure_ascii=False, sort_keys=True)))
            with storage.stage_lock:
                if _archive_link(storage, project_id, link_id) != link:
                    raise StorageError("o vínculo do recurso mudou durante a preparação")
                if resource_catalog.archive_member(resource["resource_id"], resource["revision"]) != source:
                    raise StorageError("a origem ou os direitos do recurso mudaram durante a preparação")
                if os.path.lexists(final):
                    return _staged_asset(final, leaf, provenance)
                storage._check_root()
                stage.rename(final)
        return {**record, "staged_path": str(final / leaf), "reused": False}
    except OSError as exc:
        raise StorageError("não foi possível preparar o asset na pasta privada do Studio") from exc


def _validate_target(storage: Storage, project_id: str, ref: str) -> None:
    qa._validate_target_ref(storage, project_id, ref)


def register(storage: Storage, project_id: str, data: Any) -> dict:
    _metadata(data)
    with storage.stage_lock:
        if (storage.get_entry(project_id) or {}).get("archived"):
            raise StorageError("reabra o projeto para registrar assets")
        _validate_target(storage, project_id, data["target_ref"])
        records = _load(storage, project_id)
        if any(r.get("path") == data["path"] for r in records):
            raise StorageError("arquivo já consta no catálogo; edite o registro existente")
        digest, size = evidence._hash_file(evidence._file(storage, project_id, data["path"]))
        used = {r["id"] for r in records}
        rid = uuid.uuid4().hex[:12]
        while rid in used: rid = uuid.uuid4().hex[:12]
        rec = {**data, "id": rid, "sha256": digest, "bytes": size,
               "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        records.append(rec)
        storage.write_structured(project_id, NAME, records)
        return _present(storage, project_id, rec)


def update(storage: Storage, project_id: str, asset_id: str, data: Any) -> dict:
    if (type(asset_id) is not str or not ID.fullmatch(asset_id) or type(data) is not dict
        or set(data) != UPDATE | {"expected_revision", "confirm"} or data["confirm"] is not True):
        raise StorageError("edição de asset exige revisão, metadados e confirmação")
    if type(data["expected_revision"]) is not str or not SHA.fullmatch(data["expected_revision"]):
        raise StorageError("revisão de asset inválida")
    with storage.stage_lock:
        if (storage.get_entry(project_id) or {}).get("archived"):
            raise StorageError("reabra o projeto antes de alterar assets")
        records = _load(storage, project_id)
        for index, old in enumerate(records):
            if "path" in old and old["id"] == asset_id:
                if _revision(old) != data["expected_revision"]:
                    raise StorageError("asset alterado desde a leitura; recarregue")
                fresh = {**old, **{k:data[k] for k in UPDATE}}
                _metadata({k:fresh[k] for k in INPUT})
                _validate_target(storage, project_id, fresh["target_ref"])
                records[index] = fresh
                storage.write_structured(project_id, NAME, records)
                return _present(storage, project_id, fresh)
        raise StorageError("asset não encontrado")
