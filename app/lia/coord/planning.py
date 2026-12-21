"""Projeção pura do grafo e das reservas da fila. Nenhuma segunda fila."""
from __future__ import annotations

import graphlib
import hashlib
from pathlib import Path
import sys

from .. import agent_budget
from . import policy, resources

PENDING = {"queued", "blocked", "interrupted"}
FAILED = {"failed", "timeout", "skipped", "cancelled"}
STATES = PENDING | FAILED | {"running", "succeeded"}


def key(task_id, rules):
    return hashlib.sha256(rules.get(task_id, {}).get("key", task_id).encode()).hexdigest()


def cycles(tasks):
    graph = {k: t["depends_on"] for k, t in tasks.items()}
    found = set()
    while graph:
        try:
            graphlib.TopologicalSorter(graph).prepare()
            break
        except graphlib.CycleError as error:
            for name in error.args[1]:
                graph.pop(name, None)
                found.add(name)
    return found


def graph(tasks, rules):
    for name, task in tasks.items():
        if (not policy.ID.fullmatch(name) or task["id"] != name or task["state"] not in STATES
                or type(task["depends_on"]) is not list
                or any(not policy.ID.fullmatch(d) for d in task["depends_on"])):
            raise ValueError("tarefa inválida")
    issues = {name: "fantasma" for name in rules.keys() - tasks.keys()}
    issues.update({name: "ciclo" for name in cycles(tasks)})
    waiting, available, owners = {}, [], {}
    # A chave é registrada no próprio evento de despacho, antes de iniciar o filho.
    for name, task in tasks.items():
        for event in task["history"]:
            if event["event"] == "dispatch":
                saved = event.get("coord_key", key(name, rules))
                owners[saved] = name
                if saved != key(name, rules):
                    issues[name] = "chave_alterada"
    for name, task in tasks.items():
        rule = rules.get(name, {})
        if rule.get("conflict"):
            issues[name] = "conflito"
        if rule.get("superseded_by"):
            issues[name] = "superada" if rule["superseded_by"] in tasks else "fantasma"
        if task["state"] not in PENDING:
            continue
        deps = task["depends_on"]
        if any(d not in tasks for d in deps):
            issues[name] = "dependencia_fantasma"
        elif any(rules.get(d, {}).get("superseded_by") for d in deps):
            issues[name] = "dependencia_superada"
        if name in issues:
            waiting[name] = issues[name]
        elif task.get("manual_block") is not False:
            waiting[name] = "humano"
        elif task.get("authorized") is not True:
            waiting[name] = "sem_autorizacao"
        elif task["attempts"] >= task["max_attempts"]:
            waiting[name] = "tentativas_esgotadas"
        elif task.get("run_dir") and (task.get("attempt") or {}).get("cleanup") not in (
                "empty", "not_started", "reboot"):
            waiting[name] = issues[name] = "limpeza_incerta"
        elif any(tasks[d]["state"] != "succeeded" or rules.get(d, {}).get("review")
                 or rules.get(d, {}).get("conflict") for d in deps):
            waiting[name] = "dependencias"
        elif key(name, rules) in owners:
            waiting[name] = "duplicada"
            if owners[key(name, rules)] == name:
                issues[name] = "tentativa_sem_resultado"
        else:
            available.append(name)
            owners[key(name, rules)] = name
    return available, waiting, issues


def local_gate(api, directory, task, rule, allowlist, *, issues=None):
    if not allowlist or rule.get("gate") != task.get("gate_id"):
        return None
    try:
        gate = api.gate_definition(directory, allowlist, task["gate_id"])
    except (OSError, ValueError, RuntimeError):
        # O parser original já rejeita a falta de timeout. Só recuperar a causa,
        # sem autorizar, publicar argumentos ou contornar o validador do Alethe.
        try:
            data, _ = api.load_gate_policy(directory, allowlist)
            raw = data["gates"].get(task["gate_id"])
            if issues is not None and isinstance(raw, dict) and (reason := policy.child_issue(raw)):
                issues[task["id"]] = reason
        except (OSError, ValueError, RuntimeError):
            pass
        return None
    if reason := policy.child_issue(gate):
        if issues is not None:
            issues[task["id"]] = reason
        return None
    # Os dois formatos operacionais exigem também o digest explícito na política.
    argv = gate["argv"]
    digest = api.gate_digest(gate)
    if digest != task.get("gate_digest"):
        return None
    if "legacy_digest" in rule:
        if rule["legacy_digest"] != digest or Path(argv[0]).name.lower() != "python.exe":
            return None
        controls = {Path(row["path"]) for row in gate.get("control_hashes", {}).values()}
        if (len(argv) == 4 and argv[1] == "-B" and Path(argv[2]).name == "studio_gate.py"
                and Path(argv[2]) in controls and Path(argv[3]).is_absolute()
                and any(p.name == "verify_alpha.py" for p in controls)):
            return gate
        if (len(argv) == 9 and argv[1:6] == ["-B", "-m", "unittest", "discover", "-s"]
                and argv[7:] == ["-p", "test_queue.py"] and Path(argv[6]) == api.SCRIPT.parent
                and {api.SCRIPT, api.SCRIPT.with_name("test_queue.py")} <= controls):
            return gate
        return None
    interpreter = Path(sys.executable).resolve()
    if interpreter.name.lower() == "pythonw.exe":
        interpreter = interpreter.with_name("python.exe")
    if (Path(argv[0]) != interpreter
            or len(argv) < 4 or argv[1:3] != ["-I", "-B"]
            or not Path(argv[3]).is_absolute() or Path(argv[3]).suffix.lower() != ".py"
            or argv[3] not in gate.get("control_hashes", {})):
        return None
    return gate


def account_map(api, queue, config):
    rules = config.get("tasks", {})
    if not any(t["state"] in PENDING | {"running"} and
               (t.get("kind") != "gate" or "profiles" in rules.get(name, {}))
               for name, t in queue.tasks.items()):
        return {}
    try:
        return policy.accounts(api, queue.directory, config)
    except (OSError, ValueError, RuntimeError, TypeError):
        # Sem mapa confiável ninguém recebe uma conta. Gates sem perfil continuam.
        return {}


def budget_reason(task, rule):
    """Apenas recibos estruturados. Não abrir o plano, prompts ou sessões."""
    budget = {"maxCalls": 1, **rule.get("budget", {})}
    if ("maxEstimatedPromptTokens" in budget or "maxReportedTokens" in budget) and "estimated_prompt_tokens" not in rule:
        return "agent_budget_unknown"
    records = []
    for event in task["history"]:
        for receipt in event.get("worker_receipts") or ():
            tokens = receipt.get("tokens")
            known = type(tokens) is int and tokens >= 0
            records.append({"result": {"observation": {"counted_tokens": tokens if known else None,
                                                       "tokens_complete": known}}})
    if task["attempts"] > len(records):
        if task["attempts"] >= budget["maxCalls"]:
            return "agent_budget_calls"
        records.append({})  # Falta cobertura. Não inferir tokens de tentativas antigas.
    try:
        agent_budget.check(agent_budget.validate(budget), records, rule.get("estimated_prompt_tokens", 0))
    except agent_budget.Blocked as exc:
        return exc.code
    return None


def role_status(api, queue, config, now, busy, decision):
    """Aplica as restrições adicionais da fila aos papéis que usam perfis mapeados."""
    result = {}
    labels = {aid: label for label, aid in config["studio_bindings"].items()}
    for role, value in config["studio_roles"].items():
        entries = []
        for status in value if role == "executors" else [value]:
            reason = status["reason"]
            label = labels.get((status["selection"] or {}).get("account_id"))
            if not reason and label:
                _, reason = policy.select(api, queue, config, config["studio_labels"], now,
                                          busy, [label], api.COSTS["small"])
            if not reason and decision == "segurar":
                reason = "Recursos insuficientes ou sem medição."
            entries.append({**status, "available": reason is None, "reason": reason})
        result[role] = entries if role == "executors" else entries[0]
    return result


def plan(api, queue, config, allowlist, snapshot, now, *, labels=None):
    tasks = queue.tasks
    rules = config.get("tasks", {})
    limits = resources.Limits(**config.get("limits", {}))
    available, waiting, conflicts = graph(tasks, rules)
    active = [t for t in tasks.values() if t["state"] == "running"]
    if labels is None:
        labels = account_map(api, queue, config)
    busy = set()
    # Uma fonte por chamada em produção. Testes puros também aceitam uma leitura fixa.
    read = snapshot if callable(snapshot) else lambda: snapshot
    latest, checks = None, []
    used_slots = 0
    heavy = queue.data.get("gate_lease") is not None or queue.data.get("plan_lease") is not None
    for task in active:
        used_slots += api.COSTS[task.get("cost", "small")].cpu_slots
        heavy |= task["heavy"] or task.get("kind") == "gate"
        if task.get("kind") != "gate":
            name = labels.get(Path(task.get("env", {}).get("CODEX_HOME") or "."))
            busy.update([name] if name else policy.LABELS)
        for event in task["history"]:
            if event.get("coord_account") in policy.LABELS:
                busy.add(event["coord_account"])

    active_accounts = busy.copy()
    dispatch, proposals = {}, {}
    reserved = 0
    # Propostas com runtime desligado não podem ocupar o lugar de um gate local.
    for name in sorted(available, key=lambda k: tasks[k].get("kind") != "gate"):
        task = tasks[name]
        rule = rules.get(name, {})
        cost = api.COSTS[task.get("cost", "small")]
        is_gate = task.get("kind") == "gate"
        candidates = rule.get("profiles")
        if is_gate:
            gate = local_gate(api, queue.directory, task, rule, allowlist, issues=conflicts)
            if gate is None:
                waiting[name] = conflicts.setdefault(name, "gate_sem_aprovacao_valida")
                continue
            memory = max(cost.memory_mib, gate["min_memory_mib"])
            if queue.data.get("heavy_lock", gate["heavy_lock"]) != gate["heavy_lock"]:
                waiting[name] = conflicts[name] = "lock_divergente"
                continue
        else:
            homes = task.get("codex_homes", [task.get("env", {}).get("CODEX_HOME")])
            candidates = [labels[Path(p)] for p in homes if p and Path(p) in labels
                          and labels[Path(p)] in rule.get("profiles", policy.LABELS)]
            if "studio_executors" in config:
                reason = budget_reason(task, rule)
                candidates = [label for label in candidates if label in config["studio_executors"]]
                if reason or not candidates:
                    waiting[name] = reason or "executor_indisponivel"
                    continue
            memory = cost.memory_mib
        account = None
        if candidates is not None:
            account, reason = policy.select(api, queue, config, labels, now, busy, candidates, cost)
            if reason:
                waiting[name] = reason
                continue
        latest = read()
        headroom = is_gate and api.gate_headroom(gate, queue.directory)
        pressure = resources.decision(latest, limits, reserved + memory)
        slots = max(api.COSTS["large"].cpu_slots, (latest.get("cores") or 1) // 2) - used_slots
        if headroom:
            waiting[name] = "slot_pesado" if Path(gate["heavy_lock"]).exists() else "recursos"
        elif (pressure == "segurar" or cost.cpu_slots > slots
              or pressure == "reduzir" and (dispatch or proposals)):
            waiting[name] = "recursos"
        elif heavy and (is_gate or task["heavy"]):
            waiting[name] = "slot_pesado"
        checks.append(resources.check(name, latest, "segurar" if name in waiting else pressure))
        if name in waiting:
            continue
        if is_gate:
            dispatch[name] = account
        else:
            proposals[name] = account
            waiting[name] = "runtime_desligado"
        if account:
            busy.add(account)
        reserved += memory
        used_slots += cost.cpu_slots
        heavy |= task["heavy"] or is_gate
    for name, rule in rules.items():
        if rule.get("review") and tasks.get(name, {}).get("state") == "succeeded":
            waiting[name] = "revisao"
    if latest is None:
        latest = read()
    decision = resources.decision(latest, limits)
    if not dispatch and not proposals and "recursos" in waiting.values():
        decision = "segurar"
    profiles = {}
    if "studio_roles" in config:
        profiles = {"accounts_sha256": config["accounts_sha256"], "contract_sha256": config["contract_sha256"],
                    "roles": role_status(api, queue, config, now, active_accounts, decision),
                    "executors": {name: config["studio_executors"][label] for name, label in proposals.items()}}
    return {**profiles, "available": available, "waiting": waiting, "conflicts": conflicts,
            "dispatch": dispatch, "proposals": proposals, "resources": latest, "checks": checks,
            "decision": decision}
