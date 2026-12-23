"""Servidor HTTP da Lia Studio (stdlib puro, sem dependências de terceiros).

Serve a interface (SPA em app/static) e a API JSON em /api. Por padrão não faz
chamadas de rede; o diagnóstico opcional de serviço local consulta somente o loopback
a pedido do Dev, sem inferência. Pode ser empacotado para Windows no futuro,
ou simplesmente executado com `python run.py`.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
import os
import re
import socket
from contextlib import contextmanager, ExitStack, nullcontext
from threading import Lock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .lia import app_discovery, asset_requests, assets, bootstrap, combo_canary, combo_policy, code_drafts, conflicts, decisions as decisions_service, draft_jobs, agent_runtime, editor_runs, unreal_adapter, unreal_mcp, engine_inspection, engine_probe, engines, evidence, execution, forge_brief, gameplay_loop, godot_runs, handoff, gateway_models, legacy_ids, local_model_chat, local_model_discovery, planning, providers, qa, release, run_history, runtime_policy, sessions, skills, stages, start_routes, templates_loader, validation_sessions, vertical_slice
from .lia import agent_accounts, agent_budget, animation_authoring, forge_animation, headless, local_server, project_source, resource_catalog, unreal_development_resources, unreal_plugins
from .lia import coordination_profiles, hygiene_report, preferences
from .lia import conversation_projects, conversation_tasks
from .lia.env_contract import owner_guard, redact
from .lia.desktop_session import DesktopSession
from .lia.kernel import KernelError
from .lia.storage import (FieldError, PREFERENCES_FILE, ProjectTransitionError, RECOVERY_ACTION, Storage, StorageError,
                          resolve_root, storage_id)
from .lia import resource_admission, runtime_owner

STATIC_DIR = Path(__file__).resolve().parent / "static"
ROOT_DIR = Path(__file__).resolve().parent.parent

class _ServerStorage(Storage):
    """Aprende com o recibo publicado pelo supervisor Unreal, inclusive em ferramentas delegadas."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._unreal_unfinished = {}

    def write_history(self, pid, name, data):
        if name != unreal_adapter.NAME:
            return super().write_history(pid, name, data)
        with self.stage_lock:
            super().write_history(pid, name, data)
            previous = self._unreal_unfinished.pop(pid, set())
            unfinished = {run["id"] for run in data if run["finished_at"] is None}
            if unfinished:
                self._unreal_unfinished[pid] = unfinished
            completed = previous - unfinished
            for run in data:
                if run["id"] in completed:
                    usage = (run["result"] or {}).get("resource_usage") or {}
                    resource_admission.learn(self, run["action"], usage.get("job_peak_memory_bytes"))


storage = runtime_owner.StorageProxy()
# Instâncias avulsas de Handler usadas pelas fixtures HTTP também contam GETs.
_standalone = runtime_owner.Admissions(accepting=True)

# ---------- helpers ----------


def _body_length(handler):
    try:
        length = int(handler.headers.get("Content-Length", 0) or 0)
    except ValueError as exc:
        raise StorageError("Content-Length inválido") from exc
    if length < 0:
        raise StorageError("Content-Length inválido")
    if length > 4 * 1024 * 1024:
        raise StorageError("requisição excede o limite de 4 MB")
    return length


def _drain_denied_body(handler):
    """Consume a bounded body before closing, so TCP does not replace the 403 with a reset."""
    timeout = handler.connection.gettimeout()
    try:
        remaining = _body_length(handler)
        handler.connection.settimeout(3)
        while remaining:
            chunk = handler.rfile.read(min(remaining, 65536))
            if not chunk:
                break
            remaining -= len(chunk)
    except (OSError, StorageError):
        pass
    finally:
        handler.connection.settimeout(timeout)


def _is_roles_route(handler) -> bool:
    # Mesma normalização do roteador: segmentos vazios ("/api//preferences/roles") são ignorados.
    parts = [p for p in urlparse(getattr(handler, "path", "")).path.split("/") if p]
    return parts == ["api", "preferences", "roles"]


def _private_json(handler):
    return _is_roles_route(handler) or "conversation" in urlparse(getattr(handler, "path", "")).path.split("/")


def _read_body(handler) -> Dict[str, Any]:
    length = _body_length(handler)
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        if _private_json(handler) or _desktop(handler):
            from .lia.coord.policy import _unique
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        else:
            value = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise StorageError("corpo JSON inválido") from exc
    if not isinstance(value, dict):
        raise StorageError("corpo JSON deve ser um objeto")
    return value


def _send_json(handler, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    if _private_json(handler) and not _desktop(handler):
        handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_file(handler, path: Path, content_type: str) -> None:
    data = path.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _err(handler, status: int, message: str) -> None:
    _send_json(handler, {"error": message}, status)


def _tier_payload(observed: dict) -> dict:
    """Adapta apenas campos normalizados, nunca a resposta bruta do gateway."""
    return {"data":[{"id":observed["tier_id"], "capabilities":observed["capabilities"],
                     "context_window":observed["context_window"]}]}


# ---------- rotas de projeto ----------


def _local_engine_access(handler):
    # Acesso à engine e logs só na API local, nunca no preview de rede.
    return (handler is not None and handler.server.server_address[0] == "127.0.0.1"
            and handler.client_address[0] == "127.0.0.1")


def _desktop(handler):
    session = getattr(getattr(handler, "server", None), "desktop_session", None)
    return session if isinstance(session, DesktopSession) else None


def _window(handler):
    session = _desktop(handler)
    if (session and _local_engine_access(handler) and not getattr(handler.server, "coordinator_only", False)
            and session.authenticated(handler.headers)):
        return session
    return None


def _require_window(handler):
    session = _window(handler)
    if not session:
        raise FieldError("Authorization", "operação reservada à janela local", "sessão do Lia Studio",
                         "abra a janela do Lia Studio", status=403)
    return session


def _bearer(handler):
    return (_local_engine_access(handler) and local_server.owner_authorized(
        handler.headers.get("Authorization"), getattr(handler.server, "owner_verifier", None)))


def _require_local_owner(handler):
    if not _window(handler) and not _bearer(handler):
        raise FieldError("Authorization", "operação reservada ao proprietário local", "credencial Bearer do proprietário",
                         "use o terminal privado do proprietário e a credencial configurada neste armazenamento", status=403)


def _require_policy_owner(handler, pid):
    if _desktop(handler) or headless.coordinator_required(storage, pid):
        _require_local_owner(handler)


def _consent(handler, body, *, window_only=False):
    """Terminal keeps its bearer contract. Only the window can present native consent."""
    if not window_only and _bearer(handler):
        return None
    window = _require_window(handler)
    if "consent_id" in body and not agent_accounts.valid_id(body["consent_id"]):
        raise StorageError("identificador de confirmação inválido")
    consent_id = body.pop("consent_id", None)

    def gate(action, subject, message, *, preview_only=False, require=False):
        if preview_only and consent_id is not None:
            raise StorageError("confirme a política com a revisão da prévia")
        return window.gate(action, subject, message, consent_id, require=require)

    return gate


def _setup(handler):
    session = _require_window(handler)
    clis = agent_runtime.discover_clis()
    accounts = agent_accounts.list_accounts(storage, clis)["accounts"]
    ready = any(a["enabled"] and not a.get("profile_issue") and a["subscription_only"] and a["agent"] in clis
                and (a["last_verification"] or {}).get("state") == "connected" for a in accounts)
    ready_owner = session.credential == local_server.owner_credential(storage.projects_dir)
    return {"owner": "ready" if ready_owner else "needs_consent",
            "clis": [{"agent": agent, "available": agent in clis,
                      "reason": None if agent in clis else
                      f"{label} não encontrado. Confira o executável local, o PATH e a instalação npm ou nvm."}
                     for agent, label in agent_runtime.AGENTS.items()],
            "accounts": accounts,
            "discoverable_accounts": agent_accounts.discoverable(storage, session.ref_key),
            "next": "account" if not ready else "ready" if any(
                not p.get("archived") for p in storage.list_projects()) else "project"}


def _inspect_forge_source(handler) -> None:
    if not _local_engine_access(handler):
        _err(handler, 403, "inspeção de especificação exige Studio local em loopback")
        return
    try:
        if handler.headers.get_content_type() == forge_animation.SPEC_MEDIA_TYPE:
            lengths = handler.headers.get_all("Content-Length", [])
            if (handler.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or not re.fullmatch(r"[0-9]+", lengths[0].strip())):
                raise StorageError("Content-Length inválido")
            try:
                length = int(lengths[0])
            except ValueError:
                raise StorageError("Content-Length inválido") from None
            if length > forge_animation.MAX_BYTES:
                _err(handler, 413, "a especificação não pode exceder 4 MiB")
                return
            raw = handler.rfile.read(length)
            if len(raw) != length:
                raise StorageError("corpo da especificação incompleto")
            result = forge_animation.inspect_bytes(raw)
        else:
            body = _read_body(handler)
            if set(body) != {"sourceText"}:
                raise StorageError("envie somente o texto da especificação Forge V1")
            result = forge_animation.inspect_source(body["sourceText"])
    except StorageError as exc:
        _err(handler, 400, str(exc))
        return
    except (ValueError, RecursionError):
        _err(handler, 400, "corpo JSON inválido")
        return
    _send_json(handler, result)


_PROJECT_READ_POSTS = {
    ("handoff", "preview"), ("forge-brief", "preview"), ("export",),
    ("engine-inspection",), ("engine-inspection", "external"),
}


def _project_admission(pid, sub, method):
    # A transição fecha o próprio portão. Admiti-la como mutação faria
    # a drenagem esperar pela própria requisição.
    if method == "GET" or (method == "DELETE" and not sub):
        return nullcontext()
    if method == "POST" and (tuple(sub) in _PROJECT_READ_POSTS or sub in (["archive"], ["reopen"])):
        return nullcontext()
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] in ("draft", "draft-jobs"):
        kind = "preview" if sub[3] == "draft" else "draft-job"
        return draft_jobs.reservation(storage, pid, kind)
    return storage.kernel.admit(pid, "mutation")


def api_projects(handler, pid: Optional[str], sub: list, method: str, body, query, *, reserved=None) -> Any:
    if method == "GET" and pid is None:
        return {"projects": [project_source.project_details(p) for p in storage.list_projects()]}

    if method == "POST" and pid is None:
        if set(body) - {"name", "location", "start_route", "project_type"}:
            raise StorageError("campos inválidos ao criar projeto")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise StorageError("nome obrigatório")
        location = body.get("location")
        if location is not None and not isinstance(location, str):
            raise StorageError("local do projeto deve ser um caminho textual")
        entry = storage.create_project(name.strip(), location, body.get("start_route", "guided"),
                                       project_type=body.get("project_type", "game"))
        return entry, 201

    if pid is None:
        raise StorageError("requisição inválida")

    # As rotas de editor do proprietário também podem ser chamadas sem uma
    # política headless. Um vínculo Git genérico não autoriza essas operações.
    engine_route = sub and sub[0] in ("engine-inspection", "editor-runs", "unreal", "godot")
    worker_engine = len(sub) == 3 and sub[0] == "agent-runs" and sub[2] in ("editor", "unreal")
    if (sub == ["engine-inspection"] or (sub == ["engines"] and method == "POST")
            or ((engine_route or worker_engine) and _local_engine_access(handler))):
        source = (storage.get_entry(pid) or {}).get("source")
        if isinstance(source, dict) and source.get("engine") == "generic":
            raise StorageError("o projeto genérico não oferece operações de engine")

    if sub == ["conversation"]:
        window = _require_window(handler)
        if method == "GET":
            return conversation_tasks.history(storage, pid)
        if method == "POST":
            return conversation_tasks.transition(storage, pid, body, window)
        raise StorageError("operação de conversa inválida")

    if method == "GET" and not sub:
        entry = storage.get_entry(pid)
        if not entry:
            raise StorageError("projeto não encontrado")
        decisions = storage.read_structured(pid, "decisions.json")
        modules = planning.get_modules(storage, pid)
        conflicts_list = conflicts.detect_conflicts(decisions)
        gate = stages.evaluate(storage, pid)
        game = entry["project_type"] == "game"
        return {
            "entry": project_source.project_details(entry),
            "stage_gate": gate,
            "health": stages.health(storage, pid, gate),
            "docs": storage.list_docs(pid),
            "decisions": decisions,
            "decisions_revision": decisions_service.revision(decisions),
            "decisions_projection_modified": decisions_service.projection_modified(storage, pid, decisions),
            "conflicts": conflicts_list,
            "modules": modules,
            "module_blockers": planning.dependency_report(modules),
            "recent_sessions": sessions.list_sessions(storage, pid)[-5:],
            "recent_validations": validation_sessions.list_sessions(storage, pid)[-5:],
            "recent_code_changes": code_drafts.list_changes(storage, pid)[-5:],
            "recent_draft_jobs": draft_jobs.list_jobs(storage, pid)[-5:],
            "runtime_policy": runtime_policy.snapshot(storage, pid),
            "qa": qa.get_verifications(storage, pid),
            "release": release.get_release(storage, pid),
            "resume": planning.build_resume(storage, pid),
            "engine": engines.get_profile(storage, pid) if game else None,
            "engine_catalog": engines.get_catalog() if game else [],
            "providers": providers.describe_runtime(storage),
        }

    if method == "PUT" and sub == ["general"]:
        if set(body) != {"name", "description", "revision"}:
            raise StorageError("informe apenas nome, descrição e revisão do projeto")
        try:
            return project_source.project_details(storage.save_general(pid, **body))
        except FieldError as exc:
            current = storage.get_entry(pid)
            if exc.status == 409 and current:
                exc.payload["current"] = project_source.project_details(current)
            raise

    if method == "PUT" and not sub:
        if set(body) != {"name"}:
            raise StorageError("edite apenas o nome aqui; estados exigem fluxos próprios")
        if not isinstance(body["name"], str) or not body["name"].strip():
            raise StorageError("nome obrigatório")
        return storage.update_entry(pid, name=body["name"].strip())

    if method == "POST" and sub == ["export"]:
        if not _local_engine_access(handler):
            return {"error": "exportação exige o Studio local em loopback"}, 403
        if set(body) != {"documents", "confirm"}:
            return storage.export_project(pid, body.get("dest_dir"))
        _require_local_owner(handler)
        return handler.response_stack.enter_context(storage.export_documents(pid, body["documents"], confirm=body["confirm"]))

    if method == "POST" and sub == ["engine-inspection", "external"]:
        if not _local_engine_access(handler):
            return {"error": "inspeção externa requer Studio em loopback"}, 403
        if set(body) != {"engine", "path", "confirm"}:
            raise StorageError("envie engine, descritor absoluto e confirmação")
        return engine_inspection.inspect_external(storage, pid, body["engine"], body["path"], body["confirm"])
    if method == "POST" and sub == ["engine-inspection"]:
        if set(body) != {"path", "confirm"}:
            raise StorageError("envie caminho relativo do descritor e confirmação")
        return engine_inspection.inspect_project(storage, pid, body["path"], body["confirm"])

    if method == "GET" and sub == ["stage"]:
        gate = stages.evaluate(storage, pid)
        return {"gate": gate, "health": stages.health(storage, pid, gate)}
    if method == "POST" and sub == ["stage"]:
        gate = stages.advance(storage, pid, body.get("target"), body.get("approved"), body.get("note"))
        return {"gate": gate, "health": stages.health(storage, pid, gate)}

    if method == "DELETE" and not sub:
        confirm = query.get("confirm", ["false"])[0].lower() == "true"
        storage.transition(pid, "delete", confirm=confirm)
        return {"deleted": True}

    if method == "POST" and sub == ["archive"]:
        return storage.transition(pid, "archive")
    if method == "POST" and sub == ["reopen"]:
        return storage.transition(pid, "reopen")

    if method == "GET" and sub[0] == "docs" and len(sub) == 2:
        return {"doc": sub[1], "content": storage.read_doc(pid, sub[1])}
    if method == "PUT" and sub[0] == "docs" and len(sub) == 2:
        storage.write_doc(pid, sub[1], body.get("content", ""))
        return {"saved": sub[1]}

    if method == "POST" and sub == ["bootstrap"]:
        result = bootstrap.run_bootstrap(storage, pid, body.get("answers", {}))
        return result, 201

    if method == "GET" and sub == ["modules"]:
        modules = planning.get_modules(storage, pid)
        return {"modules": modules, "module_blockers": planning.dependency_report(modules)}
    if method == "POST" and sub == ["modules"]:
        return planning.create_module(storage, pid, body), 201
    if method == "PUT" and sub and sub[0] == "modules" and len(sub) == 2:
        return planning.update_module(storage, pid, sub[1], body)

    if method == "POST" and sub and sub[0] == "modules" and len(sub) == 3 and sub[2] == "tasks":
        return planning.create_task(storage, pid, sub[1], body), 201
    if method == "PUT" and sub and sub[0] == "modules" and len(sub) == 4 and sub[2] == "tasks":
        return planning.update_task(storage, pid, sub[1], sub[3], body)

    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "asset-request":
        _require_local_owner(handler)
        request, created = asset_requests.create(storage, pid, sub[1], sub[2], body)
        return request, 201 if created else 200
    if (method == "PUT" and len(sub) == 6 and sub[0] == "tasks"
            and sub[3] == "asset-request" and sub[5] == "receipt"):
        _require_local_owner(handler)
        return asset_requests.attach_receipt(storage, pid, sub[1], sub[2], sub[4], body)
    if (method == "POST" and len(sub) == 6 and sub[0] == "tasks"
            and sub[3] == "asset-request" and sub[5] in ("acquire", "consumption")):
        _require_local_owner(handler)
        action = asset_requests.acquire if sub[5] == "acquire" else asset_requests.record_consumption
        return action(storage, pid, sub[1], sub[2], sub[4], body)
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "execute":
        return execution.simulate_execution(storage, pid, sub[1], sub[2],
                                            approved=body.get("approved", False),
                                            preview_digest=body.get("preview_digest"))
    if method == "GET" and sub == ["sessions"]:
        return {"sessions": sessions.list_sessions(storage, pid)}
    if method == "GET" and sub == ["code-changes"]:
        return {"changes": code_drafts.list_changes(storage, pid)}
    if method == "GET" and sub == ["draft-jobs"]:
        return {"jobs": draft_jobs.list_jobs(storage, pid)}
    if method == "GET" and len(sub) == 2 and sub[0] == "draft-jobs":
        return draft_jobs.get_job(storage, pid, sub[1])
    if method == "POST" and len(sub) == 3 and sub[0] == "draft-jobs" and sub[2] == "cancel":
        if set(body) != {"confirm"}:
            raise StorageError("envie confirmação do cancelamento")
        return draft_jobs.cancel(storage, pid, sub[1], body["confirm"])
    if method == "POST" and len(sub) == 3 and sub[0] == "draft-jobs" and sub[2] == "review":
        if set(body) != {"diff_sha256", "confirm"}:
            raise StorageError("envie hash do diff e confirmação da revisão")
        return draft_jobs.acknowledge(storage, pid, sub[1], body["diff_sha256"], body["confirm"])
    if method == "GET" and sub == ["runtime-policy"]:
        return runtime_policy.snapshot(storage, pid)
    if method == "POST" and sub == ["runtime-policy", "project-deny"]:
        if set(body) != {"capability", "action", "revision", "confirm"}:
            raise StorageError("envie capacidade, ação, revisão e confirmação")
        return runtime_policy.change_project_deny(storage, pid, body["capability"],
                                                  body["action"], body["revision"], body["confirm"])
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "runtime-policy":
        if set(body) != {"capability", "action", "revision", "confirm"}:
            raise StorageError("envie capacidade, ação, revisão e confirmação")
        return runtime_policy.change_task(storage, pid, sub[1], sub[2], body["capability"],
                                          body["action"], body["revision"], body["confirm"])
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "create-python":
        if set(body) != {"path", "confirm"}:
            raise StorageError("envie arquivo e confirmação")
        return code_drafts.create_stub(storage, pid, sub[1], sub[2], body["path"], body["confirm"]), 201
    if (method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] in ("draft", "draft-jobs")
            and "skill_id" in body and not _local_engine_access(handler)):
        return {"error": "rascunhos com Skill exigem o Studio local em loopback"}, 403
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "draft-jobs":
        if set(body) not in ({"path", "model", "confirm_send"},
                             {"path", "model", "confirm_send", "skill_id"}):
            raise StorageError("envie arquivo, modelo, Skill opcional e confirmação")
        return draft_jobs.start(storage, pid, sub[1], sub[2], body["path"], body["model"],
                                body.get("skill_id"), body["confirm_send"], reserved=reserved), 202
    if method == "POST" and len(sub) == 4 and sub[0] == "tasks" and sub[3] == "draft":
        if set(body) not in ({"path", "model", "confirm_send"},
                             {"path", "model", "confirm_send", "skill_id"}):
            raise StorageError("envie arquivo, modelo, Skill opcional e confirmação do envio")
        return code_drafts.preview(storage, pid, sub[1], sub[2], body["path"],
                                   body["model"], body["confirm_send"], body.get("skill_id"),
                                   cancel=reserved[0] if reserved else None)
    if method == "POST" and sub == ["code-changes", "apply"]:
        if set(body) != {"proposal_id", "confirm"}:
            raise StorageError("envie proposta e confirmação")
        return code_drafts.apply(storage, pid, body["proposal_id"], body["confirm"]), 201
    if sub and sub[0] == "editor-runs":
        if not _local_engine_access(handler):
            return {"error": "editores requerem Studio local em loopback"}, 403
        if method == "GET" and sub == ["editor-runs"]:
            return {"configurations": editor_runs.get_config(storage, pid)}
        if method == "PUT" and len(sub) == 2 and sub[1] in editor_runs.ENGINES:
            return editor_runs.save_config(storage, pid, sub[1], body)
        if method == "POST" and len(sub) == 3 and sub[1] in editor_runs.ENGINES and sub[2] == "launch":
            _require_policy_owner(handler, pid)
            return editor_runs.launch(storage, pid, sub[1], body), 201
        if method == "POST" and len(sub) == 3 and sub[1] == "cancel":
            return editor_runs.cancel(storage, pid, sub[2], body)
        raise StorageError("rota do editor desconhecida")
    if sub and sub[0] == "unreal-mcp":
        if not _local_engine_access(handler):
            return {"error": "o Unreal MCP requer o Studio local em loopback"}, 403
        raise StorageError("use a descoberta Unreal MCP no editor vinculado; chamadas diretas aguardam autorização por ferramenta")
    if (sub, method) in ((["capabilities"], "GET"), (["engine-readiness"], "GET"), (["delegate"], "POST")):
        if not _local_engine_access(handler):
            return {"error": "as operações headless exigem o Studio em loopback"}, 403
        if sub == ["engine-readiness"]:
            return headless.engine_readiness(storage, pid)
        if method == "GET":
            return headless.capabilities(storage, pid)
        result = headless.delegate(storage, pid, body)
        if result.get("status") == "queued":
            return result, 202
        return result, 200 if result["reused"] else 201

    if sub[:1] == ["approvals"]:
        if not _local_engine_access(handler):
            return {"error": "autorizações exigem o Studio local em loopback"}, 403
        if sub == ["approvals"] and method == "POST":
            if body.get("action") == headless.DEVELOPMENT:
                return headless.grant_development(storage, pid, body, consent=_consent(handler, body))
            return headless.request_approval(storage, pid, body)
        if method == "GET" and len(sub) <= 2:
            return headless.approval_status(storage, pid, sub[1] if len(sub) == 2 else None)
        if len(sub) == 2 and method == "PUT":
            return headless.decide_approval(storage, pid, sub[1], body, consent=_consent(handler, body))
        raise StorageError("rota de autorizações desconhecida")

    if sub == ["context"] and method == "GET":
        if not _local_engine_access(handler):
            return {"error": "o contexto do jogo requer o Studio local em loopback"}, 403
        if query.keys() - {"doc"}:
            raise StorageError("use apenas parâmetros doc para selecionar documentos")
        return project_source.context(storage, pid, query.get("doc", []))

    if sub == ["knowledge"] and method == "GET":
        if not _local_engine_access(handler):
            return {"error": "o conhecimento técnico do projeto exige Studio local"}, 403
        terms = query.get("query", [])
        candidates = query.get("include_candidates", ["false"])
        if (query.keys() - {"query", "include_candidates"} or len(terms) != 1 or not 1 <= len(terms[0]) <= 600
                or candidates not in (["false"], ["true"])):
            raise FieldError("query", "consulta técnica inválida", "um texto de até 600 caracteres",
                             "informe um problema, código de erro ou recurso da engine")
        return {"references": project_source.knowledge_for_task(storage, pid, terms[0], include_candidates=candidates == ["true"])}

    if sub and sub[0] in ("agent-runtime", "agent-runs", "agent-chains"):
        if not _local_engine_access(handler):
            return {"error": "o Agent Runtime requer o Studio local em loopback"}, 403
        if method == "POST" and sub == ["agent-runtime", "suggest"]:
            if set(body) != {"module_id", "task_id"}:
                raise StorageError("informe module_id e task_id")
            return agent_runtime.suggest(storage, pid, body["module_id"], body["task_id"])
        if method == "GET" and sub == ["agent-runtime", "auth"]:
            return agent_runtime.auth_overview(storage, pid)
        if sub == ["agent-runtime"]:
            if method == "GET":
                return agent_runtime.get_config(storage, pid)
            if method == "PUT":
                _require_policy_owner(handler, pid)
                consent = _consent(handler, body) if _desktop(handler) else None
                return agent_runtime.public_config(agent_runtime.save_config(storage, pid, body, consent=consent))
        if method == "PUT" and sub == ["agent-runtime", "parallel-edits"]:
            return agent_runtime.set_parallel_edits(storage, pid, body, consent=_consent(handler, body))
        if sub == ["agent-runs"]:
            if method == "GET":
                return {"runs": agent_runtime.list_runs(storage, pid)}
            if method == "POST":
                if set(body) >= {"mode", "instruction"} and "prompt" not in body:
                    body = dict(body)
                    body["prompt"] = agent_runtime.compose_brief(
                        storage, pid, body.get("module_id", ""), body.get("task_id", ""), body.pop("instruction"),
                        mode=body["mode"], tier=body.get("tier", "T1"))
                result = agent_runtime.run(storage, pid, body)
                return result, 202 if result.get("status") == "queued" else 201
        if method == "POST" and sub == ["agent-runs", "coordinate"]:
            return agent_runtime.coordinate(storage, pid, body), 201
        if method == "GET" and sub == ["agent-chains"]:
            return {"chains": agent_runtime.list_chains(storage, pid)}
        if method == "POST" and len(sub) == 3 and sub[0] == "agent-chains" and sub[2] == "resume":
            return agent_runtime.resume_chain(storage, pid, sub[1], body), 201
        if method == "GET" and len(sub) == 2 and sub[0] == "agent-chains":
            return agent_runtime.get_chain(storage, pid, sub[1])
        if sub[0] == "agent-runs" and len(sub) >= 2:
            if method == "POST" and sub[2:] == ["editor"]:
                return headless.editor_operation(storage, pid, sub[1], body)
            if method == "PUT" and sub[2:] == ["owner-review"]:
                return headless.accept_as_owner(storage, pid, sub[1], body, consent=_consent(handler, body))
            if method == "POST" and sub[2:] == ["continue"]:
                return headless.resume(storage, pid, sub[1], body), 201
            if method == "POST" and sub[2:] == ["unreal"]:
                scoped = getattr(handler.server, "coordinator_only", False) or headless.coordinator_required(storage, pid)
                if not scoped:
                    run = agent_runtime.get_run(storage, pid, sub[1])
                    scoped = bool(run.get("execution_policy", {}).get("unreal_contained"))
                validate = headless.validate_edit if scoped else agent_runtime.verify_with_unreal
                outcome = validate(storage, pid, sub[1], body)
                return outcome, 200 if outcome.get("reused") else 201
            if method == "POST" and sub[2:] == ["reconcile"]:
                return headless.reconcile_edit(storage, pid, sub[1], body)
            if method == "POST" and sub[2:] == ["confirm-interruption"]:
                return agent_runtime.confirm_interruption(storage, pid, sub[1], body)
            if method == "GET" and len(sub) == 2:
                return agent_runtime.get_run(storage, pid, sub[1], include_handoff=query.get("handoff") == ["1"])
            if method == "GET" and sub[2:] == ["diff"]:
                return agent_runtime.read_diff(storage, pid, sub[1])
            if method == "GET" and sub[2:] == ["reply"]:
                return agent_runtime.read_reply(storage, pid, sub[1])
            if method == "POST" and sub[2:] == ["cancel"]:
                return agent_runtime.cancel(storage, pid, sub[1], body)
            if method == "POST" and sub[2:] == ["review"]:
                scoped = getattr(handler.server, "coordinator_only", False) or headless.coordinator_required(storage, pid)
                if not scoped and (_desktop(handler) or body.get("decision") == "accept"):
                    _require_local_owner(handler)
                # A worker may reach loopback without cookies. Only the owner
                # can accept its work here, including under a standing grant.
                if _desktop(handler) and not _bearer(handler) and body.get("decision") == "accept":
                    consent = _consent(handler, body)
                    with storage.stage_lock:
                        run = agent_runtime.get_run(storage, pid, sub[1])
                        preview = headless.delivery_consent(storage, consent, pid, sub[1], run, body,
                                                            "technical_review" if scoped else "accept_delivery")
                        if preview:
                            return preview
                        if scoped:
                            return headless.review_edit(storage, pid, sub[1], body, owner=True)
                        return agent_runtime.review(storage, pid, sub[1], body)
                if scoped:
                    return headless.review_edit(storage, pid, sub[1], body, owner=_bearer(handler))
                return agent_runtime.review(storage, pid, sub[1], body)
        raise StorageError("rota do Agent Runtime desconhecida")
    if method == "GET" and (sub == ["development-resources"]
                            or sub == ["unreal", "development-resources"] and "query" in query):
        if not _local_engine_access(handler):
            return {"error": "a consulta de recursos exige o Studio local em loopback"}, 403
        terms = query.get("query", [])
        if (body or query.keys() != {"query"} or len(terms) != 1
                or not terms[0].strip() or len(terms[0]) > 1200):
            raise FieldError("query", "consulta de recursos inválida", "um texto de até 1200 caracteres",
                             "envie GET com um único parâmetro query e sem corpo")
        return {"references": project_source.resources_for_task(storage, pid, terms[0], local_preview=True),
                "context_authority": "reference"}

    if sub and sub[0] == "unreal":
        if not _local_engine_access(handler):
            return {"error": "o adapter Unreal requer o Studio local em loopback"}, 403
        if method == "POST" and sub == ["unreal", "mcp", "discover"]:
            return unreal_mcp.discover(storage, pid, body)
        if method == "POST" and sub == ["unreal", "mcp", "tags"]:
            return unreal_mcp.read_tags(storage, pid, body), 201
        if method == "POST" and sub == ["unreal", "mcp", "plugins"]:
            return unreal_mcp.read_plugins(storage, pid, body), 201
        if method == "GET" and sub == ["unreal", "installs"]:
            return {"installs": unreal_adapter.discover_installs()}
        if method == "GET" and sub == ["unreal", "plugins"]:
            if getattr(handler.server, "coordinator_only", False):
                return headless.unreal_plugin_status(storage, pid, query)
            return unreal_plugins.inventory(storage, pid)
        if sub == ["unreal", "development-resources"]:
            if method != "GET":
                return {"error": "o inventário de recursos Unreal aceita apenas GET"}, 405
            if body or urlparse(handler.path).query:
                raise StorageError("use GET sem corpo, com query de até 1200 caracteres ou sem parâmetros para o inventário")
            if getattr(handler.server, "coordinator_only", False):
                return headless.unreal_resource_inventory(storage, pid)
            return unreal_development_resources.inventory(storage, pid)
        if method == "POST" and sub == ["unreal", "plugins", "plan"]:
            return unreal_plugins.plan(storage, pid, body)
        if method == "POST" and sub == ["unreal", "plugins", "apply"]:
            _require_policy_owner(handler, pid)
            return unreal_plugins.apply_plan(storage, pid, body)
        if method == "POST" and sub == ["unreal", "inspect"]:
            if set(body) != {"uproject"} or type(body["uproject"]) is not str:
                raise StorageError("informe o caminho do .uproject")
            return unreal_adapter.inspect_project(body["uproject"])
        if method == "GET" and sub == ["unreal", "workspace"]:
            return unreal_adapter.workspace(storage, pid)
        if method == "GET" and sub == ["unreal", "runs"]:
            return {"runs": unreal_adapter.list_runs(storage, pid)}
        if method == "GET" and len(sub) == 3 and sub[1] == "runs":
            return unreal_adapter.get_run(storage, pid, sub[2])
        if method == "POST" and sub == ["unreal", "run"]:
            _require_policy_owner(handler, pid)
            return unreal_adapter.run(storage, pid, body), 201
        if method == "POST" and len(sub) == 3 and sub[1] == "cancel":
            return unreal_adapter.cancel(storage, pid, sub[2], body)
        raise StorageError("rota Unreal desconhecida")
    if sub and sub[0] == "godot":
        if not _local_engine_access(handler):
            return {"error": "a integração Godot requer o Studio local"}, 403
        if method == "GET" and sub == ["godot"]:
            return godot_runs.get_config(storage, pid)
        if method == "POST" and sub == ["godot", "inspect"]:
            return godot_runs.inspect(storage, pid, body)
        if method == "PUT" and sub == ["godot"]:
            return godot_runs.save_config(storage, pid, body)
        if method == "POST" and sub == ["godot", "runs"]:
            _require_policy_owner(handler, pid)
            return godot_runs.launch(storage, pid, body), 201
        if method == "POST" and len(sub) == 4 and sub[1] == "runs" and sub[3] == "cancel":
            return godot_runs.cancel(storage, pid, sub[2], body)

    if method == "GET" and sub == ["runs"]:
        return {"runs": run_history.list_runs(storage, pid, include_engine=_local_engine_access(handler))}
    if method == "GET" and len(sub) == 2 and sub[0] == "runs":
        return run_history.run_detail(storage, pid, sub[1], include_engine=_local_engine_access(handler))
    if method == "POST" and len(sub) == 3 and sub[0] == "runs":
        if sub[2] == "evidence":
            return run_history.register_evidence(storage, pid, sub[1], body, include_engine=_local_engine_access(handler)), 201
        if sub[2] == "reviews":
            return run_history.add_review(storage, pid, sub[1], body, include_engine=_local_engine_access(handler)), 201
    if method == "GET" and sub == ["validation-sessions"]:
        return {"sessions": validation_sessions.list_sessions(storage, pid)}
    if method == "POST" and len(sub) == 3 and sub[0] == "validation-sessions" and sub[2] == "cancel":
        if set(body) != {"confirm"}:
            raise StorageError("envie confirmação do cancelamento")
        return validation_sessions.request_cancel(storage, pid, sub[1], body["confirm"])
    if method == "POST" and sub == ["validation-sessions"]:
        if set(body) != {"module_id", "task_id", "path", "confirm"}:
            raise StorageError("envie módulo, tarefa, arquivo e confirmação")
        return validation_sessions.run_syntax_check(storage, pid, body["module_id"],
                         body["task_id"], body["path"], body["confirm"]), 201

    if method == "GET" and sub == ["conflicts"]:
        return {"conflicts": conflicts.detect_conflicts(storage.read_structured(pid, "decisions.json"))}

    if method == "GET" and sub == ["decisions"]:
        return decisions_service.snapshot(storage, pid)
    if method == "POST" and sub == ["decisions"]:
        return decisions_service.save(storage, pid, body), 201
    if method == "PUT" and len(sub) == 2 and sub[0] == "decisions":
        return decisions_service.save(storage, pid, body, index=sub[1])

    if method == "GET" and sub == ["gameplay-loop"]:
        return gameplay_loop.snapshot(storage, pid)
    if method == "PUT" and sub == ["gameplay-loop"]:
        return gameplay_loop.save_hypothesis(storage, pid, body)
    if method == "POST" and sub == ["gameplay-loop", "observations"]:
        return gameplay_loop.add_observation(storage, pid, body), 201

    if sub[:1] == ["assets"] and not _local_engine_access(handler):
        return {"error": "catálogo de assets disponível somente no Studio local"}, 403
    if sub[:2] == ["assets", "resource-catalog"]:
        if method == "GET" and len(sub) == 2:
            return {"configured": resource_catalog.configured(), "links": assets.list_resource_links(storage, pid)}
        if method == "POST" and sub[2:] == ["search"]:
            storage.project_path(pid)
            return resource_catalog.search(body)
        if method == "POST" and sub[2:] == ["links"]:
            return assets.link_resource(storage, pid, body), 201
        if method == "POST" and len(sub) == 5 and sub[2] == "links" and sub[4] == "materialize":
            return assets.materialize_resource(storage, pid, sub[3], body)
        if method == "DELETE" and len(sub) == 4 and sub[2] == "links":
            return assets.unlink_resource(storage, pid, sub[3], body)
        raise StorageError("rota do Resource Catalog desconhecida")
    if method == "GET" and sub == ["assets"]:
        return {"assets": assets.list_assets(storage, pid)}
    if method == "POST" and sub == ["assets"]:
        return assets.register(storage, pid, body), 201
    if method == "PUT" and len(sub) == 2 and sub[0] == "assets":
        return assets.update(storage, pid, sub[1], body)

    if method == "GET" and sub == ["evidence"]:
        return {"evidence": evidence.list_records(storage, pid)}
    if method == "POST" and sub == ["evidence"]:
        return evidence.register(storage, pid, body), 201

    if method == "GET" and sub == ["vertical-slice"]:
        return vertical_slice.review(storage, pid)

    if method == "GET" and sub == ["qa"]:
        return {"qa": qa.get_verifications(storage, pid)}
    if method == "POST" and sub == ["qa"]:
        return qa.add_verification(storage, pid, body), 201
    if method == "PUT" and sub and sub[0] == "qa" and len(sub) == 2:
        return qa.update_verification(storage, pid, sub[1], body)

    if method == "GET" and sub == ["release"]:
        return {"release": release.get_release(storage, pid)}
    if method == "PUT" and sub == ["release"]:
        return release.save_release(storage, pid, body)

    if method == "GET" and sub == ["resume"]:
        return planning.build_resume(storage, pid)

    if method == "POST" and sub == ["forge-brief", "preview"]:
        return forge_brief.preview(storage, pid, body)

    if method == "GET" and sub == ["handoff"]:
        return handoff.get_saved(storage, pid)
    if method == "POST" and sub == ["handoff", "preview"]:
        return handoff.preview(storage, pid, body.get("module_id"), body.get("task_id"))
    if method == "POST" and sub == ["handoff"]:
        return handoff.save(storage, pid, body.get("module_id"), body.get("task_id"),
                            body.get("digest"), confirm=body.get("confirm"),
                            replace=body.get("replace", False))

    if method == "GET" and sub == ["engines"]:
        return {"catalog": engines.get_catalog(), "profile": engines.get_profile(storage, pid)}
    if method == "POST" and sub == ["engines"]:
        return engines.set_profile(storage, pid, body.get("engine_id", "generic"))

    raise StorageError("rota não encontrada")


# ---------- rota de exemplo ----------


def create_example_project() -> Dict[str, Any]:
    answers = {
        "idea": "Um jogo calmo onde você cultiva ilhas flutuantes à noite e resolve pequenos mistérios.",
        "experience": "Sentimento de paz, curiosidade e descoberta tranquila.",
        "audience": "Jogadores casuais, 12+",
        "platform": "PC (Windows)",
        "pillars": ["Exploração calma", "Mistérios leves", "Progressão sem pressa"],
        "restrictions": "Orçamento pequeno; time de 1 pessoa.",
        "references": [{"name": "Stardew Valley", "origin": "ConcernedApe", "use": "referência de loop calmo"}],
        "vertical_slice": "Demo: uma ilha, colher, um mistério resolvel. [proposto]",
    }
    pid = storage.create_project("Exemplo — Lia Demo (demonstrativo)")["id"]
    with storage.kernel.admit(pid, "mutation"):
        storage.update_entry(pid, phase="plan",
                             next_step="Explore os fluxos: docs, plano, tarefas, QA e release.")
        bootstrap.run_bootstrap(storage, pid, answers)
        planning.create_module(storage, pid, {
            "name": "Slice de validação",
            "description": "Primeira fatia demonstrável.",
            "depends_on": [],
            "acceptance": ["Ilha carrega", "Colheita funciona", "Mistério resolvel"],
            "status": "em andamento",
        })
        return storage.get_entry(pid)


# ---------- handler ----------


@contextmanager
def _coordinator_mutation(server, parts):
    validation = len(parts) == 6 and parts[3] == "agent-runs" and parts[5] == "unreal"
    if not validation:
        with server.coordinator_mutation:
            yield
        return
    # Hashing a retained engine can take minutes. Stop must see that work, but
    # independent requests and revocation must still reach their own storage locks.
    with server.coordinator_mutation:
        server.pending_validations = getattr(server, "pending_validations", 0) + 1
    try:
        yield
    finally:
        with server.coordinator_mutation:
            server.pending_validations -= 1


class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        if _desktop(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "frame-ancestors 'none'; base-uri 'none'; "
                             "form-action 'self'; connect-src 'self'; img-src 'self' data: blob:; "
                             "object-src 'none'; frame-src 'none'; script-src 'self' 'unsafe-inline'")
        super().end_headers()

    def log_message(self, *args):  # silencia logs verbosos
        pass

    def _dispatch_api(self) -> Optional[Tuple[Any, int]]:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        query = parse_qs(parsed.query)
        method = self.command

        body = self._body
        # API histórica permanece como alias, sem expor marca/ID antigo no código da UI.
        if len(parts) == 4 and parts[:2] == ["api", "providers"]:
            parts[2] = legacy_ids.canonical(parts[2])
        try:
            if parts == ["api", "health"]:
                identity = getattr(self.server, "running_revision", {"revision": None, "revision_dirty": None})
                return {"ok": True, "app": "Lia Studio", "offline": True, **identity}, 200
            if parts == ["api", "headless", "status"] and method == "GET":
                if not _local_engine_access(self):
                    return {"error": "a descoberta exige o Studio local em loopback"}, 403
                mode = "coordinator" if getattr(self.server, "coordinator_only", False) else "owner"
                channel = getattr(self.server, "owner_channel", "unconfigured")
                return {"api": "lia-studio-headless", "version": 1, "store": storage_id(storage.projects_dir),
                        "mode": mode, "owner_channel": channel}, 200
            if parts == ["api", "headless", "stop"] and method == "POST":
                if not _local_engine_access(self) or not getattr(self.server, "coordinator_only", False):
                    return {"error": "somente o serviço do coordenador pode ser encerrado por esta rota"}, 403
                if body != {"confirm": True} or body["confirm"] is not True:
                    raise StorageError("confirme o encerramento do serviço headless")
                if getattr(self.server, "pending_validations", 0) or headless.has_jobs(storage):
                    raise headless.Blocked("jobs_active", "dependency", "há execuções em andamento",
                                           "aguarde o término ou cancele pelo histórico")
                self.server.coordinator_stopping = True
                return {"state": "stopping"}, 202
            if parts == ["api", "headless", "projects"] and method == "POST":
                if not _local_engine_access(self):
                    return {"error": "o vínculo local requer o Studio em loopback"}, 403
                linked = project_source.link(storage, body)
                return linked, 201 if linked["created"] else 200
            if parts == ["api", "headless", "development-policy"] and method == "POST":
                return headless.development_policy(storage, body, consent=_consent(self, body))
            if parts == ["api", "setup"] and method == "GET":
                return _setup(self), 200
            if parts == ["api", "setup", "accounts", "create"] and method == "POST":
                _require_window(self)
                if type(body) is not dict:
                    raise StorageError("informe o agente e o nome da conta")
                body = body.copy()
                consent = _consent(self, body, window_only=True)
                result = agent_accounts.create(storage, body, consent=consent, candidates=agent_runtime.discover_clis())
                return result, 201 if "id" in result else 200
            if parts == ["api", "setup", "accounts", "adopt"] and method == "POST":
                window = _require_window(self)
                if "consent_id" in body and not agent_accounts.valid_id(body["consent_id"]):
                    raise StorageError("identificador de confirmação inválido")
                consent_id = body.pop("consent_id", None)
                return agent_accounts.adopt(storage, body, agent_runtime.discover_clis(), window, consent_id)
            if parts == ["api", "consents"] and method == "POST":
                return _require_window(self).request(body), 200
            if len(parts) == 3 and parts[:2] == ["api", "consents"] and method == "GET":
                return _require_window(self).status(parts[2]), 200
            if parts == ["api", "supervision", "hygiene"] and method == "GET":
                if not _local_engine_access(self):
                    return {"error": "o relatório de higiene exige o Studio local em loopback"}, 403
                return hygiene_report.get_report(), 200
            if parts[:2] == ["api", "agent-accounts"]:
                if not _local_engine_access(self):
                    return {"error": "contas de agentes requerem o Studio local em loopback"}, 403
                if len(parts) == 2 and method == "GET":
                    return agent_accounts.list_accounts(storage, agent_runtime.discover_clis(),
                                                        include_execution=True), 200
                if len(parts) == 2 and method == "POST":
                    return {"error": "Abra Contas e agentes no Studio e confirme a criação no Windows."}, 403
                if parts[2:] == ["versions"] and method == "POST":
                    return agent_accounts.verify_versions(agent_runtime.discover_clis(), body), 200
                if len(parts) == 3 and method == "PUT":
                    return agent_accounts.update(storage, parts[2], body), 200
                if len(parts) == 4 and method == "POST":
                    return agent_accounts.operate(storage, parts[2], parts[3], body, agent_runtime.discover_clis()), 200
                raise StorageError("rota de contas de agentes desconhecida")
            if parts == ["api", "start-routes", "recommend"] and method == "POST":
                if set(body) != {"intent"}:
                    raise StorageError("descreva apenas a intenção; a sugestão não cria projeto")
                return start_routes.recommend(body["intent"]), 200
            if parts[:2] == ["api", "skills"] and not _local_engine_access(self):
                return {"error": "biblioteca de Skills disponível somente no Studio local"}, 403
            if parts == ["api", "skills"] and method == "GET":
                return {"skills": skills.list_skills(storage)}, 200
            if parts == ["api", "skills"] and method == "POST":
                if set(body) != {"content"}:
                    raise StorageError("envie somente o conteúdo da Skill")
                return skills.create_skill(storage, body["content"]), 201
            if len(parts) == 3 and parts[:2] == ["api", "skills"] and method == "GET":
                return skills.get_skill(parts[2], storage), 200
            if len(parts) == 3 and parts[:2] == ["api", "skills"] and method == "PUT":
                if set(body) != {"content", "revision"}:
                    raise StorageError("envie conteúdo e revisão da Skill")
                return skills.save_skill(storage, parts[2], body["content"], body["revision"]), 200
            if parts == ["api", "skill"]:
                return {
                    "skill_exists": templates_loader.skill_exists(),
                    "steps": templates_loader.bootstrap_steps(),
                    "templates": templates_loader.list_templates(),
                }, 200
            if parts == ["api", "animation"] and method == "GET":
                return animation_authoring.list_all(storage), 200
            if parts == ["api", "animation", "projects"] and method == "POST":
                if set(body) != {"clip"}:
                    raise StorageError("envie somente o rascunho da animação")
                return animation_authoring.create(storage, body["clip"]), 201
            if parts == ["api", "animation", "import"] and method == "POST":
                if set(body) != {"document"}:
                    raise StorageError("envie somente o backup interno")
                return animation_authoring.draft_import(storage, body["document"]), 201
            if len(parts) == 4 and parts[:3] == ["api", "animation", "projects"]:
                if method == "GET":
                    return animation_authoring.get(storage, parts[3]), 200
                if method == "PUT":
                    if set(body) != {"clip", "revision"}:
                        raise StorageError("envie animação e revisão atual")
                    return animation_authoring.update(storage, parts[3], body["clip"], body["revision"]), 200
            if len(parts) == 5 and parts[:3] == ["api", "animation", "projects"] and parts[4] == "export" and method == "GET":
                return animation_authoring.draft_export(storage, parts[3]), 200
            if len(parts) == 4 and parts[:3] == ["api", "animation", "library"] and method == "GET":
                return animation_authoring.library_get(storage, parts[3]), 200
            if parts == ["api", "animation", "library"] and method == "POST":
                if set(body) != {"clip", "kind"}:
                    raise StorageError("envie cópia da animação e tipo para biblioteca")
                return animation_authoring.library_add(storage, body["clip"], body["kind"]), 201
            if len(parts) == 5 and parts[:3] == ["api", "animation", "library"] and parts[4] == "approve" and method == "POST":
                if set(body) != {"note", "confirm"}:
                    raise StorageError("informe nota e confirmação da aprovação local")
                return animation_authoring.approve_local(storage, parts[3], body["note"], body["confirm"]), 200
            if parts == ["api", "storage", "health"] and method == "GET":
                local = _local_engine_access(self)
                evidence = []
                issues = storage.inspect_storage_issues(legacy_index_evidence=evidence if local else None)
                if not local:
                    for issue in issues:
                        issue.pop("revision", None)
                return {"issues": issues, "quarantine_count": sum(i.get("code") == "quarantine" for i in issues),
                        "legacy_index_evidence": evidence}, 200
            if parts == ["api", "storage", "accept-index"] and method == "POST":
                _require_local_owner(self)
                if set(body) != {"project_id", "revision", "confirm"}:
                    raise StorageError("informe somente projeto, revisão e confirmação")
                return storage.recover_index_state(body["project_id"], body["revision"], confirm=body["confirm"]), 200
            if parts == ["api", "storage", "recover"] and method == "POST":
                if body.get("name") == PREFERENCES_FILE and not _local_engine_access(self):
                    return {"error": "recupere as preferências no Studio local"}, 403
                pid = body.get("project_id")
                with storage.kernel.admit(pid, "recover") if isinstance(pid, str) else nullcontext():
                    return storage.recover_json(body.get("name"), pid, confirm=body.get("confirm")), 200
            if parts == ["api", "conversation", "projects"] and method == "POST":
                _require_window(self)
                return conversation_projects.project(storage, body), 200
            if parts == ["api", "projects"]:
                return api_projects(self, None, [], method, self._body, query)
            if parts == ["api", "engines", "unreal", "installs"] and method == "GET":
                if not _local_engine_access(self):
                    return {"error": "o inventário de engines requer Studio local em loopback"}, 403
                return {"installs": unreal_adapter.discover_installs()}, 200
            if len(parts) >= 3 and parts[0] == "api" and parts[1] == "projects":
                pid = parts[2]
                sub = parts[3:]
                with _project_admission(pid, sub, method) as reserved:
                    return api_projects(self, pid, sub, method, self._body, query, reserved=reserved)
            if parts == ["api", "apps", "discover"] and method == "POST":
                if not _local_engine_access(self):
                    return {"error": "busca de apps exige o Studio local em loopback"}, 403
                if set(body) != {"confirm", "roots"}:
                    raise StorageError("confirme a busca e informe as pastas extras")
                return app_discovery.discover(body["confirm"], body["roots"]), 200
            if parts == ["api", "engines", "godot", "candidates"] and method == "POST":
                if not _local_engine_access(self):
                    return {"error": "a integração Godot requer o Studio local"}, 403
                if set(body) != {"confirm"}:
                    raise StorageError("envie confirmação da consulta à PATH")
                return engine_probe.candidates(body["confirm"]), 200
            if parts == ["api", "engines", "godot", "version"] and method == "POST":
                if not _local_engine_access(self):
                    return {"error": "a integração Godot requer o Studio local"}, 403
                if set(body) != {"command", "path", "confirm"}:
                    raise StorageError("envie binário selecionado e confirmação")
                return engine_probe.version(body["command"], body["path"], body["confirm"]), 200
            if (parts[:2] == ["api", "gateway"] or
                (parts[:2] == ["api", "combos"] and parts[2:] in
                 (["declarations"], ["check"]))):
                if self.server.server_address[0] not in ("127.0.0.1", "::1", "localhost"):
                    # Prévia em rede nunca expõe configuração/segredo nem consulta remoto.
                    if parts == ["api", "gateway", "connection"] and method == "GET":
                        return {"address":"", "has_key":False,"vault_available":False,
                                "runtime_enabled":False}, 200
                    if parts == ["api", "combos", "declarations"] and method == "GET":
                        pass  # leitura de declarações não acessa o cofre/gateway
                    else:
                        raise StorageError("conexão de IA requer servidor em loopback")
            if parts == ["api", "gateway", "connection"] and method == "GET":
                return gateway_models.public_config(storage), 200
            if parts == ["api", "gateway", "connection"] and method == "PUT":
                if self.server.server_address[0] not in ("127.0.0.1", "::1", "localhost"):
                    raise StorageError("salvar segredo exige servidor em loopback")
                if set(body) != {"address", "key", "confirm"}:
                    raise StorageError("endereço, chave e confirmação obrigatórios")
                return gateway_models.configure(storage, body["address"], body["key"], body["confirm"]), 200
            if parts == ["api", "gateway", "connection"] and method == "DELETE":
                if set(body) != {"confirm"}:
                    raise StorageError("confirme a revogação")
                return gateway_models.revoke(storage, body["confirm"]), 200
            if parts == ["api", "gateway", "models"] and method == "POST":
                if set(body) != {"confirm"}:
                    raise StorageError("confirme a consulta")
                return gateway_models.list_models(storage, body["confirm"]), 200
            if parts == ["api", "combos", "declarations"] and method == "GET":
                return combo_canary.local_previews(storage, datetime.now(timezone.utc).isoformat()), 200
            if parts == ["api", "combos", "preview"] and method == "POST":
                if set(body) != {"declaration"}:
                    raise StorageError("envie somente a declaração do combo")
                return combo_policy.preview(body["declaration"]), 200
            if parts == ["api", "combos", "declarations"] and method == "POST":
                if set(body) != {"declaration", "expected_revision", "confirm", "allow_potential_cost"}:
                    raise StorageError("declaração, revisão e confirmações obrigatórias")
                declaration = body["declaration"]
                combo_policy.acknowledge(declaration, combo_policy.revision(declaration),
                                         body["confirm"], body["allow_potential_cost"])
                previous = combo_canary.load(storage)["records"].get(declaration["gateway_alias"])
                if (previous is None and body["expected_revision"] is not None) or (previous is not None and
                    body["expected_revision"] != previous["canary_revision"]):
                    raise StorageError("revisão anterior do combo incorreta; recarregue")
                observed = gateway_models.inspect(storage, declaration["gateway_alias"], confirmed=True)
                if observed is None:
                    raise StorageError("metadados do tier indisponíveis/incompatíveis; declaração não salva")
                combo_canary.save_declaration(storage, declaration, _tier_payload(observed),
                                              datetime.now(timezone.utc).isoformat(),
                                              body["expected_revision"], True)
                return combo_canary.local_previews(storage, datetime.now(timezone.utc).isoformat()), 201
            if parts == ["api", "combos", "check"] and method == "POST":
                if set(body) != {"tier_id", "confirm"} or body["confirm"] is not True:
                    raise StorageError("confirme a consulta do tier declarado")
                if (type(body["tier_id"]) is not str or
                    body["tier_id"] not in combo_canary.load(storage)["records"]):
                    raise StorageError("tier não declarado")
                observed = gateway_models.inspect(storage, body["tier_id"], confirmed=True)
                result = combo_canary.check_tier(storage, body["tier_id"],
                                                  _tier_payload(observed) if observed is not None else None,
                                                  datetime.now(timezone.utc).isoformat())
                return result, 200
            if parts == ["api", "providers"]:
                return {"catalog": providers.provider_catalog()}, 200
            if parts == ["api", "preferences"] and method == "GET":
                return preferences.read(storage), 200
            if parts == ["api", "preferences", "roles"] and method in ("GET", "PUT"):
                _require_local_owner(self)
                if method == "PUT" and type(body) is not dict:
                    raise StorageError("informe as preferências de papéis")
                update = body.copy() if method == "PUT" else None
                consent = _consent(self, update) if update is not None else None
                return coordination_profiles.preferences(
                    storage, update, consent=consent, confirming=bool(consent and "consent_id" in body),
                    probe_local=self.headers.get("X-Lia-Probe-Local") == "1"), 200
            if ((parts == ["api", "preferences"] and method == "PUT") or
                    (parts == ["api", "preferences", "recover"] and method == "POST")):
                if not _local_engine_access(self):
                    return {"error": "altere as preferências no Studio local"}, 403
                if method == "PUT":
                    return preferences.save(storage, body), 200
                return preferences.recover(storage, body), 200
            if parts == ["api", "providers", "settings"] and method == "GET":
                return providers.get_settings(storage), 200
            if parts == ["api", "providers", "settings"] and method == "PUT":
                return providers.set_settings(storage, self._body), 200
            if parts == ["api", "providers", "local-model", "probe"] and method == "POST":
                if set(body) != {"confirm"}:
                    raise StorageError("envie somente a confirmação do diagnóstico local")
                return local_model_discovery.probe_local_model(body["confirm"]), 200
            if parts == ["api", "providers", "local-model", "chat"] and method == "POST":
                if set(body) != {"prompt", "model", "confirm"}:
                    raise StorageError("envie somente mensagem, modelo e confirmação")
                return local_model_chat.chat(body["prompt"], body["model"], body["confirm"]), 200
            if parts == ["api", "example"] and method == "POST":
                return create_example_project(), 201
            return None
        except headless.Blocked as e:
            return e.payload(), 409
        except agent_budget.Blocked as e:
            return headless.Blocked(e.code, "dependency", str(e),
                                    "revise o histórico e o orçamento desta Task").payload(), 409
        except agent_runtime.ProjectBusy as e:
            return headless.Blocked("project_busy", "dependency", str(e),
                                    "aguarde a execução ativa ou revise a divisão dos arquivos e das Tasks").payload(), 409
        except resource_admission.Busy as e:
            payload = headless.Blocked("resource_pressure", "dependency", str(e),
                                       "aguarde os recursos e repita o mesmo pedido").payload()
            payload["resource_admission"] = e.pressure
            return payload, 409
        except KernelError as e:
            # O diagnóstico interno pode incluir o token do portão.
            message = {
                "project_archived": "reabra o projeto arquivado antes de alterá-lo",
                "transition_in_progress": "aguarde o fim da transição do projeto",
                "inflight": "aguarde o término das operações em andamento no projeto",
                "project_busy": "encerre a atividade do projeto antes de continuar",
                "restore_deferred": "a restauração do índice com registro de projetos está adiada",
            }.get(e.code, "não foi possível concluir a operação do projeto")
            return {"error": message, "code": e.code}, e.status
        except ProjectTransitionError as e:
            if e.code == "recovery_required":
                return {"error": RECOVERY_ACTION, "code": e.code}, e.status
            return {"error": str(e), "code": e.code}, e.status
        except FieldError as e:
            return e.payload, e.status
        except StorageError as e:
            return {"error": str(e)}, 400
        except (ValueError, KeyError):
            return {"error": "requisição inválida; confira os campos e tipos"}, 400
        except Exception:  # noqa: BLE001 — não devolver exceção com possível segredo
            return {"error": "falha interna; revise integridade e logs locais sem repetir a ação às cegas"}, 500

    def _route(self):
        admissions = getattr(self.server, "runtime_owner", _standalone)
        with admissions.request() as admitted:
            if not admitted:
                self.close_connection = True
                _send_json(self, {"error": "serviço em encerramento", "code": "shutting_down"}, 503)
                return
            self._route_admitted()

    def _route_admitted(self):
        # No modo local, recusar Host externo evita acesso por DNS rebinding.
        # HOST=0.0.0.0 é opt-in para preview/rede confiável.
        desktop = _desktop(self)
        address, port = self.server.server_address[:2]
        hosts = self.headers.get_all("Host", [])
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{port}"} if desktop else {f"localhost:{port}", f"127.0.0.1:{port}", "127.0.0.1", "localhost"}
        if (len(hosts) != 1 or (address == "127.0.0.1" and host not in allowed)
                or desktop and (not _local_engine_access(self) or not self.path.startswith("/"))):
            _drain_denied_body(self)
            _err(self, 403, "host não autorizado")
            return
        # Mutations must originate from this app. Plain CLI requests (no Origin)
        # remain supported; cross-site browser forms cannot modify local projects.
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        mutation = self.command != "GET"
        if (origins and origins != [f"http://{host}"]
                or sites and sites != ["same-origin"] and (mutation or sites != ["none"])
                or len(self.headers.get_all("Authorization", [])) > 1
                or desktop and ("Authorization" in self.headers and (origins or "Cookie" in self.headers)
                                or mutation and "Cookie" in self.headers and not origins)):
            _drain_denied_body(self)
            _err(self, 403, "origem não autorizada")
            return
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        coordinator_only = getattr(self.server, "coordinator_only", False)
        if (desktop and parts[:1] == ["api"] and not _window(self) and not _bearer(self)
                and (not headless.coordinator_route(self.command, parts) or origins or sites or "Cookie" in self.headers)):
            _drain_denied_body(self)
            _err(self, 403, "abra a janela do Lia Studio para esta operação")
            return
        if coordinator_only and not headless.coordinator_route(self.command, parts):
            _drain_denied_body(self)
            _send_json(self, {"error": "operação indisponível no serviço do coordenador",
                              "validation": {"field": "permissions", "reason": "rota administrativa",
                                             "expected": "uma operação autorizada ao coordenador",
                                             "action": headless.OWNER_ACTION["action"]},
                              "blocker": headless.OWNER_ACTION}, 403)
            return
        if parts == ["api", "animation", "forge-v1", "inspect"] and self.command == "POST":
            _inspect_forge_source(self)
            return
        try:
            self._body = _read_body(self)
        except StorageError as exc:
            _err(self, 400, str(exc))
            return
        if parts and parts[0] == "api":
            guard = _coordinator_mutation(self.server, parts) if coordinator_only and self.command in ("POST", "PUT") else nullcontext()
            # A exportação mantém o lease até a escrita da resposta ou desconexão.
            with guard, ExitStack() as self.response_stack:
                if (coordinator_only and getattr(self.server, "coordinator_stopping", False)
                        and parts != ["api", "headless", "status"]):
                    _err(self, 503, "serviço headless em encerramento")
                    return
                result = self._dispatch_api()
                if result is None:
                    _err(self, 404, "rota não encontrada")
                    return
                payload, status = result if isinstance(result, tuple) else (result, 200)
                stopping = parts == ["api", "headless", "stop"] and status == 202
                try:
                    _send_json(self, payload, status)
                finally:
                    if stopping:
                        owner = getattr(self.server, "runtime_owner", None)
                        if owner is None:
                            self.server.shutdown()
                        else:
                            owner.close_admissions()
            return

        # arquivos estáticos
        if desktop and desktop.bootstrapping:
            page = b"<!doctype html><title>Lia Studio</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if not parts or parts[0] in ("", "index.html"):
            _send_file(self, STATIC_DIR / "index.html", "text/html; charset=utf-8")
            return
        if parts[0] == "static":
            rel = "/".join(parts[1:])
            candidate = (STATIC_DIR / rel).resolve()
            if candidate.is_file() and STATIC_DIR in candidate.parents:
                ctype = "text/css; charset=utf-8" if candidate.suffix == ".css" else "application/javascript; charset=utf-8"
                if candidate.suffix == ".html":
                    ctype = "text/html; charset=utf-8"
                _send_file(self, candidate, ctype)
                return
        # SPA fallback
        _send_file(self, STATIC_DIR / "index.html", "text/html; charset=utf-8")

    def do_GET(self):
        self._route()

    def do_POST(self):
        self._route()

    def do_PUT(self):
        self._route()

    def do_DELETE(self):
        self._route()


def configure_local_runtime(httpd, host):
    resource_admission.configure(storage)
    if httpd is None:
        return
    try:
        verifier = local_server.owner_verifier(storage.projects_dir, terminal=True)
    except (OSError, StorageError):
        verifier = None
        httpd.owner_channel = "invalid" if host == "127.0.0.1" else "unconfigured"
    else:
        httpd.owner_channel = "available" if verifier and host == "127.0.0.1" else "unconfigured"
    httpd.owner_verifier = verifier if host == "127.0.0.1" else None
    session = getattr(httpd, "desktop_session", None)
    if isinstance(session, DesktopSession):
        session.credential = local_server.ensure_desktop_owner(storage.projects_dir)


def run(host: str = "127.0.0.1", port: int = 8080, *, coordinator_only: bool = False,
        projects_dir: Path | None = None) -> None:
    root = resolve_root(projects_dir)
    owner_guard.reject((host, port))
    if coordinator_only and host != "127.0.0.1":
        raise ValueError("o serviço do coordenador aceita apenas loopback")
    with ThreadingHTTPServer((host, port), Handler, bind_and_activate=False) as server:
        server.coordinator_only = coordinator_only
        server.coordinator_mutation = Lock()
        server.coordinator_stopping = False
        if os.name == "nt":
            server.allow_reuse_address = False
            server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        server.server_bind()
        with runtime_owner.owned_runtime(root, server, "server", host=host) as owner:
            server.running_revision = local_server.source_revision(ROOT_DIR)
            server.server_activate()
            owner.start_http()
            print(redact(f"Lia Studio em http://{host}:{server.server_port}  (Ctrl+C para parar)"))
            print(redact(f"Projetos locais em: {storage.projects_dir}"))
            try:
                owner.wait()
            except KeyboardInterrupt:
                pass
