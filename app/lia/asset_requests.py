"""Pedido de asset e evidência portátil do roteiro Forge → Unreal 5.9."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from . import planning
from .storage import StorageError


REF = re.compile(r"[a-z][a-z0-9-]{1,31}:[A-Za-z0-9_][A-Za-z0-9_.:/#-]{0,199}")
SHA = re.compile(r"[0-9a-f]{64}")
ENGINE = re.compile(r"(5\.9\.\d+)(?:[-+][A-Za-z0-9.+_-]+)?")
DESTINATION = re.compile(r"/Game/ForgeDemo_[0-9a-f]{32}")
COUNTER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
PROFILE = "unreal-5.9-interchange-v1"
SCHEMA = "lia.asset-bank.receipt/1"
AUTHORITY = {"source": "local-host", "grantedBy": "host", "scopesUsed": ["query", "import"]}
SUMMARY = {"api": "AssetImportTask", "save": True}
CONFIG = {"api": "AssetImportTask", "options": {"automated": True, "replace_existing": False, "save": True},
          "projectDefaults": True, "commandlet": True, "nullrhi": True}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _matches(pattern, value):
    return pattern.fullmatch(value) if type(value) is str else None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _task(storage, project_id, module_id, task_id):
    entry = storage.get_entry(project_id)
    if not entry or entry.get("archived"):
        raise StorageError("projeto arquivado ou não encontrado")
    modules = planning.get_modules(storage, project_id)
    for module in modules:
        if module["id"] == module_id:
            for task in module.get("tasks", []):
                if task["id"] == task_id:
                    return modules, task
    raise StorageError("tarefa não encontrada")


def create(storage, project_id, module_id, task_id, data):
    if (set(data) != {"ref", "expected_sha256", "confirm"} or data["confirm"] is not True
            or not _matches(REF, data["ref"]) or not _matches(SHA, data["expected_sha256"])):
        raise StorageError("informe a referência do recibo, o SHA-256 esperado e confirme o pedido")
    with storage.stage_lock:
        modules, task = _task(storage, project_id, module_id, task_id)
        existing = task.get("asset_request")
        if existing is not None:
            if (existing["ref"], existing["expected_sha256"]) == (data["ref"], data["expected_sha256"]):
                return existing, False
            raise StorageError("a tarefa já tem um pedido de asset")
        request = {"id": uuid.uuid4().hex, "task_id": task_id, "ref": data["ref"],
                   "expected_sha256": data["expected_sha256"], "created_at": _now(),
                   "status": "awaiting_receipt", "receipt": None}
        task["asset_request"] = request
        storage.write_history(project_id, "modules.json", modules)
        return request, True


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("campo duplicado")
    return obj


def _report(text):
    if type(text) is not str or len(text) > 256 * 1024:
        raise StorageError("envie o texto UTF-8 de unreal/report.json com até 256 KiB")
    try:
        raw = text.encode("utf-8")
        report = json.loads(raw, object_pairs_hook=_unique_object)
        engine = _matches(ENGINE, report["engine"])
        counts = report["counts"]
        if (len(raw) > 256 * 1024 or type(report["schema"]) is not int or report["schema"] != 1
                or report["ok"] is not True or not engine or not _matches(DESTINATION, report["destination"])
                or not _matches(SHA, report["exportSha256"]) or type(counts) is not dict or len(counts) > 32
                or any(not _matches(COUNTER, key) or type(count) is not int or not 0 <= count < 2**53
                       for key, count in counts.items()) or counts.get("StaticMesh", 0) < 1
                or _canonical(report["config"]) != _canonical(CONFIG)):
            raise ValueError("relatório incompatível")
    except (KeyError, TypeError, ValueError, RecursionError):
        raise StorageError("relatório do roteiro Unreal 5.9 inválido ou sem importação bem-sucedida") from None
    return report, hashlib.sha256(raw).hexdigest(), engine[1]


def _verified_receipt(envelope, request, report, report_sha, engine):
    try:
        if set(envelope) != {"ok", "op", "result"} or envelope["ok"] is not True or envelope["op"] != "receipt":
            raise ValueError("resposta incompleta")
        result = envelope["result"]
        origin, content, compat = (result[key] for key in ("origin", "content", "compat"))
        license_info, consumption = result["license"], result["consumption"]
        config = consumption["importConfig"]
        original_sha = content["sha256"]
        export_sha = compat.get("derivativeSha256", original_sha)
        config_sha = hashlib.sha256(_canonical(CONFIG).encode("utf-8")).hexdigest()
        if (type(result["v"]) is not int or result["v"] != 1 or result["schema"] != SCHEMA
                or origin["ref"] != request["ref"] or origin["provider"] != request["ref"].split(":", 1)[0]
                or original_sha != request["expected_sha256"] or content["format"] != "glb"
                or type(content["bytes"]) is not int or not 0 < content["bytes"] < 2**53
                or license_info["id"] != "CC0-1.0" or result["validation"]["state"] not in ("validated", "promoted")
                or compat["profile"] != PROFILE or export_sha != report["exportSha256"]
                or result["authority"] != AUTHORITY or consumption["confirmedBy"] != "studio"
                or consumption["consumer"] != "unreal" or consumption["result"] != "imported"
                or consumption["evidenceSha256"] != report_sha or consumption["engineVersion"] != engine
                or _canonical(consumption["counts"]) != _canonical(report["counts"])
                or config["sha256"] != config_sha or _canonical(config["summary"]) != _canonical(SUMMARY)):
            raise ValueError("recibo incompatível")
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise StorageError("recibo do Hub diverge do pedido ou do relatório Unreal") from None

    # Retém os campos conferidos. A resposta externa é um artefato sem assinatura.
    return {
        "v": 1, "schema": SCHEMA, "origin": {"ref": origin["ref"], "provider": origin["provider"]},
        "content": {"sha256": original_sha, "format": "glb", "bytes": content["bytes"]},
        "license": {"id": license_info["id"]}, "validation": {"state": result["validation"]["state"]},
        "compat": {"profile": PROFILE, **({"derivativeSha256": export_sha} if "derivativeSha256" in compat else {})},
        "authority": AUTHORITY,
        "consumption": {"consumer": "unreal", "engineVersion": engine, "confirmedBy": "studio",
                        "result": "imported", "counts": report["counts"], "evidenceSha256": report_sha,
                        "importConfig": {"sha256": config_sha, "summary": SUMMARY}},
    }


def attach_receipt(storage, project_id, module_id, task_id, request_id, data):
    if (set(data) != {"receipt", "report_text", "confirm"} or data["confirm"] is not True
            or type(data["receipt"]) is not dict):
        raise StorageError("envie o recibo do Hub, o relatório Unreal e confirme o vínculo")
    report, report_sha, engine = _report(data["report_text"])
    with storage.stage_lock:
        modules, task = _task(storage, project_id, module_id, task_id)
        request = task.get("asset_request")
        if request is None or request["id"] != request_id:
            raise StorageError("pedido de asset não encontrado nesta tarefa")
        receipt = _verified_receipt(data["receipt"], request, report, report_sha, engine)
        if request["receipt"] == receipt:
            return request
        if request["receipt"] is not None:
            raise StorageError("o pedido já tem um recibo anexado")
        for module in modules:
            for other in module.get("tasks", []):
                attached = (other.get("asset_request") or {}).get("receipt")
                if attached and attached["consumption"]["evidenceSha256"] == report_sha:
                    raise StorageError("o relatório Unreal já está vinculado a outro pedido deste projeto")
        request.update(status="receipt_attached", receipt=receipt, attached_at=_now(),
                       export_sha256=report["exportSha256"], import_destination=report["destination"])
        storage.write_history(project_id, "modules.json", modules)
        return request
