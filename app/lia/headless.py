"""Compose existing operational services for a trusted local coordinator."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from contextlib import contextmanager, ExitStack
from pathlib import Path
from time import monotonic

from . import agent_accounts, agent_brief, agent_budget, agent_runtime as runtime, codex_transport, editor_runs, godot_runs, hub_skills, local_server, planning, project_source, skills, unreal_adapter, unreal_plugins, validation_sessions
from . import consent_text, unreal_development_resources
from .storage import FieldError, StorageError

_LOCK = threading.Lock()
_PENDING = set()
APPROVALS = "coordinator_requests.json"
APPROVAL_STATES = {(): "pending", ("approve",): "approved", ("deny",): "denied", ("approve", "revoke"): "revoked"}
DEVELOPMENT = "development_scope"
RECONCILE_DELIVERY = "reconcile_delivery"
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,80}\Z")
_NO_OWNER = object()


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
    if parts == ["api", "preferences", "roles"]:
        return method in ("GET", "PUT")  # Exige também a autorização do proprietário.
    if method == "GET" and parts in (["api", "health"], ["api", "headless", "status"]):
        return True
    if method == "POST" and parts in (["api", "headless", "projects"], ["api", "headless", "stop"]):
        return True
    if method == "POST" and parts == ["api", "headless", "development-policy"]:
        return True  # owner credential required.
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
    if sub[:2] == ["assets", "resource-catalog"]:
        return ((method == "GET" and len(sub) == 2)
                or (method == "POST" and sub[2:] in (["search"], ["links"]))
                or (method == "POST" and len(sub) == 5 and sub[2] == "links" and sub[4] == "materialize"
                    and bool(validation_sessions.ID.fullmatch(sub[3]))))
    if method == "GET":
        if sub in (["context"], ["capabilities"], ["engine-readiness"], ["knowledge"], ["agent-runs"], ["runs"],
                   ["development-resources"], ["unreal", "runs"], ["unreal", "plugins"], ["unreal", "development-resources"]):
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
        if len(sub) == 3 and sub[0] == "agent-runs" and sub[2] in ("continue", "cancel", "unreal", "editor", "review", "reconcile"):
            return bool(validation_sessions.ID.fullmatch(sub[1]))
        return (len(sub) == 3 and sub[:2] == ["unreal", "cancel"]
                and bool(validation_sessions.ID.fullmatch(sub[2])))
    return False


def has_jobs(storage):
    with storage.stage_lock:
        return any(runtime.has_queued(storage, row["id"]) or any(
            supervisor.has_active(storage, row["id"]) for supervisor in (runtime, unreal_adapter, godot_runs, editor_runs))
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
    from . import resource_admission
    context = project_source.context(storage, pid)
    config = runtime.get_contract(storage, pid)
    agent_info = agent_accounts.list_accounts(storage, runtime.discover_clis(), inspect_cli_versions=False)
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
            {"tool": "development_resources", "access": "coordinator_read", "binding_matches": bound,
             "route": "unreal/development-resources", "verification": "local_installation_inventory"},
            {"tool": "unreal_mcp", "access": "development_scope", "binding_matches": bound,
             "route": "agent-runs/<id>/editor", "preflight": "engine-readiness", "verification": "supervised_editor_per_operation"},
            {"tool": "unreal_python", "access": "official_editor", "binding_matches": bound,
             "plugin": "PythonScriptPlugin", "verification": "requires_editor_plugin"},
        ]
    return {"agents": available, "accounts": accounts, "verified_skills": verified,
            "engine": engine["id"], "engine_operations": engine_ops, "engine_tools": engine_tools,
            "runtime_revision": config["revision"], "parallel_edits": config.get("parallel_edits", True),
            "additional_budget_usd": 0,
            "parallelism_per_project": None if config.get("parallel_edits", True) else 1,
            "resource_admission": resource_admission.status()}


def _read_bound_unreal(storage, pid, read_inventory):
    _, descriptor, kind, _ = project_source.source_of(storage, pid)
    binding = editor_runs.get_config(storage, pid).get("unreal")
    if kind != "unreal" or not binding or Path(binding["project_path"]) != descriptor:
        raise Blocked("unreal_editor_binding_required", "dependency", "o editor Unreal não está vinculado a este descritor",
                      "confirme o executável e o descritor nas configurações do projeto")
    observed = read_inventory(storage, pid)
    current = editor_runs.get_config(storage, pid).get("unreal") or {}
    if observed.get("binding_revision") != binding["revision"] or current.get("revision") != binding["revision"]:
        raise Blocked("unreal_editor_binding_changed", "dependency", "o vínculo Unreal mudou durante a leitura",
                      "consulte as capacidades e repita a consulta para o projeto vinculado")
    return observed


def unreal_resource_inventory(storage, pid):
    return _read_bound_unreal(storage, pid, unreal_development_resources.inventory)


def unreal_plugin_status(storage, pid, query):
    wanted = query.get("plugin", [])
    if (query.keys() != {"plugin"} or not 1 <= len(wanted) <= 12
            or any(not unreal_plugins.ID.fullmatch(value) for value in wanted)):
        raise StorageError("selecione até 12 plugins com parâmetros plugin")
    observed = _read_bound_unreal(storage, pid, unreal_plugins.inventory)
    asked = {value.casefold(): value for value in wanted}
    plugins = [item for item in observed["plugins"] if item["id"].casefold() in asked]
    listed = {item["id"].casefold() for item in plugins}
    return {"status": observed["status"], "inventory_revision": observed["inventory_revision"],
            "plugins": plugins, "not_listed": [name for key, name in asked.items() if key not in listed],
            "issue_count": len(observed["issues"]), "verification": "descriptor_inventory"}


def _fields(body):
    required = {"request_id", "title", "agent", "mode"}
    optional = {"verify", "account_id", "model", "effort", "skills", "tier", "tier_reason", "budget", "transport",
                "write_paths", "authority_id", "instruction", "specs", "unattended", "queue_if_busy"}
    if type(body) is not dict or not required <= body.keys() or body.keys() - (required | optional):
        raise StorageError("informe request_id, title, agent, mode e instrução ou especificação")
    for key, limit in (("title", 120), ("instruction", 600), ("verify", 500)):
        value = body.get(key, "")
        if type(value) is not str or len(value) > limit or (key in required and not value.strip()) or "\x00" in value:
            raise StorageError(f"campo inválido na delegação: {key}")
    if (type(body["request_id"]) is not str or not REQUEST_ID.fullmatch(body["request_id"])
            or body["agent"] not in tuple(runtime.AGENTS) or body["mode"] not in runtime.MODES):
        raise StorageError("identificador, agente ou modo inválido")
    if "account_id" in body and not agent_accounts.valid_id(body["account_id"]):
        raise agent_accounts.account_error("identificador inválido")
    if type(body.get("unattended", False)) is not bool:
        raise StorageError("unattended exige true ou false")
    if type(body.get("queue_if_busy", False)) is not bool:
        raise StorageError("queue_if_busy exige true ou false")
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
    if "specs" in body:
        runtime.spec_references(body["specs"])
        if body["mode"] != "edit" or not body.get("write_paths"):
            raise StorageError("referências versionadas exigem uma edição com arquivos declarados")
    elif not body.get("instruction", "").strip():
        raise StorageError("informe uma instrução ou referências de especificação")
    runtime.skill_context(body.get("skills", []))


def _task(storage, pid, body, digest, previous_digests):
    with storage.stage_lock:
        modules = planning.get_modules(storage, pid)
        module = next((item for item in modules
                       if item.get("purpose") == "headless" and item["status"] != "concluído"), None)
        for item in modules:
            for task in item["tasks"]:
                request = task.get("operational_request")
                if request and request["id"] == body["request_id"]:
                    if request["sha256"] != digest and request["sha256"] not in previous_digests:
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
    selection = {k: body[k] for k in ("account_id", "model", "effort", "skills", "tier", "tier_reason", "transport",
                                     "write_paths", "specs", "unattended")
                 if k in body}
    authority_id = body.get("authority_id")
    mode = body["mode"]
    scoped = mode == "edit" or coordinator_required(storage, pid)
    if scoped and "authority_id" not in body and (mode == "read_only" or body.get("write_paths")):
        with storage.stage_lock:
            current = runtime._load_config(storage, pid)
            authority_id, account_id = _select_development(storage, pid, current, workspace, body, approved["billing"])
        if account_id is not None:
            selection["account_id"] = account_id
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
    if not scoped and "authority_id" in body:
        raise StorageError("a autoridade de desenvolvimento exige uma edição com worktree")
    approval = None
    authorize = None
    if scoped:
        def authorize(current):
            return _check_development(storage, pid, authority_id, current, workspace, agent,
                                      selection.get("account_id"), selection.get("write_paths", []), body["request_id"], mode=mode)
        with storage.stage_lock:
            approval = authorize(runtime._load_config(storage, pid))
    identity = {**body, **selection}
    identity.pop("unattended", None)
    identity.pop("queue_if_busy", None)
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    previous_digests = {hashlib.sha256(json.dumps(dict(identity, unattended=value), sort_keys=True).encode()).hexdigest()
                        for value in (True, False)}
    mid, tid = _task(storage, pid, body, digest, previous_digests)
    previous = runtime.initial_task_run(storage, pid, mid, tid)
    if previous:
        execution = runtime.get_run(storage, pid, previous)
        return {"module_id": mid, "task_id": tid, "run_id": previous, "reused": True,
                **(execution if execution.get("status") == "queued" else {})}
    if "queue_if_busy" in body:
        selection["queue_if_busy"] = body["queue_if_busy"]
    try:
        if body.get("unattended") and agent == "claude" and approved["billing"] == "subscription":
            raise Blocked("interactive_client_required", "dependency", "o transporte Claude desta assinatura exige um console interativo",
                          "abra a conversa no cliente oficial com a mesma conta quando houver uma pessoa disponível")
        execution = _start(storage, pid, config, workspace, agent, body["mode"], mid, tid,
                           body.get("instruction") or "Implemente conforme as referências versionadas.", selection,
                           approval=approval, authorize=authorize)
    except Blocked as exc:
        with storage.stage_lock:
            modules = planning.get_modules(storage, pid)
            request = next(task["operational_request"] for module in modules if module["id"] == mid
                           for task in module["tasks"] if task["id"] == tid)
            blocker = exc.payload()["blocker"]
            if request.get("last_blocker") != blocker:
                request.update(last_blocker=blocker, blocked_at=godot_runs._now())
                planning.save_modules(storage, pid, modules)
        raise
    return {"module_id": mid, "task_id": tid, "run_id": execution["id"], "reused": False,
            **(execution if execution.get("status") == "queued" else {}),
            **({"handoff": execution["handoff"]} if "handoff" in execution else {})}


def _approved_workspace(storage, pid, root, agent, mode):
    config = runtime.get_contract(storage, pid)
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


def engine_readiness(storage, pid, *, worktree=None, workspace=None):
    from . import unreal_mcp

    context = project_source.context(storage, pid)
    engine = context["engine"]
    if engine["id"] == "generic":
        raise StorageError("o projeto genérico não oferece operações de engine")
    source = Path(engine["descriptor"])
    descriptor = source if worktree is None else worktree / source.relative_to(workspace)
    if engine["id"] == "unreal":
        return {"engine": "unreal", **unreal_mcp.project_readiness(descriptor, engine.get("installation"),
                                                                 source_descriptor=source)}
    binding = editor_runs.binding_status(storage, pid, engine["id"], descriptor)
    return {"engine": engine["id"], "candidates": engine.get("candidates", []),
            "binding_matches": binding["binding_matches"], "engine_installation": binding,
            "editor_operations": [], "server": "no_mcp_adapter"}


def editor_operation(storage, pid, rid, body, *, is_cancelled=None):
    from . import unreal_mcp, unreal_tag_authoring

    operation = body.get("operation") if isinstance(body, dict) else None
    if operation == unreal_tag_authoring.OPERATION:
        if set(body) != {"operation", "tag"} or not callable(is_cancelled):
            raise StorageError("a declaração de Gameplay Tag exige a ferramenta tipada no turno do worker")

        def authorize_tag():
            with storage.stage_lock:
                if is_cancelled is not None and is_cancelled():
                    raise StorageError("o turno do worker encerrou")
                record, descriptor = _editor_scope(storage, pid, rid, unreal_tag_authoring.ACTION)
                policy = record["execution_policy"]
                if record["mode"] != "edit" or operation not in policy.get("editor_operations", ()):
                    raise Blocked("editor_scope_denied", "authorization", "a edição ativa não concede esta operação",
                                  "delegue uma edição com mcp_add_tag e o arquivo autorizado")
                cwd = runtime._registered_edit_worktree(storage, pid, record)
                target = unreal_tag_authoring.scoped_path(descriptor, cwd, policy.get("write_paths", ()))
                if target is None or not runtime._matching_worktree(cwd, policy["base_commit"], record["branch"]):
                    raise Blocked("editor_scope_denied", "authorization",
                                  "a declaração exige o DefaultGameplayTags.ini no escopo desta edição",
                                  "delegue uma edição com mcp_add_tag e o arquivo autorizado")
                return record, descriptor, target
        return unreal_tag_authoring.add_tag(storage, pid, body["tag"], authorize_tag, is_cancelled=is_cancelled)
    if operation not in ("discover", "list_tags", "list_plugins") or set(body) != (
            {"operation", "parent_tag"} if operation == "list_tags" else {"operation"}):
        raise StorageError("selecione uma operação MCP de leitura e informe somente seus campos")
    def authorize():
        with storage.stage_lock:
            return _editor_scope(storage, pid, rid)

    record, descriptor = authorize()
    endpoint = unreal_mcp.bound_endpoint(storage, pid, descriptor, record["agent"])
    if operation == "discover":
        available = unreal_mcp.verified_reads(storage, pid, endpoint)
        authorize()
        return {"operations": available, "editor_run_id": endpoint["editor_run_id"]}
    request = dict(endpoint, module_id=record["module_id"], task_id=record["task_id"])
    if operation == "list_tags":
        return unreal_mcp.read_tags(storage, pid, dict(request, parent_tag=body["parent_tag"]), authorize=authorize)
    return unreal_mcp.read_plugins(storage, pid, request, authorize=authorize)


def _editor_scope(storage, pid, rid, action="mcp_read"):
    record = next((item for item in runtime._load(storage, pid) if item["id"] == rid), None)
    if record is None:
        raise StorageError("execução do agente não encontrada")
    policy = record.get("execution_policy", {})
    if (record["finished_at"] or record["state"] != "running" or not policy.get("authority_id")
            or runtime._process_for(storage, pid, record) is None):
        raise Blocked("editor_scope_denied", "authorization", "a execução do agente não está autorizada e ativa",
                      "use uma delegação ativa sob política do projeto")
    grant = _run_authority(storage, pid, record)
    if action not in grant["scope"]["engine_actions"]:
        raise Blocked("editor_scope_denied", "authorization", "a política não concede a operação do Editor",
                      f"selecione uma autorização de desenvolvimento com {action}")
    _, source, kind, _ = project_source.source_of(storage, pid)
    if kind != "unreal":
        raise StorageError("esta operação exige um projeto Unreal")
    descriptor = Path(record["cwd"]) / source.relative_to(record["workspace"])
    return record, descriptor


def _start(storage, pid, config, workspace, agent, mode, mid, tid, instruction, options, *, approval=None, authorize=None,
           extend_scope=False, new_session=False):
    prompt = runtime.compose_brief(storage, pid, mid, tid, instruction, mode=mode,
                                   tier=options.get("tier", "T1"), workspace=workspace)
    try:
        return runtime.run(storage, pid, {**options, "agent": agent, "mode": mode,
            "revision": config["revision"], "workspace": str(workspace), "module_id": mid, "task_id": tid,
            "prompt": prompt, "confirm": True}, authority=approval, authorize_start=authorize,
            extend_scope=extend_scope, new_session=new_session)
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
    common = {"id", "action", "state", "requested_at", "decisions"}
    for approval_id, record in records.items():
        if (not validation_sessions.ID.fullmatch(approval_id) or type(record) is not dict or not common <= record.keys()
                or record["id"] != approval_id or type(record["requested_at"]) is not str
                or type(record["decisions"]) is not list):
            raise StorageError("registro de autorização inválido")
        keys = record.keys() - {"owner_generation"}
        if "owner_generation" in record and (type(record["owner_generation"]) is not str
                                             or not local_server.OWNER_GENERATION.fullmatch(record["owner_generation"])):
            raise StorageError("geração do proprietário inválida na autorização")
        if record["action"] == DEVELOPMENT:
            if (keys - {"policy_configured_at"} != common | {"scope", "workspace", "contract_revision"}
                    or "policy_configured_at" in keys and type(record["policy_configured_at"]) is not str
                    or type(record["workspace"]) is not str or type(record["contract_revision"]) is not str
                    or not re.fullmatch(r"[a-f0-9]{16}", record["contract_revision"])
                    or record["state"] not in ("approved", "revoked")):
                raise StorageError("vínculo da autoridade de desenvolvimento inválido")
            _development_scope(record["scope"])
        elif (record["action"] not in ("technical_review", RECONCILE_DELIVERY)
              or keys != common | {"run_id", "diff_sha256", "commit" if record["action"] == RECONCILE_DELIVERY else "write_paths"}
              or type(record["run_id"]) is not str or not validation_sessions.ID.fullmatch(record["run_id"])
              or type(record["diff_sha256"]) is not str or not re.fullmatch(r"[a-f0-9]{64}", record["diff_sha256"])):
            raise StorageError("solicitação de revisão técnica inválida")
        elif record["action"] == RECONCILE_DELIVERY:
            if type(record["commit"]) is not str or not runtime.GIT_REVISION.fullmatch(record["commit"]):
                raise StorageError("commit de reconciliação inválido na autorização")
        else:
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


def _development_scope(scope):
    required = {"agents", "account_ids", "write_roots", "engine_actions"}
    if type(scope) is dict and "conversation_mode" in scope:
        required |= {"conversation_mode", "conversation_binding"}
    if type(scope) is not dict or not required <= scope.keys() or scope.keys() - (required | {"request_id"}):
        raise StorageError("informe agents, account_ids, write_roots e engine_actions no escopo de desenvolvimento")
    for field, allowed, minimum, maximum in (("agents", tuple(runtime.AGENTS), 1, len(runtime.AGENTS)),
                                              ("engine_actions", ("build", "test", "mcp_read", "mcp_add_tag"), 0, 4)):
        values = scope[field]
        if (type(values) is not list or not minimum <= len(values) <= maximum
                or any(value not in allowed for value in values) or len(set(values)) != len(values)):
            raise StorageError(f"{field} inválido no escopo de desenvolvimento")
    accounts = scope["account_ids"]
    if (type(accounts) is not list or any(not agent_accounts.valid_id(item) for item in accounts)
            or len(accounts) != len(set(accounts))):
        raise StorageError("account_ids deve listar IDs distintos de contas já cadastradas")
    if "conversation_mode" in scope and (scope["conversation_mode"] not in runtime.MODES
                                         or type(scope["conversation_binding"]) is not str
                                         or not agent_accounts.FINGERPRINT.fullmatch(scope["conversation_binding"])
                                         or scope["engine_actions"] or len(accounts) != 1 or len(scope["agents"]) != 1):
        raise StorageError("escopo da conversa inválido")
    if scope.get("conversation_mode") == "read_only":
        if scope["write_roots"] != []:
            raise StorageError("a leitura não permite escrita")
    else:
        runtime.write_paths(scope["write_roots"])
    if "request_id" in scope and (type(scope["request_id"]) is not str or not REQUEST_ID.fullmatch(scope["request_id"])):
        raise StorageError("request_id inválido no escopo de desenvolvimento")
    return scope


def _development_revision(config):
    return runtime._revision({key: value for key, value in config.items() if key != "parallel_edits"})


def grant_development(storage, pid, body, *, consent=None):
    if body.keys() != {"action", "scope", "revision"} or body["action"] != DEVELOPMENT:
        raise StorageError("informe action=development_scope, scope e revision")
    scope = _development_scope(body["scope"])
    if "conversation_mode" in scope:
        raise StorageError("o escopo da conversa requer a prévia da janela")
    with storage.stage_lock:
        generation = _owner_generation(storage)
        if generation is _NO_OWNER:
            raise StorageError("configure a credencial do proprietário antes de conceder autoridade")
        entry, _, kind, root = project_source.source_of(storage, pid)
        if entry.get("archived"):
            raise StorageError("reabra o projeto antes de conceder autoridade de desenvolvimento")
        _, _, workspace = _approved_workspace(storage, pid, root, scope["agents"][0], "edit")
        current = runtime._load_config(storage, pid)
        runtime.check_revision(current, body["revision"])
        if set(scope["agents"]) - current["agents"].keys():
            raise StorageError("o escopo exige agentes já aprovados no contrato do projeto")
        if scope["engine_actions"] and kind != "unreal":
            raise StorageError("build e Automation por esta autoridade exigem um projeto Unreal")
        if consent:
            stamps = [agent_accounts._executable_stamp(current["agents"][a]["executable"]) for a in scope["agents"]]
            if not all(stamps):
                raise StorageError("um executável autorizado está indisponível")
            registry = agent_accounts._load(storage)
            rows = registry["accounts"]
            accounts = [agent_accounts._row(registry, aid) for aid in scope["account_ids"]]
            preview = consent(DEVELOPMENT, [pid, body, str(workspace), current, generation, stamps,
                                            {aid: rows[aid] for aid in scope["account_ids"]}, _approvals(storage, pid)],
                              consent_text.contract("Autorizar desenvolvimento?", entry.get("name", pid), current,
                                                    workspace=workspace, scope=scope, accounts=accounts))
            if preview:
                return {**preview, "workspace": str(workspace), "scope": scope}
        return _write_development_grant(storage, pid, scope, workspace, current, generation)


def _write_development_grant(storage, pid, scope, workspace, config, generation, *, from_policy=False):
    revision = _development_revision(config)
    records = _approvals(storage, pid)
    existing = next((item for item in records.values() if item["action"] == DEVELOPMENT
                     and item["contract_revision"] == revision and item["workspace"] == str(workspace)
                     and item["scope"] == scope and _approval_view(item, generation)["state"] == "approved"), None)
    if existing:
        if from_policy and "policy_configured_at" not in existing:
            existing = {**existing, "policy_configured_at": godot_runs._now()}
            records[existing["id"]] = existing
            storage.write_history(pid, APPROVALS, records)
        return existing, 200
    now = godot_runs._now()
    grant = {"id": uuid.uuid4().hex[:12], "action": DEVELOPMENT, "scope": scope, "workspace": str(workspace),
             "contract_revision": revision, "state": "approved", "requested_at": now,
             "decisions": [{"decision": "approve", "actor": "owner", "recorded_at": now}]}
    if generation is not None:
        grant["owner_generation"] = generation
    if from_policy:
        grant["policy_configured_at"] = now
    records[grant["id"]] = grant
    storage.write_history(pid, APPROVALS, records)
    return grant, 201


def _initial_contract(workspace, agents, current):
    discovered = runtime.discover_clis()
    executables = {agent: discovered.get(agent) for agent in agents}
    if not all(executables.values()):
        raise FieldError("accounts", "o executável oficial de um agente não foi localizado", "CLI instalado e descoberto pelo Studio",
                         "confira a instalação nas configurações de Contas e agentes")
    settings = {agent: {"executable": exe, "billing": "subscription", "timeout_s": runtime.TIMEOUT_CAP_S,
                        "max_budget_usd": 0.05, "model": ""} for agent, exe in executables.items()}
    parallel = {"parallel_edits": current["parallel_edits"]} if "parallel_edits" in current else {}
    return runtime.prepare_config({"enabled": True, "agents": settings, "edit_roots": [workspace], "read_roots": [],
                                   "confirm": True, **parallel})


def development_policy(storage, body, *, consent=None, conversation=None):
    """Preview or apply a workspace policy using the existing runtime and grant records."""
    required = {"path", "accounts", "write_roots", "engine_actions"}
    if type(body) is not dict:
        raise StorageError("informe os dados da política em um objeto")
    apply = body.keys() == required | {"confirm", "revision"}
    if (not apply and body.keys() != required) or (apply and body["confirm"] is not True):
        raise StorageError("informe projeto, nomes das contas, pastas de escrita e operações autorizadas; confirme com a revisão da prévia")
    names = body["accounts"]
    if (type(names) is not list or not names or any(type(name) is not str or not name.strip() for name in names)
            or len({name.strip().casefold() for name in names}) != len(names)):
        raise StorageError("informe uma lista de nomes distintos de contas existentes")
    descriptor, kind, root, descriptor_hash = project_source.inspect_link(storage, body["path"])
    workspace = str(root) if kind == "generic" else project_source.repository(root)
    if not workspace or runtime.boundary_problem(workspace):
        raise StorageError("o projeto precisa estar em um repositório Git local elegível")
    git_root, store_root = Path(workspace), storage.projects_dir
    if git_root.is_relative_to(store_root) or store_root.is_relative_to(git_root):
        raise StorageError("a raiz Git e o armazenamento do Studio devem estar em pastas separadas")
    if body["engine_actions"] and kind != "unreal":
        raise StorageError("nesta política, as operações de engine exigem projeto Unreal")
    with storage.stage_lock, ExitStack() as admission:
        generation = _owner_generation(storage)
        if generation is _NO_OWNER:
            raise StorageError("configure a credencial do proprietário antes de definir a política")
        accounts = agent_accounts.policy_accounts(storage, [name.strip() for name in names])
        chat_scope = {}
        if conversation is not None:
            from .coordination_profiles import digest
            aid, account = accounts[0]
            if len(accounts) != 1 or aid != conversation["account_id"]:
                raise StorageError("a conta da prévia mudou")
            chat_scope = {"conversation_mode": conversation["mode"],
                          "conversation_binding": digest([account["profile"], account["identity"]])}
        scope = _development_scope({"agents": sorted({row["agent"] for _, row in accounts}),
                                    "account_ids": sorted(aid for aid, _ in accounts),
                                    "write_roots": body["write_roots"], "engine_actions": body["engine_actions"], **chat_scope})
        existing = project_source.find_link(storage, descriptor, kind)
        pid = existing["id"] if existing else None
        if conversation is not None and pid != conversation["pid"]:
            raise StorageError("o vínculo do projeto mudou")
        # Mesmo com a origem já vinculada, a confirmação grava a concessão e o contrato.
        if apply and existing:
            admission.enter_context(storage.kernel.admit(pid, "mutation"))
        if existing and existing.get("archived"):
            raise StorageError("reabra o projeto antes de definir a política")
        current = runtime._load_config(storage, pid) if pid else runtime._default_config()
        initial = _development_revision(current) == _development_revision(runtime._default_config())
        reading = chat_scope.get("conversation_mode") == "read_only"
        history = [item for item in _approvals(storage, pid).values() if item["action"] == DEVELOPMENT] if pid else []
        if initial:
            config = _initial_contract(workspace, scope["agents"], current)
            if reading:
                config.update(read_roots=[workspace], edit_roots=[])
        else:
            config = dict(current)
            # Só ampliar um contrato criado pela conversa, com nova prévia nativa.
            managed = chat_scope and any(
                "conversation_mode" in item["scope"] and "policy_configured_at" in item
                and item["contract_revision"] == _development_revision(current)
                and item["workspace"] == workspace for item in history)
            if managed and not reading and not config["edit_roots"] and config["read_roots"] == [workspace]:
                config.update(read_roots=[], edit_roots=[workspace])
            roots = config["edit_roots"] + (config["read_roots"] if reading else [])
            if (not config["enabled"] or Path(workspace) not in map(Path, roots)
                    or any(config["agents"].get(agent, {}).get("billing") != "subscription" for agent in scope["agents"])):
                raise Blocked("development_contract_conflict", "authorization", "o projeto já tem um contrato diferente desta política",
                              "confira as contas, a raiz Git e o modo do contrato existente")
        stamps = [agent_accounts._executable_stamp(config["agents"][agent]["executable"]) for agent in scope["agents"]]
        if not all(stamps):
            raise FieldError("accounts", "um executável autorizado está indisponível", "CLI presente no caminho autorizado",
                             "confira a instalação nas configurações do Agent Runtime")
        identity = [pid, str(descriptor), descriptor_hash, scope, accounts, current, config, generation, stamps, history]
        revision = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        preview = {"state": "preview", "revision": revision, "workspace": workspace,
                   "accounts": [{"name": row["name"], "agent": row["agent"]} for _, row in accounts],
                   "write_roots": scope["write_roots"], "engine_actions": scope["engine_actions"], "additional_budget_usd": 0}
        if consent or conversation:
            message = consent_text.contract("Autorizar a política de desenvolvimento?",
                                            (existing or {}).get("name") or Path(workspace).name, config,
                                            workspace=workspace, scope=scope, accounts=preview["accounts"],
                                            selection=conversation)
        if not apply:
            if conversation:
                preview["confirmation"] = message
            if consent:
                preview.update(consent("development_policy", [body, revision], message, preview_only=True))
            return preview
        if body["revision"] != revision:
            raise FieldError("revision", "a política ou o projeto mudou", "revisão SHA-256 da prévia vigente",
                             "gere e confira outra prévia antes de confirmar", status=409)
        if consent:
            consent("development_policy", [{k: body[k] for k in required}, revision], message, require=True)
        linked = project_source.link(storage, {"path": str(descriptor)}, expected_digest=descriptor_hash)
        if pid != linked["project_id"]:
            pid = linked["project_id"]
            admission.enter_context(storage.kernel.admit(pid, "mutation"))
        # The grant is written before the initial contract. Until the matching contract exists it cannot authorize a run.
        grant, _ = _write_development_grant(storage, pid, scope, git_root, config, generation, from_policy=True)
        if config != current:
            storage.write_history(pid, runtime.CONFIG, config)
        return {**preview, "state": "configured", "project_id": pid, "authority_id": grant["id"]}


def _development_scope_covers(scope, agent, account_id, paths, request_id, mode):
    if "conversation_mode" in scope:
        if account_id is None or mode == "edit" and (
                scope["conversation_mode"] != "edit" or any(path not in scope["write_roots"] for path in paths)):
            return False
    roots = [runtime._path_key(path) for path in scope["write_roots"]]
    return (agent in scope["agents"] and (account_id is None or account_id in scope["account_ids"])
            and ("request_id" not in scope or scope["request_id"] == request_id)
            and (mode == "read_only" or bool(paths) and all(any(path == root or path.startswith(root + "/") for root in roots)
                                                           for path in map(runtime._path_key, paths))))


def _select_development(storage, pid, config, workspace, body, billing):
    agent = body["agent"]
    selected = body.get("account_id")
    generation = _owner_generation(storage)
    revision = _development_revision(config)
    matches = []
    for grant in _approvals(storage, pid).values():
        if (grant["action"] != DEVELOPMENT or _approval_view(grant, generation)["state"] != "approved"
                or grant["contract_revision"] != revision or Path(grant["workspace"]) != workspace):
            continue
        scope = grant["scope"]
        accounts = [selected] if selected is not None or billing != "subscription" else scope["account_ids"]
        for account_id in accounts:
            if not _development_scope_covers(scope, agent, account_id, body.get("write_paths", []), body["request_id"], body["mode"]):
                continue
            if account_id is not None:
                try:
                    profile = agent_accounts.get_selection(storage, account_id, agent)
                except StorageError:
                    continue
                if billing == "subscription" and not profile["subscription_only"]:
                    continue
            matches.append((grant["id"], account_id))
    default = agent_accounts.default_account(storage, agent) if selected is None and billing == "subscription" else None
    if default is not None:
        matches = [match for match in matches if match[1] == default] or matches
    if len(matches) > 1:
        raise Blocked("development_policy_ambiguous", "authorization", "mais de uma concessão e conta atendem à edição",
                      "o coordenador deve selecionar a conta e autoridade em uso para esta Task")
    return matches[0] if matches else (None, selected)


def _check_development(storage, pid, authority_id, config, workspace, agent, account_id, paths, request_id, *, mode="edit"):
    records = _approvals(storage, pid)
    authorities = {key: item for key, item in records.items() if item["action"] == DEVELOPMENT}
    if authority_id is None and not authorities:
        return None  # Existing projects retain their established per-diff workflow.
    denial = "use uma autoridade vigente para o escopo ou peça autorização individual ao proprietário"
    grant = authorities.get(authority_id) if isinstance(authority_id, str) else None
    if not grant or _approval_view(grant, _owner_generation(storage))["state"] != "approved":
        raise Blocked("development_authority_required", "authorization", "a operação exige autoridade de desenvolvimento vigente", denial)
    if grant["contract_revision"] != _development_revision(config) or Path(grant["workspace"]) != workspace:
        raise Blocked("development_authority_stale", "authorization", "o contrato ou a raiz autorizada mudou", denial)
    if not _development_scope_covers(grant["scope"], agent, account_id, paths, request_id, mode):
        raise Blocked("development_scope_denied", "authorization", "agente, conta, solicitação ou arquivos fora do escopo", denial)
    if "conversation_binding" in grant["scope"]:
        from .coordination_profiles import digest
        row = agent_accounts.get_selection(storage, account_id, agent)
        if not row["subscription_only"] or digest([row["profile"], row["identity"]]) != grant["scope"]["conversation_binding"]:
            raise Blocked("development_authority_stale", "authorization", "o perfil da conta mudou", denial)
    return grant


def _approvals(storage, pid):
    records = storage.read_structured(pid, APPROVALS)
    validate_approvals(records)
    return records


def coordinator_required(storage, pid):
    if storage.get_entry(pid) is None:
        return False
    return any("policy_configured_at" in item for item in _approvals(storage, pid).values())


def _owner_generation(storage):
    try:
        credential = local_server.owner_credential(storage.projects_dir)
    except (StorageError, OSError):
        return _NO_OWNER
    return credential[1] if credential else _NO_OWNER


def _approval_view(record, generation):
    if record["state"] in ("approved", "pending") and record.get("owner_generation") != generation:
        if generation is _NO_OWNER and record["state"] == "pending" and "owner_generation" not in record:
            return record  # A request can await the first enrollment.
        return {**record, "state": "stale", "recorded_state": record["state"]}
    return record


def approval_status(storage, pid, approval_id=None):
    with storage.stage_lock:
        records = _approvals(storage, pid)
        generation = _owner_generation(storage)
        try:
            revision = (_development_revision(runtime._load_config(storage, pid))
                        if any(item["action"] == DEVELOPMENT for item in records.values()) else None)
        except (OSError, StorageError):
            revision = None

        def present(record):
            view = _approval_view(record, generation)
            if record["action"] == DEVELOPMENT:
                return {**view, "contract_matches": record["contract_revision"] == revision if revision is not None else None}
            return view

        if approval_id is None:
            return {"requests": [present(record) for record in reversed(list(records.values()))]}
        if approval_id not in records:
            raise FieldError("approval_id", "solicitação não encontrada", "ID de autorização deste projeto",
                             "consulte GET /api/projects/<id>/approvals", status=404)
        return present(records[approval_id])


def _technical_scope(storage, pid, rid, *, reconciliation=False, allow_partial=False):
    entry, _, _, root = project_source.source_of(storage, pid)
    if entry.get("archived"):
        raise Blocked("project_archived", "dependency", "o projeto está arquivado", "reabra o projeto")
    run, cwd, digest = runtime.technical_candidate(storage, pid, rid, reconciliation=reconciliation,
                                                   allow_partial=allow_partial)
    if reconciliation:
        # Observing an external integration does not grant the right to edit or build.
        repository = project_source.repository(root)
        workspace = Path(repository) if repository else None
    else:
        _, _, workspace = _approved_workspace(storage, pid, root, run["agent"], "edit")
    if Path(run["workspace"]) != workspace:
        raise Blocked("workspace_not_approved", "authorization", "a edição não pertence à raiz Git autorizada",
                      "selecione uma entrega do mesmo projeto")
    if not reconciliation:
        runtime._check_technical_checkout(run, cwd, digest)
    return run, digest


def request_approval(storage, pid, body):
    rid = body.get("run_id")
    action = body.get("action")
    reconciliation = action == RECONCILE_DELIVERY
    if (action not in ("technical_review", RECONCILE_DELIVERY)
            or body.keys() != ({"action", "run_id", "commit"} if reconciliation else {"action", "run_id"})):
        raise FieldError("action", "tipo de autorização inválido", "technical_review ou reconcile_delivery com commit Git",
                         "solicite revisão de uma execução de edição deste projeto")
    if type(rid) is not str or not validation_sessions.ID.fullmatch(rid):
        raise FieldError("run_id", "identificador inválido", "ID de execução do Agent Runtime",
                         "consulte GET /api/projects/<id>/agent-runs")
    with storage.stage_lock:
        run, digest = _technical_scope(storage, pid, rid, reconciliation=reconciliation, allow_partial=True)
        if reconciliation:
            commit = body.get("commit")
            if type(commit) is not str or not runtime.GIT_REVISION.fullmatch(commit):
                raise FieldError("commit", "revisão inválida", "SHA Git completo",
                                 "informe o commit integrado no ramo do projeto vinculado")
            runtime.integration_proof(run, Path(run["cwd"]), digest, commit)
        details = {"commit": commit} if reconciliation else {"write_paths": run["execution_policy"]["write_paths"]}
        records = _approvals(storage, pid)
        generation = _owner_generation(storage)
        existing = next((item for item in records.values() if item["action"] == action and item.get("run_id") == rid
                         and item.get("diff_sha256") == digest and all(item.get(k) == v for k, v in details.items())
                         and item.get("owner_generation") == (None if generation is _NO_OWNER else generation)), None)
        if existing:
            return existing, 200
        rid_approval = uuid.uuid4().hex[:12]
        request = {"id": rid_approval, "action": action, "run_id": rid, "diff_sha256": digest,
                   **details, "state": "pending",
                   "requested_at": godot_runs._now(), "decisions": []}
        if generation not in (_NO_OWNER, None):
            request["owner_generation"] = generation
        records[rid_approval] = request
        storage.write_history(pid, APPROVALS, records)
        return request, 201


def decide_approval(storage, pid, approval_id, body, *, consent=None):
    decision = body.get("decision")
    target = {"approve": "approved", "deny": "denied", "revoke": "revoked"}
    if body.keys() != {"decision"} or type(decision) is not str or decision not in target:
        raise FieldError("decision", "decisão inválida", "approve, deny ou revoke",
                         "consulte a solicitação e envie uma das decisões")
    with storage.stage_lock:
        if _owner_generation(storage) is _NO_OWNER:
            raise StorageError("configure a credencial do proprietário antes de decidir a autorização")
        request = approval_status(storage, pid, approval_id)
        if request["state"] == target[decision]:
            return request
        if request["state"] != ("approved" if decision == "revoke" else "pending"):
            raise FieldError("decision", "transição incompatível com o estado atual", "approve/deny pendente ou revoke aprovada",
                             "consulte o estado atual da solicitação", status=409)
        if decision == "approve":
            reconciliation = request["action"] == RECONCILE_DELIVERY
            run, digest = _technical_scope(storage, pid, request["run_id"], reconciliation=reconciliation, allow_partial=True)
            if digest != request["diff_sha256"]:
                raise StorageError("o diff ou o escopo desta solicitação mudou")
            if reconciliation:
                runtime.integration_proof(run, Path(run["cwd"]), digest, request["commit"])
            elif run["execution_policy"]["write_paths"] != request["write_paths"]:
                raise StorageError("o escopo desta solicitação mudou")
            if consent:
                title = "Autorizar reconciliação?" if reconciliation else "Autorizar revisão técnica?"
                preview = consent("approve_delivery", [pid, approval_id, request],
                                  consent_text.delivery(title, storage.get_entry(pid)["name"], request["run_id"],
                                                        run, digest, commit=request.get("commit")))
                if preview:
                    return preview
        records = _approvals(storage, pid)
        record = {**records[approval_id], "state": target[decision], "decisions": [*request["decisions"],
                  {"decision": decision, "actor": "owner", "recorded_at": godot_runs._now()}]}
        records[approval_id] = record
        storage.write_history(pid, APPROVALS, records)
        return record


def _run_authority(storage, pid, run, config=None):
    policy = run.get("execution_policy", {})
    config = config if config is not None else runtime._load_config(storage, pid)
    task = runtime.task_of(storage, pid, run["module_id"], run["task_id"])
    return _check_development(storage, pid, policy.get("authority_id"), config, Path(run["workspace"]), run["agent"],
                              (run.get("account") or {}).get("id"), policy.get("write_paths", []),
                              task.get("operational_request", {}).get("id"), mode=run["mode"])


def _grant(storage, pid, rid, approval_id, *, integration_commit=None, partial_validation=False):
    reconciliation = integration_commit is not None
    if approval_id is None:
        run, digest = _technical_scope(storage, pid, rid, reconciliation=reconciliation, allow_partial=partial_validation)
        if run.get("execution_policy", {}).get("base_commit"):
            authority = _run_authority(storage, pid, run)
            if authority is not None:
                return {**authority, "diff_sha256": digest}
    if type(approval_id) is not str or not validation_sessions.ID.fullmatch(approval_id):
        raise Blocked("technical_approval_required", "authorization", "a revisão técnica exige uma autorização do proprietário",
                      "solicite technical_review ou reconcile_delivery em POST /api/projects/<id>/approvals e use o ID aprovado")
    approval = approval_status(storage, pid, approval_id)
    allowed_actions = ("technical_review", RECONCILE_DELIVERY) if reconciliation else ("technical_review",)
    if approval["state"] != "approved" or approval["action"] not in allowed_actions or approval.get("run_id") != rid:
        raise Blocked("technical_approval_required", "authorization", "a autorização não está aprovada para esta execução",
                      "consulte a solicitação desta entrega e aguarde a aprovação")
    run, digest = _technical_scope(storage, pid, rid, reconciliation=reconciliation, allow_partial=True)
    if digest != approval["diff_sha256"]:
        raise StorageError("o diff ou o escopo desta solicitação mudou")
    if approval["action"] == RECONCILE_DELIVERY:
        if approval["commit"] != integration_commit:
            raise StorageError("a autorização corresponde a outro commit de integração")
    elif run.get("execution_policy", {}).get("write_paths") != approval["write_paths"]:
        raise StorageError("o escopo desta solicitação mudou")
    return approval


def review_edit(storage, pid, rid, body, *, owner=False):
    if body.get("decision") == "changes_requested":
        if (body.keys() != {"decision", "confirm", "instruction"} or body.get("confirm") is not True):
            raise StorageError("confirme o pedido de correção e informe a instrução")
        return resume(storage, pid, rid, {"instruction": body["instruction"]}, require_authority=True)
    with storage.stage_lock:
        previous = runtime.get_run(storage, pid, rid)
        policy = previous.get("execution_policy", {})
        if "approval_id" not in body and not policy.get("authority_id"):
            error = FieldError("approval_id", "o aceite técnico exige autorização do proprietário",
                               "ID de uma autorização aprovada para este run",
                               "solicite technical_review em POST /api/projects/<id>/approvals", status=403)
            error.payload["blocker"] = OWNER_ACTION
            raise error
        if body.get("decision") != "accept" or body.get("confirm") is not True or body.keys() - {"decision", "confirm", "approval_id"}:
            raise FieldError("decision", "o coordenador registra somente aceite técnico com aprovação delimitada",
                             "decision=accept, confirm=true e approval_id", "consulte a autorização desta execução")
        grant = _grant(storage, pid, rid, body.get("approval_id"))
        if "conversation_mode" in grant.get("scope", {}) and not owner:
            raise FieldError("Authorization", "A conversa exige o aceite do proprietário.",
                             "confirmação da janela", "confira o diff e aceite a entrega no Chat", status=403)
        requires_engine = any(tool.get("name") == "lia_unreal_build" for tool in policy.get("dynamic_tools", []))
        if body.get("approval_id") is None and requires_engine:
            from . import worker_engine
            try:
                verified = worker_engine.final_evidence(storage, pid, previous, Path(previous["cwd"]))["status"] == "verified"
            except StorageError:
                verified = False
            if not verified:
                raise Blocked("engine_validation_pending", "dependency", "o diff final ainda não tem as evidências Unreal exigidas",
                              "retome a edição para compilar e testar o conteúdo final ou solicite uma exceção individual")
        return runtime.accept_technically(storage, pid, rid, grant)


def delivery_consent(storage, consent, pid, rid, run, body, action):
    diff = ((run.get("result") or {}).get("diff") or {}).get("diff_sha256")
    if not diff or run.get("review") != "pending":
        raise StorageError("não há entrega com diff pendente para conferir")
    label = "Aceitar a entrega" if action == "accept_delivery" else "Confirmar o aceite técnico"
    name = (storage.get_entry(pid) or {}).get("name", pid)
    return consent(action, [pid, rid, body, run], consent_text.delivery(label + "?", name, rid, run, diff))


def accept_as_owner(storage, pid, rid, body, *, consent=None):
    if body.get("decision") != "accept" or body.get("confirm") is not True or body.keys() != {"decision", "confirm"}:
        raise FieldError("decision", "esta rota conclui o aceite administrativo de uma entrega revisada tecnicamente",
                         "decision=accept, confirm=true", "confira a entrega antes de registrar o aceite")
    with storage.stage_lock:
        run = runtime.get_run(storage, pid, rid)
        if (run.get("technical_review") or {}).get("state") != "accepted":
            raise FieldError("technical_review", "a edição ainda não tem aceite técnico confirmado", "estado accepted",
                             "conclua a revisão técnica do worktree antes de registrar o aceite", status=409)
        if consent:
            preview = delivery_consent(storage, consent, pid, rid, run, body, "accept_delivery")
            if preview:
                return preview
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
    if ("approval_id" in body or previous.get("execution_policy", {}).get("authority_id") or "worker_request" in body
            or previous["state"] != "completed"):
        body = dict(body)
        with storage.stage_lock:
            requested_approval = body.pop("approval_id", None)
            approval = _grant(storage, pid, rid, requested_approval, partial_validation=True)
            if "worker_request" in body:
                index = body.pop("worker_request")
                requests = (previous.get("result") or {}).get("worker_engine_requests", [])
                if (type(index) is not int or not 1 <= index <= len(requests)
                        or body.keys() - {"confirm", "build_run_id"}):
                    raise StorageError("use um índice de solicitação da engine registrado na execução")
                body.update(requests[index - 1])
            if approval["action"] == DEVELOPMENT and (body.get("action") not in approval["scope"]["engine_actions"]
                                                      or body.get("configuration", "Development") != "Development"):
                raise Blocked("engine_scope_denied", "authorization", "operação da engine fora da autoridade de desenvolvimento",
                              "use build ou Automation autorizado ou solicite aprovação individual")
            if not previous.get("execution_policy", {}).get("unreal_contained"):
                return runtime.verify_with_unreal(storage, pid, rid, body, technical_approval=approval["id"])

        from . import worker_engine
        refresh_lock = threading.Lock()
        # _ReviewedBuild also checks cancellation from inside stage_lock.
        # Only external pollers may queue on refresh_lock before taking L1.
        owns_stage = getattr(storage.stage_lock, "held_by_me", None) or storage.stage_lock._is_owned
        next_check = 0.0
        revoked = False

        def refresh_locked():
            nonlocal next_check, revoked
            if not revoked and monotonic() >= next_check:
                current = approval_status(storage, pid, approval["id"])
                revoked = current["state"] != "approved" or not current.get("contract_matches")
                next_check = monotonic() + 1
            return revoked

        def is_cancelled():
            if revoked or monotonic() < next_check:
                return revoked
            if owns_stage():
                return refresh_locked()
            with refresh_lock, storage.stage_lock:
                return refresh_locked()

        def authorize():
            with storage.stage_lock:
                current = _grant(storage, pid, rid, requested_approval, partial_validation=True)
                if (current["id"], current["diff_sha256"]) != (approval["id"], approval["diff_sha256"]):
                    raise StorageError("a autorização ou o diff da entrega mudou antes do teste")

        with _submission((str(storage.projects_dir), pid, rid, "checkpoint_validation")):
            if body.get("action") == "build":
                return worker_engine.build_reviewed_checkpoint(storage, pid, previous, body, approval, authorize, is_cancelled)
            return worker_engine.test_preserved_build(storage, pid, previous, body, approval["id"], authorize, is_cancelled)
    return runtime.verify_with_unreal(storage, pid, rid, body)


def reconcile_edit(storage, pid, rid, body):
    commit = body.get("commit")
    if (body.keys() - {"commit", "approval_id"} or type(commit) is not str or not runtime.GIT_REVISION.fullmatch(commit)):
        raise StorageError("informe o SHA Git completo da integração externa")
    with storage.stage_lock:
        _grant(storage, pid, rid, body.get("approval_id"), integration_commit=commit)
        return runtime.reconcile_integration(storage, pid, rid, commit)


def resume(storage, pid, rid, body, *, require_authority=False):
    if (type(body) is not dict or body.keys() - {"instruction", "add_write_paths", "authority_id", "new_session"}
            or type(body.get("instruction")) is not str or not 1 <= len(body["instruction"].strip()) <= 600
            or "\x00" in body["instruction"] or type(body.get("new_session", False)) is not bool
            or "authority_id" in body and "add_write_paths" not in body and not body.get("new_session")):
        raise StorageError("informe uma instrução curta para retomar a sessão")
    new_session = body.get("new_session", False)
    entry, _, _, root = project_source.source_of(storage, pid)
    if entry.get("archived"):
        raise Blocked("project_archived", "dependency", "o projeto está arquivado", "reabra o projeto no Studio")
    previous = runtime.get_run(storage, pid, rid)
    agent, mode = previous["agent"], previous["mode"]
    config, approved, workspace = _approved_workspace(storage, pid, root, agent, mode)
    if Path(previous["workspace"]) != workspace:
        raise StorageError("a sessão não pertence à raiz Git vinculada")
    if not previous["finished_at"] or not new_session and not (previous.get("result") or {}).get("session_id"):
        raise Blocked("session_unavailable", "dependency", "a execução não tem sessão retomável",
                      "aguarde a execução ou abra uma nova sessão a partir de um checkpoint de edição autorizado")
    tier = previous.get("execution_policy", {}).get("tier", "T1")
    options = {"resume_of": rid, "tier": tier,
               "tier_reason": "Retomar sessão na faixa de capacidade já registrada."}
    if previous.get("account"):
        options["account_id"] = previous["account"]["id"]
    extend_scope = "add_write_paths" in body
    previous_paths = previous.get("execution_policy", {}).get("write_paths", [])
    if new_session and (mode != "edit" or not previous_paths):
        raise StorageError("uma nova sessão no checkpoint exige uma edição com escopo registrado")
    if extend_scope:
        if mode != "edit" or not previous_paths:
            raise StorageError("só uma edição com escopo registrado pode ampliar os caminhos na retomada")
        held = {runtime._path_key(path) for path in previous_paths}
        new_paths = [path for path in runtime.write_paths(body["add_write_paths"]) if runtime._path_key(path) not in held]
        if not new_paths:
            raise StorageError("informe ao menos um caminho adicional para ampliar o escopo")
        options["write_paths"] = runtime.write_paths([*previous_paths, *new_paths])
    approval = authorize = None
    if mode == "edit" or coordinator_required(storage, pid):
        legacy_read = mode == "read_only" and not previous.get("execution_policy", {}).get("authority_id")
        legacy_authority = request_id = None
        if legacy_read:
            if "account_id" not in options:
                raise Blocked("development_authority_required", "authorization", "a sessão anterior não registrou uma conta verificável",
                              "abra uma nova leitura com uma conta autorizada pela política do projeto")
            task = runtime.task_of(storage, pid, previous["module_id"], previous["task_id"])
            request_id = task.get("operational_request", {}).get("id")
            with storage.stage_lock:
                legacy_authority, _ = _select_development(storage, pid, runtime._load_config(storage, pid), workspace,
                                                          {"agent": agent, "mode": mode, "request_id": request_id,
                                                           "account_id": options["account_id"]}, approved["billing"])
        def authorize(current):
            if legacy_read:
                return _check_development(storage, pid, legacy_authority, current, workspace, agent,
                                          options["account_id"], [], request_id, mode=mode)
            if extend_scope or new_session:
                authority_id = body.get("authority_id", previous.get("execution_policy", {}).get("authority_id"))
                task = runtime.task_of(storage, pid, previous["module_id"], previous["task_id"])
                grant = _check_development(storage, pid, authority_id, current, workspace, agent, options.get("account_id"),
                                           options.get("write_paths", previous_paths), task.get("operational_request", {}).get("id"))
                if grant is None:
                    raise Blocked("development_authority_required", "authorization", "a retomada do checkpoint exige autoridade de desenvolvimento",
                                  "solicite ao proprietário uma autoridade que cubra todos os caminhos")
                return grant
            return _run_authority(storage, pid, previous, current)
        with storage.stage_lock:
            approval = authorize(runtime._load_config(storage, pid))
            if extend_scope or new_session:
                runtime.check_edit_checkpoint(storage, pid, previous)
    if require_authority and not approval:
        raise Blocked("development_authority_required", "authorization", "o pedido de correção precisa de autoridade de desenvolvimento",
                      "solicite ao proprietário uma autoridade para este escopo")
    execution = _start(storage, pid, config, workspace, agent, mode, previous["module_id"], previous["task_id"],
                       body["instruction"], options, approval=approval, authorize=authorize, extend_scope=extend_scope,
                       new_session=new_session)
    return {"run_id": execution["id"], "task_id": previous["task_id"],
            **({"handoff": execution["handoff"]} if "handoff" in execution else {})}
