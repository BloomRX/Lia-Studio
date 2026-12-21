"""Recibos persistidos pelo Alethe. Não reabre sessões, planos, logs nem perfis."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math

from .. import agent_budget
from . import planning, policy


def number(value):
    if type(value) in (int, float) and 0 <= value < math.inf:
        return value
    return None


def remaining(windows):
    """Somente percentuais publicados. A leitura posterior pode incluir consumo externo."""
    result = {}
    if isinstance(windows, dict):
        for key in ("5h", "week"):
            value = windows.get(key)
            left = number(value.get("remaining_percent")) if isinstance(value, dict) else None
            if left is not None and left <= 100:
                result[key] = left
    return result or None


def summarize(tasks):
    attempts, observations, intervals = [], [], []
    usage, by_account = Counter(), Counter()
    for name, task in tasks.items():
        if not policy.ID.fullmatch(name) or task["state"] not in planning.STATES:
            raise ValueError("identidade inválida")
        accounts = {}
        open_attempt = False
        for event in task["history"]:
            attempt = event.get("attempt_id")
            if event["event"] == "dispatch":
                open_attempt = True
                started = policy._timestamp(event.get("at"))
                accounts[attempt] = event.get("coord_account")
            result = event.get("result")
            if (result is None and open_attempt
                    and event["event"] in planning.FAILED | {"succeeded", "interrupted"}):
                result = event["event"]  # v1 anterior ao campo result
            if result not in planning.STATES | {"quota"}:
                continue
            ended = policy._timestamp(event.get("at"))
            if open_attempt and started and ended and ended >= started:
                intervals.append((started, ended))
            open_attempt = False
            labels = set()
            recorded = []
            receipts = event.get("worker_receipts") or []
            for receipt in receipts:
                label = receipt.get("profile")
                if label in policy.LABELS:
                    labels.add(label)
                value = receipt.get("tokens")
                tokens = value if type(value) is int and value >= 0 else None
                observations.append({"result": {"observation": {
                    "counted_tokens": tokens, "tokens_complete": tokens is not None}}})
                if tokens is not None:
                    recorded.append(tokens)
                    if label in policy.LABELS:
                        by_account[label] += tokens
            if not receipts and task.get("kind") != "gate":
                observations.append({})  # tentativa legada sem recibo
            if accounts.get(attempt) in policy.LABELS:
                labels.add(accounts[attempt])
            usage.update(labels)
            code = event.get("exit_code")
            attempts.append({"id": name, "result": result, "accounts": sorted(labels),
                             "exit_code": code if type(code) is int else None,
                             "quota_before": remaining(event.get("quota_before")),
                             "quota_after": remaining(event.get("quota_after")),
                             "seconds": number(event.get("duration_seconds")),
                             "tokens": sum(recorded) if recorded else None})
    # Lacunas na união de intervalos com início e fim conhecidos, sem somar
    # duas vezes tentativas sobrepostas nem extrapolar antes ou após a amostra.
    frontier, gaps = None, 0
    for start, finish in sorted(intervals):
        if frontier and start > frontier:
            gaps += (start - frontier).total_seconds()
        frontier = max(frontier or finish, finish)
    totals = agent_budget.totals(observations)
    coverage = sum(bool(item.get("result", {}).get("observation", {}).get("tokens_complete"))
                   for item in observations)
    return {"tasks": {k: t["state"] for k, t in tasks.items()}, "attempts": attempts,
            "totals": {"attempts": len(attempts), "accounts": dict(usage),
                       "tokens_by_account": dict(by_account),
                       "states": dict(Counter(t["state"] for t in tasks.values())),
                       "timed_attempts": len(intervals),
                       "history_idle_seconds": gaps if len(intervals) >= 2 else None,
                       "failures": sum(row["result"] in planning.FAILED for row in attempts),
                       "tokens": totals["reported_tokens"] if coverage else None,
                       "measured": coverage, "receipts_expected": len(observations),
                       "complete": bool(observations) and totals["reported_complete"]}}


def markdown(report):
    def show(value):
        return "—" if value is None else str(value)

    totals = report["totals"]
    lines = ["# Coordenação local", "",
             f"Falhas {totals['failures']} · Tokens observados {show(totals['tokens'])} "
             f"({totals['measured']}/{totals['receipts_expected']})", "",
             "| Tarefa | Estado | Resultado | Conta | Saída | Segundos | Tokens |",
             "|---|---|---|---|---:|---:|---:|"]
    seen = set()
    for row in report["attempts"]:
        name = row["id"]
        seen.add(name)
        lines.append(f"| {name} | {report['tasks'][name]} | {row['result']} | "
                     f"{', '.join(row['accounts']) or '—'} | {show(row['exit_code'])} | "
                     f"{show(row['seconds'])} | {show(row['tokens'])} |")
    for name, state in report["tasks"].items():
        if name not in seen:
            lines.append(f"| {name} | {state} | — | — | — | — | — |")
    if row := report["ledger"]:
        sample = row["resources"]
        lines.extend(["", "## Última medição local", "",
                      f"RAM livre {show(sample['ram_mib'])} MiB · Commit disponível {show(sample['commit_mib'])} MiB · "
                      f"Disco livre {show(sample['disk_mib'])} MiB · CPU {show(sample['cpu_percent'])}% · "
                      f"Processos {show(sample['processes'])}", "",
                      f"Decisões locais {row['after']['calls_avoided']} · "
                      f"Espera acumulada {row['idle_seconds']:.2f} s"])
    return "\n".join(lines)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def digest(tasks, rules, previous, *, gate_conflict=None, projection=None):
    available, _, conflicts = planning.graph(tasks, rules)
    if gate_conflict:
        for name in available:
            if tasks[name].get("kind") == "gate" and gate_conflict(tasks[name]):
                conflicts[name] = "gate_sem_aprovacao_valida"
    if projection:
        conflicts.update(projection["conflicts"])
    current = [{"id": k, "kind": "conflito", "code": v} for k, v in conflicts.items()]
    for name, task in tasks.items():
        state = task["state"]
        signal = None
        if state in planning.FAILED or state == "interrupted" and task["attempts"] >= task["max_attempts"]:
            signal = "falha"
        elif state in planning.PENDING and (task.get("manual_block") is True
                                            or task.get("authorized") is not True):
            signal = "bloqueio_humano"
        elif state == "succeeded" and rules.get(name, {}).get("review"):
            signal = "revisao_pronta"
        elif state == "running" and task.get("reason"):
            signal = "conflito"
        if signal:
            item = {"id": name, "kind": signal, "attempt": task["attempts"]}
            if signal == "bloqueio_humano":
                item["code"] = "manual" if task.get("manual_block") else "sem_autorizacao"
            if signal == "falha" and type(task.get("exit_code")) is int:
                item["exit_code"] = task["exit_code"]
            current.append(item)
    if (projection and not projection["dispatch"] and not projection["proposals"]
            and not any(t["state"] == "running" for t in tasks.values())):
        # Uma causa por grupo, sem listar descendentes, bloqueios já explicados ou texto livre.
        causes = Counter(reason for name, reason in projection["waiting"].items()
                         if name not in conflicts and reason not in
                         {"humano", "sem_autorizacao", "revisao", "dependencias", "tentativas_esgotadas"})
        current.extend({"kind": "ociosidade", "code": reason, "count": count}
                       for reason, count in sorted(causes.items()))
    current.sort(key=lambda item: (item.get("id", "~"), item["kind"]))
    known = set(previous)
    delta = [item for item in current if _hash(item) not in known]
    return {"hash": _hash(delta), "items": delta}, [_hash(item) for item in current]
