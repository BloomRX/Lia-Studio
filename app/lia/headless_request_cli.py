"""Resolve a human request for the existing, locally claimed Studio service."""
from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import re

from . import agent_accounts, planning, project_source, validation_sessions
from .storage import Storage, StorageError


def request_body(objective, verify, write_paths):
    objective, verify = objective.strip(), verify.strip()
    if not 1 <= len(objective) <= 600 or "\x00" in objective:
        raise ValueError("informe um objetivo de 1 a 600 caracteres. Use --spec para instruções de edição em arquivo versionado")
    if len(verify) > 500 or "\x00" in verify:
        raise ValueError("o critério aceita até 500 caracteres")
    write_paths = sorted(write_paths, key=str.casefold)
    body = {"title": " ".join(objective.split())[:120], "instruction": objective,
            "mode": "edit" if write_paths else "read_only"}
    if write_paths:
        body["write_paths"] = write_paths
    if verify:
        body["verify"] = verify
    return body


def _request_id(body, label, account_id, specs=()):
    seed = json.dumps([body, label, account_id, specs], sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "lia-cli-" + hashlib.sha256(seed).hexdigest()


def _json_request(port, method, route, body=None):
    limit = 4 * 1024 * 1024
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        connection.request(method, route, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        status = response.status
        raw = response.read(limit + 1)
        payload = json.loads(raw) if len(raw) <= limit else None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ValueError("não foi possível confirmar a resposta local; repita os mesmos argumentos para recuperar o pedido") from exc
    finally:
        connection.close()
    if not isinstance(payload, dict):
        raise ValueError("a instância local retornou um resultado inválido")
    if status not in (200, 201):
        message = payload.get("error")
        fields = [payload.get(key) for key in ("validation", "blocker")]
        action = next((field["action"] for field in fields if isinstance(field, dict)
                       and isinstance(field.get("action"), str) and field["action"]), "")
        raise ValueError(" ".join(filter(None, (message if isinstance(message, str) else "a instância local recusou o pedido", action))))
    return payload


def _linked_project(storage, folder):
    descriptor, kind = project_source._descriptor(str(Path(folder).absolute()))
    source = {"descriptor": str(descriptor), "engine": kind}
    matches = [entry["id"] for entry in storage.list_projects() if entry.get("source") == source]
    if not matches:
        raise ValueError("a pasta ainda não está vinculada; configure a política de desenvolvimento para ela")
    if len(matches) > 1:
        raise ValueError("a pasta tem mais de um vínculo no Studio")
    pid, = matches
    if not validation_sessions.ID.fullmatch(pid):
        raise StorageError("vínculo com identificador inválido")
    return pid


def _account(capabilities, name):
    rows = capabilities.get("accounts")
    if not isinstance(rows, list):
        raise ValueError("a instância local não informou as contas cadastradas")
    matches = [row for row in rows if isinstance(row, dict) and isinstance(row.get("name"), str)
               and row["name"].casefold() == name.casefold()]
    if len(matches) > 1:
        raise ValueError("mais de uma conta tem esse nome; renomeie as contas para identificá-las")
    if not matches:
        return None
    row, = matches
    if not agent_accounts.valid_id(row.get("id")) or row.get("agent") not in agent_accounts.AGENTS:
        raise ValueError("a instância local retornou metadados de conta inválidos")
    return row


def _task_keys(storage, pid):
    tasks = {}
    for module in planning.get_modules(storage, pid):
        for task in module.get("tasks", []):
            request = task.get("operational_request")
            if isinstance(request, dict) and isinstance(request.get("id"), str):
                tasks[request["id"]] = module["id"], task.get("id")
    return tasks


def _runs(port, base):
    payload = _json_request(port, "GET", base + "/agent-runs")
    runs = payload.get("runs")
    if not isinstance(runs, list):
        raise ValueError("a instância local não informou o histórico de execuções")
    if any(not isinstance(run, dict) for run in runs):
        raise ValueError("a instância local retornou registros de execução inválidos")
    return runs


def _last_run(runs, task):
    return next((run for run in reversed(runs) if (run.get("module_id"), run.get("task_id")) == task), None)


def _historical_run(tasks, runs, body, label, name, specs):
    matches = {}
    for run in reversed(runs):
        account = run.get("account")
        if (isinstance(account, dict) and isinstance(account.get("name"), str) and account["name"].casefold() == name.casefold()
                and agent_accounts.valid_id(aid := account.get("id"))
                and tasks.get(_request_id(body, label, aid, specs)) == (run.get("module_id"), run.get("task_id"))):
            matches.setdefault(aid, run)
    if len(matches) > 1:
        raise ValueError("mais de uma conta usou esse nome nesse pedido; consulte com o nome atual da conta")
    return next(iter(matches.values()), None)


def _check_account(run, account, name):
    selected = run.get("account")
    if not isinstance(selected, dict) or not isinstance(selected.get("name"), str):
        raise ValueError("a execução registrada não informa a conta selecionada")
    if ((account is not None and (selected.get("id") != account["id"] or run.get("agent") != account["agent"]))
            or (account is None and selected["name"].casefold() != name.casefold())):
        raise ValueError("o pedido pertence a outra conta; confira o nome da conta selecionada")


def _result(port, base, run, *, reused, handoff=None):
    rid = run.get("id")
    status = run.get("status")
    if not isinstance(rid, str) or not validation_sessions.ID.fullmatch(rid) or status not in (
            "running", "cancellation_pending", "completed", "failed", "cancelled"):
        raise ValueError("a instância local retornou uma execução inválida")
    result = run.get("result") or {}
    summary = {"status": status, "conta": run["account"]["name"], "agente": run["agent"], "reutilizada": reused}
    if run.get("delivery_status"):
        summary["entrega"] = run["delivery_status"]
    validation = result.get("worker_engine_validation")
    if isinstance(validation, dict):
        summary["validacao_engine"] = {
            "estado": validation.get("status"),
            "verificado": sorted((validation.get("evidence") or {}).keys()),
            "pendente": validation.get("missing", []),
        }
    if isinstance(handoff, str) and handoff:
        summary["cliente_oficial"] = handoff
    if status in ("running", "cancellation_pending"):
        summary["mensagem"] = "Consulte com --result, usando os mesmos argumentos do pedido."
    else:
        summary["resultado"] = result.get("error_kind") or result.get("code")
        if summary["resultado"] in ("windows_dialog_required", "windows_elevation_required",
                                     "windows_firewall_preparation_required", "app_server_human_input_required",
                                     "unreal_live_coding_active", "unreal_editor_dialog_required"):
            summary["mensagem"] = ("Resolva o impedimento registrado e retome a execução a partir do checkpoint. "
                                   "A execução anterior permanece no histórico.")
        reply = _json_request(port, "GET", f"{base}/agent-runs/{rid}/reply").get("reply")
        if isinstance(reply, str) and reply:
            summary["resposta"] = reply
        elif status == "completed" and "cliente_oficial" not in summary:
            summary["mensagem"] = "A resposta em texto está indisponível nesta instância. O resultado permanece no histórico."
    return summary, int(status in ("failed", "cancelled"))


def _submit_options(port, base, account, capabilities, body, specs):
    options = {}
    if account["agent"] == "codex" and body["mode"] == "edit" and capabilities.get("engine") == "unreal":
        agents = capabilities.get("agents") or []
        if any(isinstance(agent, dict) and agent.get("id") == "codex" and agent.get("billing") == "subscription"
               for agent in agents):
            options["transport"] = "app_server"
    if specs:
        git = _json_request(port, "GET", base + "/context").get("git")
        head = git.get("head") if isinstance(git, dict) else None
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
            raise ValueError("use um projeto vinculado a um commit Git para fixar a revisão da especificação")
        options["specs"] = [{"path": path, "revision": head} for path in specs]
    return options


def perform(root, port, folder, name, body, *, label, specs, submit, confirm_service):
    # This client only reads project links and Task references. The service is
    # the writer and must keep owning the local store when an operation is sent.
    if not root.is_dir():
        raise ValueError("o armazenamento da instância ativa está indisponível")
    label = label.strip()
    if len(label) > 80 or "\x00" in label:
        raise ValueError("o rótulo aceita até 80 caracteres")
    specs = sorted(specs, key=str.casefold)
    storage = Storage(root)
    pid = _linked_project(storage, folder)
    base = f"/api/projects/{pid}"
    capabilities = _json_request(port, "GET", base + "/capabilities")
    selected = _account(capabilities, name)
    tasks = _task_keys(storage, pid)
    request_id = _request_id(body, label, selected["id"], specs) if selected is not None else None
    task = tasks.get(request_id)
    previous = None
    if task is not None:
        previous = _last_run(_runs(port, base), task)
    elif selected is None and any(key.startswith("lia-cli-") for key in tasks):
        previous = _historical_run(tasks, _runs(port, base), body, label, name, specs)
    if previous is not None:
        _check_account(previous, selected, name)
        return _result(port, base, previous, reused=True)
    if not submit:
        if task is None:
            raise ValueError("nenhum pedido correspondente neste projeto; confira a conta, o objetivo, o escopo e o rótulo")
        mid, tid = task
        module = next(item for item in planning.get_modules(storage, pid) if item["id"] == mid)
        request = next(item["operational_request"] for item in module["tasks"] if item["id"] == tid)
        if request.get("last_blocker"):
            return {"status": "blocked", "blocker": request["last_blocker"], "quando": request["blocked_at"]}, 1
        return {"status": "pending", "mensagem": "O pedido ainda não iniciou. Repita --delegate com os mesmos argumentos para tentar de novo."}, 0
    if selected is None or selected.get("enabled") is not True:
        raise ValueError("a conta informada não está cadastrada e habilitada; confira o nome em Contas e agentes")
    options = _submit_options(port, base, selected, capabilities, body, specs)
    confirm_service()
    proposal = {**body, **options, "request_id": request_id, "agent": selected["agent"], "account_id": selected["id"],
                "unattended": True}
    response = _json_request(port, "POST", base + "/delegate", proposal)
    rid = response.get("run_id")
    if not isinstance(rid, str) or not validation_sessions.ID.fullmatch(rid):
        raise ValueError("a instância local não confirmou a execução iniciada")
    result = _json_request(port, "GET", f"{base}/agent-runs/{rid}")
    if result.get("id") != rid:
        raise ValueError("a instância local retornou uma execução diferente do pedido")
    _check_account(result, selected, name)
    return _result(port, base, result, reused=response.get("reused") is True, handoff=response.get("handoff"))
