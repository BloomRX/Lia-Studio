"""Compose existing operational services for a trusted local coordinator."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import agent_accounts, agent_brief, agent_budget, agent_runtime as runtime, codex_transport, editor_runs, godot_runs, hub_skills, planning, project_source, skills, unreal_adapter, unreal_plugins, validation_sessions
from .storage import FieldError, StorageError

_LOCK = threading.Lock()
_PENDING = set()
APPROVALS = "coordinator_requests.json"
APPROVAL_STATES = {(): "pending", ("approve",): "approved", ("deny",): "denied", ("approve", "revoke"): "revoked"}


class Blocked(StorageError):
    def __init__(self, code, category, message, action):
        super().__init__(message)
        self.code, self.category, self.action = code, category, action

    def payload(self):
        payload = {"error": str(self), "blocker": {
            "code": self.code, "category": self.category, "action": self.action}}
        if self.category == "authorization":
            payload["validation"] = {"field": "permissions", "reason": str(self),
                                     "expected": "autorização vigente para o escopo da operação", "action": self.action}
        return payload


OWNER_ACTION = {
    "code": "owner_action_required",
    "category": "authorization",
    "action": "solicite uma autorização de revisão técnica ou encaminhe a operação administrativa ao proprietário",
}


def coordinator_route(method, parts):
    """A closed set of operations exposed by the coordinator listener."""
    if method == "GET" and parts in (["api", "health"], ["api", "headless", "status"]):
        return True
    if method == "POST" and parts in (["api", "headless", "projects"], ["api", "headless", "stop"]):
        return True
    if len(parts) < 4 or parts[:2] != ["api", "projects"] or not validation_sessions.ID.fullmatch(parts[2]):
        return False
    sub = parts[3:]
    if sub == ["approvals"]:
        return method in ("GET", "POST")
    if len(sub) == 2 and sub[0] == "approvals" and validation_sessions.ID.fullmatch(sub[1]):
        return method in ("GET", "PUT")  # PUT also requires a separate owner credential.
    if sub == ["agent-runtime", "parallel-edits"]:
        return method == "PUT"  # owner credential required.
    if len(sub) == 3 and sub[0] == "agent-runs" and sub[2] == "owner-review":
        return method == "PUT" and bool(validation_sessions.ID.fullmatch(sub[1]))
    if method == "GET":
        if sub in (["context"], ["capabilities"], ["agent-runs"], ["runs"], ["unreal", "runs"], ["unreal", "plugins"]):
            return True
        if len(sub) == 2 and sub[0] in ("runs", "agent-runs"):
            return bool(validation_sessions.ID.fullmatch(sub[1]))
        if len(sub) == 3 and sub[0] == "agent-runs" and sub[2] in ("diff", "reply"):
            return bool(validation_sessions.ID.fullmatch(sub[1]))
        return (len(sub) == 3 and sub[:2] == ["unreal", "runs"]
                and bool(validation_sessions.ID.fullmatch(sub[2])))
    if method == "POST":
        if sub == ["delegate"]:
            return True
        if len(sub) == 3 and sub[0] == "agent-runs" and sub[2] in ("continue", "cancel", "unreal", "review"):
            return bool(validation_sessions.ID.fullmatch(sub[1]))
        return (len(sub) == 3 and sub[:2] == ["unreal", "cancel"]
                and bool(validation_sessions.ID.fullmatch(sub[2])))
    return False


def has_jobs(storage):
    return any(runtime.has_active(storage, row["id"]) or unreal_adapter.has_active(storage, row["id"])
               for row in storage.list_projects())


@contextmanager
def _submission(key):
    with _LOCK:
        if key in _PENDING:
            raise Blocked("submission_in_progress", "dependency", "a solicitação já está em processamento",
                          "consulte novamente com o mesmo request_id")
        _PENDING.add(key)
    try:
        yield
    finally:
        with _LOCK:
            _PENDING.discard(key)


def capabilities(storage, pid):
    context = project_source.context(storage, pid)
    config = runtime.get_config(storage, pid)
    agent_info = agent_accounts.list_accounts(storage, config["candidates"])
    available = []
    repo = (context["git"] or {}).get("root")
    modes = []
    if repo and config["enabled"] and not (storage.get_entry(pid) or {}).get("archived"):
        if Path(repo) in map(Path, config["read_roots"] + config["edit_roots"]):
            modes.append("read_only")
        if Path(repo) in map(Path, config["edit_roots"]):
            modes.append("edit")
    for row in agent_info["agents"]:
        allowed = config["agents"].get(row["id"])
        available.append({"id": row["id"], "cli_detected": row["available"],
                          "transport": "interactive" if row["native"] else "supervised",
                          "token_observation": "official_client" if row["native"] else "cli_stream",
                          "billing": allowed["billing"] if allowed else None,
                          "authorized_modes": modes if allowed else [],
                          "contract_enabled": config["enabled"] and allowed is not None})
    accounts = [{key: row[key] for key in ("id", "agent", "name", "default", "enabled", "state", "subscription_only", "limits")}
                for row in agent_info["accounts"]]
    verified = [item["id"] for item in skills.list_skills(storage) if item.get("origin") == "hub"
                and hub_skills.verified_paths(item["id"])]
    engine = context["engine"]
    engine_ops, engine_tools = [], []
    if engine["id"] == "unreal":
        install = engine["installation"] or {}
        for operation, tool in (("build", "ubt"), ("test", "editor_cmd"), ("package", "uat")):
            tool_found = install.get("tools", {}).get(tool, False) if tool != "uat" else install.get("package_available", False)
            engine_ops.append({"action": operation, "tool": tool, "available": tool_found,
                               "access": "owner" if operation == "package" else "coordinator_worktree",
                               "fixture_required": True,
                               "fixture": engine["disposable"], "confirmation_required": True})
        binding = editor_runs.get_config(storage, pid).get("unreal")
        bound = bool(binding and Path(binding["project_path"]) == Path(engine["descriptor"]))
        engine_tools = [
            {"tool": "plugin_inventory", "access": "coordinator_read", "binding_matches": bound,
             "route": "unreal/plugins", "verification": "descriptor_inventory"},
            {"tool": "unreal_mcp", "access": "owner", "binding_matches": bound,
             "route": "unreal/mcp/discover", "verification": "requires_live_editor_query"},
            {"tool": "unreal_python", "access": "official_editor", "binding_matches": bound,
             "plugin": "PythonScriptPlugin", "verification": "requires_editor_plugin"},
        ]
    return {"agents": available, "accounts": accounts, "verified_skills": verified,
            "engine": engine["id"], "engine_operations": engine_ops, "engine_tools": engine_tools,
            "runtime_revision": config["revision"], "parallel_edits": config.get("parallel_edits", False),
            "additional_budget_usd": 0,
            "parallelism_per_project": runtime.MAX_PARALLEL_EDITS if config.get("parallel_edits") else 1}


def unreal_plugin_status(storage, pid, query):
    wanted = query.get("plugin", [])
    if (query.keys() != {"plugin"} or not 1 <= len(wanted) <= 12
            or any(not unreal_plugins.ID.fullmatch(value) for value in wanted)):
        raise StorageError("selecione até 12 plugins com parâmetros plugin")
    _, descriptor, kind, _ = project_source.source_of(storage, pid)
    binding = editor_runs.get_config(storage, pid).get("unreal")
    if kind != "unreal" or not binding or Path(binding["project_path"]) != descriptor:
        raise Blocked("unreal_editor_binding_required", "dependency", "o editor Unreal não está vinculado a este descritor",
                      "confirme o executável e o descritor nas configurações do projeto")
    observed = unreal_plugins.inventory(storage, pid)
    if observed.get("binding_revision") != binding["revision"]:
        raise Blocked("unreal_editor_binding_changed", "dependency", "o vínculo Unreal mudou durante a leitura",
                      "consulte as capacidades e repita a consulta para o projeto vinculado")
    asked = {value.casefold(): value for value in wanted}
    plugins = [item for item in observed["plugins"] if item["id"].casefold() in asked]
    listed = {item["id"].casefold() for item in plugins}
    return {"status": observed["status"], "inventory_revision": observed["inventory_revision"],
            "plugins": plugins, "not_listed": [name for key, name in asked.items() if key not in listed],
            "issue_count": len(observed["issues"]), "verification": "descriptor_inventory"}


def _fields(body):
    required = {"request_id", "title", "instruction", "agent", "mode"}
    optional = {"verify", "account_id", "model", "effort", "skills", "tier", "tier_reason", "budget", "transport", "write_paths"}
    if type(body) is not dict or not required <= body.keys() or body.keys() - (required | optional):
        raise StorageError("informe request_id, title, instruction, agent e mode da delegação")
    for key, limit in (("title", 120), ("instruction", 600), ("verify", 500)):
        value = body.get(key, "")
        if type(value) is not str or len(value) > limit or (key in required and not value.strip()) or "\x00" in value:
            raise StorageError(f"campo inválido na delegação: {key}")
    if (type(body["request_id"]) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", body["request_id"])
            or body["agent"] not in tuple(runtime.AGENTS) or body["mode"] not in runtime.MODES):
        raise StorageError("identificador, agente ou modo inválido")
    if "account_id" in body and not agent_accounts.valid_id(body["account_id"]):
        raise agent_accounts.account_error("identificador inválido")
    if ("model" in body and (type(body["model"]) is not str or not runtime.MODEL.fullmatch(body["model"]))
            or not agent_accounts.valid_effort(body["agent"], body.get("effort", ""))):
        raise StorageError("modelo ou esforço inválido")
    reason = body.get("tier_reason", "")
    if type(reason) is not str or len(reason) > 500:
        raise StorageError("informe um motivo curto para a faixa de capacidade")
    agent_brief.validate_tier(body.get("tier", "T1"), reason)
    agent_budget.validate(body.get("budget", {}))
    if "transport" in body and (body["agent"] != "codex" or body["transport"] != "app_server"):
        raise StorageError("o transporte App Server está disponível somente para Codex")
    if "write_paths" in body:
        if body["mode"] != "edit":
            raise StorageError("escopo de edição exige modo edit")
        runtime.write_paths(body["write_paths"])
    runtime.skill_context(body.get("skills", []))


def _task(storage, pid, body, digest):
    with storage.stage_lock:
        modules = planning.get_modules(storage, pid)
        module = next((item for item in modules
                       if item.get("purpose") == "headless" and item["status"] != "concluído"), None)
        for item in modules:
            for task in item["tasks"]:
                request = task.get("operational_request")
                if request and request["id"] == body["request_id"]:
                    if request["sha256"] != digest:
                        raise StorageError("request_id já usado com parâmetros diferentes")
                    return item["id"], task["id"]
        if module is None:
            module = planning.create_module(storage, pid, {"name": "Solicitações operacionais"}, purpose="headless")
        task = planning.create_task(storage, pid, module["id"],
                                    {"name": body["title"], "verify": body.get("verify", "")},
                                    request={"id": body["request_id"], "sha256": digest, "budget": body.get("budget", {})})
        return module["id"], task["id"]


def delegate(storage, pid, body):
    _fields(body)
    entry, _, _, root = project_source.source_of(storage, pid)
    request_id = body["request_id"]
    with _submission((storage.projects_dir, pid, request_id)):
        return _delegate(storage, pid, entry, root, body)


def _delegate(storage, pid, entry, root, body):
    if entry.get("archived"):
        raise Blocked("project_archived", "dependency", "o projeto está arquivado", "reabra o projeto no Studio")
    agent = body["agent"]
    config, approved, workspace = _approved_workspace(storage, pid, root, agent, body["mode"])
    selection = {k: body[k] for k in ("account_id", "model", "effort", "skills", "tier", "tier_reason", "transport", "write_paths")
                 if k in body}
    if config.get("parallel_edits") and "write_paths" in selection and "account_id" not in selection:
        raise StorageError("informe a conta explicitamente para reservar um escopo de edição paralela")
    if approved["billing"] == "subscription" and "account_id" not in selection:
        chosen = agent_accounts.default_account(storage, agent)
        if chosen is None:
            raise Blocked("account_required", "dependency", "indique uma conta para a assinatura aprovada",
                          "consulte capabilities e selecione a conta autorizada")
        selection["account_id"] = chosen
    if "transport" in selection and approved["billing"] != "subscription":
        raise StorageError("o App Server exige perfil Codex de assinatura aprovado no contrato")
    if "account_id" not in selection and ({"model", "effort", "transport"} & selection.keys()):
        raise StorageError("modelo e esforço exigem uma conta gerenciada")
    if agent == "claude" and approved["billing"] == "subscription" and "maxReportedTokens" in body.get("budget", {}):
        raise Blocked("agent_budget_unavailable", "dependency", "o console Claude não informa tokens ao Studio",
                      "consulte /usage no cliente oficial ou use um orçamento de chamadas para esta Task")
    digest = hashlib.sha256(json.dumps({**body, **selection}, sort_keys=True).encode()).hexdigest()
    mid, tid = _task(storage, pid, body, digest)
    previous = runtime.initial_task_run(storage, pid, mid, tid)
    if previous:
        return {"module_id": mid, "task_id": tid, "run_id": previous, "reused": True}
    execution = _start(storage, pid, config, workspace, agent, body["mode"], mid, tid, body["instruction"], selection)
    return {"module_id": mid, "task_id": tid, "run_id": execution["id"], "reused": False,
            **({"handoff": execution["handoff"]} if "handoff" in execution else {})}


def _approved_workspace(storage, pid, root, agent, mode):
    config = runtime.get_config(storage, pid)
    approved = config["agents"].get(agent)
    if not config["enabled"] or not approved:
        raise Blocked("contract_required", "authorization", "o agente escolhido exige contrato aprovado",
                      "o proprietário pode aprovar o contrato existente em Conversas e agentes")
    repo = project_source.repository(root)
    if not repo:
        raise Blocked("git_required", "dependency", "o Agent Runtime exige um repositório Git",
                      "use um vínculo dentro de um repositório Git autorizado")
    roots = config["edit_roots"] if mode == "edit" else config["read_roots"] + config["edit_roots"]
    workspace = Path(repo)
    if workspace not in [Path(item) for item in roots]:
        raise Blocked("workspace_not_approved", "authorization", "a raiz Git não consta no contrato para este modo",
                      "peça ao proprietário para aprovar a raiz e o modo no contrato existente")
    return config, approved, workspace


def _start(storage, pid, config, workspace, agent, mode, mid, tid, instruction, options):
    prompt = runtime.compose_brief(storage, pid, mid, tid, instruction, mode=mode, tier=options.get("tier", "T1"))
    try:
        return runtime.run(storage, pid, {**options, "agent": agent, "mode": mode,
            "revision": config["revision"], "workspace": str(workspace), "module_id": mid, "task_id": tid,
            "prompt": prompt, "confirm": True})
    except codex_transport.LocalConfigBlocked as exc:
        raise Blocked("app_server_local_config", "authorization", str(exc),
                      "preserve a configuração local e solicite uma execução CLI com outro request_id") from exc
    except agent_budget.Blocked as exc:
        raise Blocked(exc.code, "dependency", str(exc),
                      "revise o histórico desta Task e o orçamento antes de solicitar outra chamada") from exc
    except agent_accounts.ExecutionBlocked as exc:
        owner_approval = exc.code in {"subscription_confirmation_required", "included_quota_unconfirmed"}
        raise Blocked(exc.code, "authorization" if owner_approval else "dependency", str(exc),
                      "verifique a conta no cliente oficial e use o mesmo request_id após resolver") from exc


def validate_approvals(records):
    if type(records) is not dict:
        raise StorageError("histórico de autorizações inválido")
    keys = {"id", "action", "run_id", "diff_sha256", "write_paths", "state", "requested_at", "decisions"}
    for approval_id, record in records.items():
        if (not validation_sessions.ID.fullmatch(approval_id) or type(record) is not dict or record.keys() != keys
                or record["id"] != approval_id or record["action"] != "technical_review"
                or type(record["run_id"]) is not str or not validation_sessions.ID.fullmatch(record["run_id"])
                or type(record["diff_sha256"]) is not str or not re.fullmatch(r"[a-f0-9]{64}", record["diff_sha256"])
                or type(record["requested_at"]) is not str or type(record["decisions"]) is not list):
            raise StorageError("registro de autorização inválido")
        runtime.write_paths(record["write_paths"])
        states = []
        for event in record["decisions"]:
            if (type(event) is not dict or event.keys() != {"decision", "actor", "recorded_at"}
                    or event["actor"] != "owner" or type(event["recorded_at"]) is not str
                    or event["decision"] not in ("approve", "deny", "revoke")):
                raise StorageError("decisão de autorização inválida")
            states.append(event["decision"])
        state = APPROVAL_STATES.get(tuple(states))
        if state is None or record["state"] != state:
            raise StorageError("estado de autorização inválido")


def _approvals(storage, pid):
    records = storage.read_structured(pid, APPROVALS)
    validate_approvals(records)
    return records


def approval_status(storage, pid, approval_id=None):
    with storage.stage_lock:
        records = _approvals(storage, pid)
        if approval_id is None:
            return {"requests": list(reversed(list(records.values())))}
        if approval_id not in records:
            raise FieldError("approval_id", "solicitação não encontrada", "ID de autorização deste projeto",
                             "consulte GET /api/projects/<id>/approvals", status=404)
        return records[approval_id]


def _technical_scope(storage, pid, rid):
    entry, _, _, root = project_source.source_of(storage, pid)
    if entry.get("archived"):
        raise Blocked("project_archived", "dependency", "o projeto está arquivado", "reabra o projeto")
    run, cwd, digest = runtime.technical_candidate(storage, pid, rid)
    _, _, workspace = _approved_workspace(storage, pid, root, run["agent"], "edit")
    if Path(run["workspace"]) != workspace:
        raise Blocked("workspace_not_approved", "authorization", "a edição não pertence à raiz Git autorizada",
                      "selecione uma entrega do mesmo projeto")
    runtime._check_technical_checkout(run, cwd, digest)
    return run, digest


def request_approval(storage, pid, body):
    rid = body.get("run_id")
    if body.keys() != {"action", "run_id"} or body.get("action") != "technical_review":
        raise FieldError("action", "tipo de autorização inválido", "technical_review e run_id",
                         "solicite revisão de uma execução de edição deste projeto")
    if type(rid) is not str or not validation_sessions.ID.fullmatch(rid):
        raise FieldError("run_id", "identificador inválido", "ID de execução do Agent Runtime",
                         "consulte GET /api/projects/<id>/agent-runs")
    with storage.stage_lock:
        run, digest = _technical_scope(storage, pid, rid)
        records = _approvals(storage, pid)
        existing = next((item for item in records.values() if item["run_id"] == rid and item["diff_sha256"] == digest), None)
        if existing:
            return existing, 200
        rid_approval = uuid.uuid4().hex[:12]
        request = {"id": rid_approval, "action": "technical_review", "run_id": rid, "diff_sha256": digest,
                   "write_paths": run["execution_policy"]["write_paths"], "state": "pending",
                   "requested_at": godot_runs._now(), "decisions": []}
        records[rid_approval] = request
        storage.write_history(pid, APPROVALS, records)
        return request, 201


def decide_approval(storage, pid, approval_id, body):
    decision = body.get("decision")
    target = {"approve": "approved", "deny": "denied", "revoke": "revoked"}
    if body.keys() != {"decision"} or type(decision) is not str or decision not in target:
        raise FieldError("decision", "decisão inválida", "approve, deny ou revoke",
                         "consulte a solicitação e envie uma das decisões")
    with storage.stage_lock:
        request = approval_status(storage, pid, approval_id)
        if request["state"] == target[decision]:
            return request
        if request["state"] != ("approved" if decision == "revoke" else "pending"):
            raise FieldError("decision", "transição incompatível com o estado atual", "approve/deny pendente ou revoke aprovada",
                             "consulte o estado atual da solicitação", status=409)
        if decision == "approve":
            run, digest = _technical_scope(storage, pid, request["run_id"])
            if digest != request["diff_sha256"] or run["execution_policy"]["write_paths"] != request["write_paths"]:
                raise StorageError("o diff ou o escopo desta solicitação mudou")
        record = {**request, "state": target[decision], "decisions": [*request["decisions"],
                  {"decision": decision, "actor": "owner", "recorded_at": godot_runs._now()}]}
        records = _approvals(storage, pid)
        records[approval_id] = record
        storage.write_history(pid, APPROVALS, records)
        return record


def _grant(storage, pid, rid, approval_id):
    if type(approval_id) is not str or not validation_sessions.ID.fullmatch(approval_id):
        raise Blocked("technical_approval_required", "authorization", "a revisão técnica exige uma autorização do proprietário",
                      "solicite technical_review em POST /api/projects/<id>/approvals e use o ID aprovado")
    approval = approval_status(storage, pid, approval_id)
    if approval["state"] != "approved" or approval["run_id"] != rid or approval["action"] != "technical_review":
        raise Blocked("technical_approval_required", "authorization", "a autorização não está aprovada para esta execução",
                      "consulte a solicitação desta entrega e aguarde a aprovação")
    run, digest = _technical_scope(storage, pid, rid)
    if digest != approval["diff_sha256"] or run["execution_policy"]["write_paths"] != approval["write_paths"]:
        raise StorageError("o diff ou o escopo desta solicitação mudou")
    return approval


def review_edit(storage, pid, rid, body):
    if "approval_id" not in body:
        error = FieldError("approval_id", "o aceite técnico exige autorização do proprietário",
                           "ID de uma autorização aprovada para este run",
                           "solicite technical_review em POST /api/projects/<id>/approvals", status=403)
        error.payload["blocker"] = OWNER_ACTION
        raise error
    if body.get("decision") != "accept" or body.get("confirm") is not True or body.keys() - {"decision", "confirm", "approval_id"}:
        raise FieldError("decision", "o coordenador registra somente aceite técnico com aprovação delimitada",
                         "decision=accept, confirm=true e approval_id", "consulte a autorização desta execução")
    with storage.stage_lock:
        return runtime.accept_technically(storage, pid, rid, _grant(storage, pid, rid, body.get("approval_id")))


def accept_as_owner(storage, pid, rid, body):
    if body.get("decision") != "accept" or body.get("confirm") is not True or body.keys() != {"decision", "confirm"}:
        raise FieldError("decision", "esta rota conclui o aceite administrativo de uma entrega revisada tecnicamente",
                         "decision=accept, confirm=true", "confira a entrega antes de registrar o aceite")
    with storage.stage_lock:
        run = runtime.get_run(storage, pid, rid)
        if (run.get("technical_review") or {}).get("state") != "accepted":
            raise FieldError("technical_review", "a edição ainda não tem aceite técnico confirmado", "estado accepted",
                             "conclua a revisão técnica do worktree antes de registrar o aceite", status=409)
        return runtime.review(storage, pid, rid, body)


def validate_edit(storage, pid, rid, body):
    entry, _, kind, root = project_source.source_of(storage, pid)
    if entry.get("archived") or kind != "unreal":
        raise Blocked("unreal_workspace_required", "dependency", "o projeto ativo precisa estar vinculado à Unreal",
                      "reabra ou vincule o projeto Unreal antes de validar")
    previous = runtime.get_run(storage, pid, rid)
    if previous["mode"] != "edit":
        raise StorageError("a validação do worktree exige uma edição registrada")
    _, _, workspace = _approved_workspace(storage, pid, root, previous["agent"], "edit")
    if Path(previous["workspace"]) != workspace:
        raise StorageError("a edição não pertence à raiz Git vinculada")
    if "approval_id" in body:
        body = dict(body)
        with storage.stage_lock:
            approval = _grant(storage, pid, rid, body.pop("approval_id"))
            return runtime.verify_with_unreal(storage, pid, rid, body, technical_approval=approval["id"])
    return runtime.verify_with_unreal(storage, pid, rid, body)


def resume(storage, pid, rid, body):
    if (type(body) is not dict or body.keys() != {"instruction"} or type(body["instruction"]) is not str
            or not 1 <= len(body["instruction"].strip()) <= 600 or "\x00" in body["instruction"]):
        raise StorageError("informe uma instrução curta para retomar a sessão")
    entry, _, _, root = project_source.source_of(storage, pid)
    if entry.get("archived"):
        raise Blocked("project_archived", "dependency", "o projeto está arquivado", "reabra o projeto no Studio")
    previous = runtime.get_run(storage, pid, rid)
    agent, mode = previous["agent"], previous["mode"]
    config, _, workspace = _approved_workspace(storage, pid, root, agent, mode)
    if Path(previous["workspace"]) != workspace:
        raise StorageError("a sessão não pertence à raiz Git vinculada")
    if not previous["finished_at"] or not (previous.get("result") or {}).get("session_id"):
        raise Blocked("session_unavailable", "dependency", "a execução não tem sessão retomável",
                      "aguarde a execução ou inicie uma nova solicitação")
    tier = previous.get("execution_policy", {}).get("tier", "T1")
    options = {"resume_of": rid, "tier": tier,
               "tier_reason": "Retomar sessão na faixa de capacidade já registrada."}
    if previous.get("account"):
        options["account_id"] = previous["account"]["id"]
    execution = _start(storage, pid, config, workspace, agent, mode, previous["module_id"], previous["task_id"],
                       body["instruction"], options)
    return {"run_id": execution["id"], "task_id": previous["task_id"],
            **({"handoff": execution["handoff"]} if "handoff" in execution else {})}
