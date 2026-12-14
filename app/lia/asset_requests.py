"""Pedido de asset e evidência portátil do roteiro Forge → Unreal 5.9."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Lock

from . import asset_gateway, planning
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
_asset_lock = Lock()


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


def _receipt_asset(envelope, request, report):
    try:
        if set(envelope) != {"ok", "op", "result"} or envelope["ok"] is not True or envelope["op"] != "receipt":
            raise ValueError("resposta incompleta")
        result = envelope["result"]
        origin, content, compat = (result[key] for key in ("origin", "content", "compat"))
        original_sha = content["sha256"]
        acquisition = request.get("acquisition")
        export_sha = compat.get("derivativeSha256", original_sha)
        if (type(result["v"]) is not int or result["v"] != 1 or result["schema"] != SCHEMA
                or origin["ref"] != request["ref"] or origin["provider"] != request["ref"].split(":", 1)[0]
                or original_sha != request["expected_sha256"] or content["format"] != "glb"
                or type(content["bytes"]) is not int or not 0 < content["bytes"] < 2**53
                or (acquisition is not None and (acquisition["sha256"] != original_sha
                                                  or acquisition["bytes"] != content["bytes"]))
                or result["license"]["id"] != "CC0-1.0" or result["validation"]["state"] not in ("validated", "promoted")
                or compat["profile"] != PROFILE or export_sha != report["exportSha256"]):
            raise ValueError("asset incompatível")
        return result
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise StorageError("recibo do Hub diverge do pedido ou do relatório Unreal") from None


def _verified_receipt(envelope, request, report, report_sha, engine):
    result = _receipt_asset(envelope, request, report)
    origin, content, compat = (result[key] for key in ("origin", "content", "compat"))
    config_sha = hashlib.sha256(_canonical(CONFIG).encode("utf-8")).hexdigest()
    try:
        consumption = result["consumption"]
        config = consumption["importConfig"]
        if (result["authority"] != AUTHORITY or consumption["confirmedBy"] != "studio"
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
        "content": {"sha256": content["sha256"], "format": "glb", "bytes": content["bytes"]},
        "license": {"id": "CC0-1.0"}, "validation": {"state": result["validation"]["state"]},
        "compat": {"profile": PROFILE, **({"derivativeSha256": compat["derivativeSha256"]}
                                          if "derivativeSha256" in compat else {})},
        "authority": AUTHORITY,
        "consumption": {"consumer": "unreal", "engineVersion": engine, "confirmedBy": "studio",
                        "result": "imported", "counts": report["counts"], "evidenceSha256": report_sha,
                        "importConfig": {"sha256": config_sha, "summary": SUMMARY}},
    }


@contextmanager
def _asset_operation():
    if not _asset_lock.acquire(blocking=False):
        raise StorageError("aguarde a operação de asset em andamento")
    try:
        yield
    finally:
        _asset_lock.release()


def _request(storage, project_id, module_id, task_id, request_id):
    modules, task = _task(storage, project_id, module_id, task_id)
    request = task.get("asset_request")
    if request is None or request["id"] != request_id:
        raise StorageError("pedido de asset não encontrado nesta tarefa")
    return modules, request


def _available_report(modules, request, report_sha):
    for module in modules:
        for task in module.get("tasks", []):
            other = task.get("asset_request") or {}
            receipt = other.get("receipt")
            if receipt and other["id"] != request["id"] and receipt["consumption"]["evidenceSha256"] == report_sha:
                raise StorageError("o relatório Unreal já está vinculado a outro pedido deste projeto")


def _save_receipt(storage, project_id, modules, request, receipt, report):
    request.update(status="receipt_attached", receipt=receipt, attached_at=_now(),
                   export_sha256=report["exportSha256"], import_destination=report["destination"])
    storage.write_history(project_id, "modules.json", modules)
    return request


def attach_receipt(storage, project_id, module_id, task_id, request_id, data):
    if (set(data) != {"receipt", "report_text", "confirm"} or data["confirm"] is not True
            or type(data["receipt"]) is not dict):
        raise StorageError("envie o recibo do Hub, o relatório Unreal e confirme o vínculo")
    report, report_sha, engine = _report(data["report_text"])
    with _asset_operation(), storage.stage_lock:
        modules, request = _request(storage, project_id, module_id, task_id, request_id)
        receipt = _verified_receipt(data["receipt"], request, report, report_sha, engine)
        if request["receipt"] == receipt:
            return request
        if request["receipt"] is not None:
            raise StorageError("o pedido já tem um recibo anexado")
        _available_report(modules, request, report_sha)
        return _save_receipt(storage, project_id, modules, request, receipt, report)


def _approval(data, *extra):
    if (data.keys() != {"confirm", "operator_token", "consumer_token", *extra} or data["confirm"] is not True
            or any(not _matches(asset_gateway.TOKEN, data[key]) for key in ("operator_token", "consumer_token"))):
        raise StorageError("confirme esta operação e informe as duas credenciais do Hub")
    return data["operator_token"], data["consumer_token"]


def acquire(storage, project_id, module_id, task_id, request_id, data):
    credentials = _approval(data)
    with _asset_operation():
        with storage.stage_lock:
            _, request = _request(storage, project_id, module_id, task_id, request_id)
            if request.get("acquisition") or request["receipt"] is not None:
                return request
        ref, sha = request["ref"], request["expected_sha256"]
        gateway = asset_gateway.Gateway.from_host()
        with gateway.approved(*credentials, "download", remote=ref.split(":", 1)[0] == asset_gateway.REMOTE) as call:
            result = call("acquire", {"ref": ref, "expectedSha256": sha})["result"]
            size = result.get("bytes")
            if (result.get("ref") != ref or result.get("sha256") != sha
                    or result.get("state") not in ("cached", "validated", "promoted")
                    or type(size) is not int or not 0 < size < 2**53):
                raise StorageError("aquisição sem confirmação do asset solicitado")
        with storage.stage_lock:
            modules, request = _request(storage, project_id, module_id, task_id, request_id)
            request.update(status="acquired", acquisition={"sha256": sha, "bytes": size, "at": _now()})
            storage.write_history(project_id, "modules.json", modules)
            return request


def record_consumption(storage, project_id, module_id, task_id, request_id, data):
    credentials = _approval(data, "report_text")
    report, report_sha, engine = _report(data["report_text"])
    with _asset_operation():
        with storage.stage_lock:
            modules, request = _request(storage, project_id, module_id, task_id, request_id)
            if request["receipt"] is not None:
                if request["receipt"]["consumption"]["evidenceSha256"] == report_sha:
                    return request
                raise StorageError("o pedido já tem um recibo anexado")
            if not request.get("acquisition"):
                raise StorageError("adquira o asset deste pedido antes de registrar o consumo")
            _available_report(modules, request, report_sha)
        sha = request["expected_sha256"]
        config_hash = hashlib.sha256(_canonical(CONFIG).encode("utf-8")).hexdigest()
        query = {"sha256": sha, "importConfigHash": config_hash}
        gateway = asset_gateway.Gateway.from_host()
        with gateway.approved(*credentials, "query,import") as call:
            envelope = call("receipt", query)
            found = _receipt_asset(envelope, request, report)
            if "consumption" not in found:
                call("recordConsumption", {
                    "sha256": sha, "consumer": "unreal", "engineVersion": engine,
                    "importConfig": {"summary": SUMMARY, "config": CONFIG}, "result": "imported",
                    "counts": report["counts"], "evidenceSha256": report_sha,
                })
                envelope = call("receipt", query)
            receipt = _verified_receipt(envelope, request, report, report_sha, engine)
        with storage.stage_lock:
            modules, request = _request(storage, project_id, module_id, task_id, request_id)
            return _save_receipt(storage, project_id, modules, request, receipt, report)
