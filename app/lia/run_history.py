"""Histórico de execuções reais e avaliações humanas, sem alterar Tasks ou gates."""
from __future__ import annotations

import hashlib
import json
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath

from . import editor_runs, evidence, godot_runs, planning, unreal_adapter, validation_sessions
from .storage import MARKDOWN_DOCS, STRUCTURED_FILES, StorageError

NAME = "run_history.json"
KINDS = ("file", "log", "screenshot")
DECISIONS = ("approved", "rejected", "needs_review")
COMMON = {"id", "run_id", "type", "recorded_at"}
REVIEW_FIELDS = {"decision", "comment", "reviewer"}
CRITERION_KEY = re.compile(r"task-verify|module-acceptance-[1-9][0-9]*")


def _id(value):
    return isinstance(value, str) and bool(validation_sessions.ID.fullmatch(value))


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit and len(value) <= limit


def _valid_criterion(criterion, *, stored):
    fields = {"id", "revision", "text"} if stored else {"id", "revision"}
    return (isinstance(criterion, dict) and criterion.keys() == fields
            and _text(criterion["id"], 40) and bool(CRITERION_KEY.fullmatch(criterion["id"]))
            and isinstance(criterion["revision"], str) and bool(validation_sessions.HASH.fullmatch(criterion["revision"]))
            and (not stored or isinstance(criterion["text"], str) and bool(criterion["text"].strip())))


def _review_context(storage, pid, run):
    module_id, task_id = run["module_id"], run["task_id"]
    if not module_id or not task_id:
        return None
    module = next((item for item in planning.get_modules(storage, pid) if item["id"] == module_id), None)
    if module is None:
        return None
    task = next((item for item in module.get("tasks", []) if item.get("id") == task_id), None)
    if task is None:
        return None
    choices = []
    verify = task.get("verify")
    if isinstance(verify, str) and verify.strip():
        choices.append({"id": "task-verify", "text": verify})
    acceptance = module.get("acceptance")
    if isinstance(acceptance, list):
        choices.extend({"id": f"module-acceptance-{index}", "text": text}
                       for index, text in enumerate(acceptance, 1) if isinstance(text, str) and text.strip())
    if not choices:
        return None
    canonical = json.dumps([module_id, task_id, choices], sort_keys=True, separators=(",", ":"))
    return {"revision": hashlib.sha256(canonical.encode("ascii")).hexdigest(), "criteria": choices}


def _relative_path(value):
    path = evidence._relative_path(value)
    protected = {name.casefold() for name in (*STRUCTURED_FILES, *MARKDOWN_DOCS)}
    if (len(value) > 240 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
        or any(part.startswith(".") or part.rstrip(" .") != part or part.casefold().endswith(
            (".bak", ".pem", ".key", ".pfx", ".p12")) for part in path.parts)
        or path.parts[0].casefold() in protected):
        raise StorageError("selecione um arquivo de evidência do projeto, fora dos arquivos internos")
    return path


def validate_entries(events):
    if not isinstance(events, list):
        raise StorageError("histórico de execuções inválido")
    seen = set()
    evidence_ids = {}
    previous_reviews = {}
    for event in events:
        if (not isinstance(event, dict) or not COMMON <= event.keys()
            or not _id(event["id"]) or event["id"] in seen or not _id(event["run_id"])):
            raise StorageError("identidade de evento inválida no histórico de execuções")
        seen.add(event["id"])
        run_id = event["run_id"]
        try:
            if datetime.fromisoformat(event["recorded_at"]).utcoffset() is None:
                raise ValueError()
        except (TypeError, ValueError, OverflowError) as exc:
            raise StorageError("data de evento inválida no histórico de execuções") from exc

        if event["type"] == "evidence":
            if (event.keys() != COMMON | {"path", "kind", "origin", "sha256", "bytes"}
                or event["kind"] not in KINDS or event["origin"] != "manual_local_file"
                or not isinstance(event["sha256"], str) or not validation_sessions.HASH.fullmatch(event["sha256"])
                or type(event["bytes"]) is not int or not 0 <= event["bytes"] <= evidence.MAX_BYTES):
                raise StorageError("evidência inválida no histórico de execuções")
            _relative_path(event["path"])
            evidence_ids.setdefault(run_id, []).append(event["id"])
        elif event["type"] == "review":
            expected_ids = [f"source-{run_id}", *evidence_ids.get(run_id, ())]
            fields = COMMON | REVIEW_FIELDS | {"supersedes", "evidence_ids"}
            if (event.keys() not in (fields, fields | {"criterion"})
                or event["decision"] not in DECISIONS or not _text(event["comment"], 4000)
                or not _text(event["reviewer"], 120) or event["supersedes"] != previous_reviews.get(run_id)
                or event["evidence_ids"] != expected_ids
                or "criterion" in event and not _valid_criterion(event["criterion"], stored=True)):
                raise StorageError("revisão inválida no histórico de execuções")
            previous_reviews[run_id] = event["id"]
        else:
            raise StorageError("tipo de evento desconhecido no histórico de execuções")


def _events(storage, pid, runs):
    events = storage.read_structured(pid, NAME)
    validate_entries(events)
    if any(event["run_id"] not in runs or runs[event["run_id"]]["finished_at"] is None
           for event in events):
        raise StorageError("histórico referencia execução ausente ou sem resultado terminal")
    return events


def _public_run(run, active):
    state = run["state"]
    finished = run["finished_at"]
    if finished is None and not active:
        state = "interrupted"
    elif state in ("timed_out", "error"):
        state = "failed"
    return {key: run[key] for key in ("id", "module_id", "task_id", "started_at", "finished_at")} | {
        "kind": run["runtime_id"], "status": state,
        "result": {"code": run["result_code"], "validation_status": run["validation_status"]} if finished else None,
    }


def list_runs(storage, pid, *, include_engine=True):
    with storage.stage_lock:
        runs = [_public_run(run, validation_sessions.is_active(pid, run["id"]))
                for run in validation_sessions._load(storage, pid)]
        if include_engine:
            runs.extend(godot_runs.public_run(storage, pid, run) for run in godot_runs._load(storage, pid))
            runs.extend(editor_runs.public_run(storage, pid, run) for run in editor_runs._load(storage, pid))
            runs.extend(unreal_adapter.list_runs(storage, pid))
        return sorted(runs, key=lambda run: run["started_at"], reverse=True)


def _run_context(storage, pid, run_id, *, include_engine):
    parser = validation_sessions._load(storage, pid)
    engines = godot_runs._load(storage, pid)
    editors = editor_runs._load(storage, pid)
    unreal = unreal_adapter._load(storage, pid)
    records = (*parser, *engines, *editors, *unreal)
    runs = {run["id"]: run for run in records}
    if len(runs) != len(records):
        raise StorageError("identidade duplicada no histórico de execuções")
    run = runs.get(run_id)
    if run is None or (not include_engine and "action" in run):
        raise StorageError("execução não encontrada neste projeto")
    return run, _events(storage, pid, runs)


def _hash(storage, pid, path, *, source=False):
    if source and not validation_sessions._safe_path(path):
        raise StorageError("caminho de entrada sintática inválido")
    relative = PurePosixPath(path) if source else _relative_path(path)
    candidate = storage.project_path(pid)
    try:
        paths = [*reversed(candidate.parents), candidate]
        for part in relative.parts:
            candidate = candidate / part
            paths.append(candidate)
        for item in paths:
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise StorageError("links e pontos de redirecionamento não são permitidos como evidência")
        if source:
            data = validation_sessions._source(storage, pid, path)
            return hashlib.sha256(data).hexdigest(), len(data)
        return evidence._hash_file(evidence._file(storage, pid, path))
    except OSError as exc:
        raise StorageError("arquivo de evidência ausente ou inacessível") from exc


def _with_integrity(storage, pid, record):
    try:
        digest, size = _hash(storage, pid, record["path"], source=record["origin"] == "python-ast-input")
        integrity = "intact" if (digest, size) == (record["sha256"], record["bytes"]) else "changed"
    except StorageError:
        integrity = "unavailable"
    return {**record, "integrity": integrity}


def run_detail(storage, pid, run_id, *, include_engine=True):
    with storage.stage_lock:
        run, events = _run_context(storage, pid, run_id, include_engine=include_engine)
        engine = "action" in run
        unreal = "uproject" in run
        public = (unreal_adapter.public_run(storage, pid, run, logs=True) if unreal else
                  editor_runs.public_run(storage, pid, run, logs=True) if "engine" in run else
                  godot_runs.public_run(storage, pid, run, logs=True) if engine else
                  _public_run(run, validation_sessions.is_active(pid, run_id)))
        review_context = _review_context(storage, pid, run) if run["finished_at"] else None
    if unreal:
        source = unreal_adapter.run_evidence(run, storage.project_path(pid))
    elif engine:
        source = (editor_runs.descriptor_evidence(storage, pid, run) if "engine" in run else
                  godot_runs.descriptor_evidence(storage, pid, run))
    else:
        source = _with_integrity(storage, pid, {"id": f"source-{run_id}", "path": run["path"],
            "sha256": run["sha256"], "bytes": run["byte_count"], "origin": "python-ast-input",
            "kind": "file", "recorded_at": run["started_at"]})
    related = [item for item in events if item["run_id"] == run_id]
    return {
        "run": public,
        "evidence": [source, *(_with_integrity(storage, pid, item)
                              for item in related if item["type"] == "evidence")],
        "reviews": [event for event in related if event["type"] == "review"],
        "review_context": review_context,
    }


def _append(storage, pid, run_id, event_type, data, *, include_engine):
    with storage.stage_lock:
        if (storage.get_entry(pid) or {}).get("archived"):
            raise StorageError("reabra o projeto antes de registrar evidência ou revisão")
        run, events = _run_context(storage, pid, run_id, include_engine=include_engine)
        if run["finished_at"] is None:
            raise StorageError("somente execuções com resultado terminal aceitam evidências e revisões")
        event = {"id": uuid.uuid4().hex[:12], "run_id": run_id, "type": event_type,
                 "recorded_at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
        if event_type == "evidence":
            digest, size = _hash(storage, pid, data["path"])
            event.update(data, sha256=digest, bytes=size, origin="manual_local_file")
        else:
            related = [item for item in events if item["run_id"] == run_id]
            previous = next((item["id"] for item in reversed(related) if item["type"] == "review"), None)
            event.update(data, supersedes=previous, evidence_ids=[
                f"source-{run_id}", *(item["id"] for item in related if item["type"] == "evidence")
            ])
            if "criterion" in data:
                context = _review_context(storage, pid, run)
                if context is None or context["revision"] != data["criterion"]["revision"]:
                    raise StorageError("Os critérios mudaram. Atualize a lista e selecione o critério novamente.")
                selected = next((item for item in context["criteria"] if item["id"] == data["criterion"]["id"]), None)
                if selected is None:
                    raise StorageError("Selecione um critério da Task ou do módulo desta execução.")
                event["criterion"] = {**selected, "revision": context["revision"]}
        events.append(event)
        validate_entries(events)
        storage.write_history(pid, NAME, events)
    return event


def register_evidence(storage, pid, run_id, data, *, include_engine=True):
    if not isinstance(data, dict) or set(data) != {"path", "kind"} or data["kind"] not in KINDS:
        raise StorageError("envie caminho e tipo da evidência (arquivo, log ou captura)")
    return {**_append(storage, pid, run_id, "evidence", data, include_engine=include_engine), "integrity": "intact"}


def add_review(storage, pid, run_id, data, *, include_engine=True):
    if (not isinstance(data, dict) or data.keys() not in (REVIEW_FIELDS, REVIEW_FIELDS | {"criterion"})
        or data["decision"] not in DECISIONS or not _text(data["reviewer"], 120)
        or not _text(data["comment"], 4000)):
        raise StorageError("envie decisão, nome declarado do responsável e comentário")
    review = {key: data[key].strip() for key in REVIEW_FIELDS}
    if "criterion" in data:
        if not _valid_criterion(data["criterion"], stored=False):
            raise StorageError("envie a referência e a revisão do critério selecionado")
        review["criterion"] = data["criterion"]
    return _append(storage, pid, run_id, "review", review, include_engine=include_engine)
