"""Cada linha confirma um passe. O próprio ledger é o canal local de avisos."""
from __future__ import annotations

import datetime as dt
import json
import os

FILE = "coord-ledger.jsonl"


def latest(directory):
    path = directory / FILE
    if not path.exists():
        return None
    # O custo de um tick não depende do número de ticks ociosos anteriores.
    with path.open("rb") as stream:
        pos = stream.seek(0, os.SEEK_END)
        tail = b""
        while pos:
            count = min(4096, pos)
            pos -= count
            stream.seek(pos)
            tail = stream.read(count) + tail
            if b"\n" in tail[:-1]:
                break
    if not tail:
        return None
    if not tail.endswith(b"\n"):
        raise ValueError("ledger truncado")
    return json.loads(tail.splitlines()[-1])


def record(directory, last, start, end, projections, before, after, dispatched, waiting,
           *, action="admit", details=None):
    prior = last or {}
    elapsed = 0
    if prior.get("idle"):
        elapsed = max(0, (start - dt.datetime.fromisoformat(prior["at"])).total_seconds())
    idle = None
    if (not dispatched and (action == "admit" or not projections.get("dispatch"))
            and not projections.get("proposals")):
        idle = "sem trabalho autorizado: aguardando " + (", ".join(sorted(waiting)) or "novas tarefas")
    if action == "processes":
        idle = prior.get("idle")
    # Uma decisão por tarefa avaliada no passe, ou uma pela fila vazia.
    count = (max(1, len(set(projections["available"]) | set(projections["waiting"])))
             if action in ("admit", "tick") else int(action == "digest" and not details["items"]))
    cumulative = prior.get("after", {}).get("calls_avoided", 0)
    recovered = dict(prior.get("recovered", {"count": 0, "ram_bytes": 0, "idle_seconds": 0}))
    if action == "processes" and details["confirmed"]:
        recovered["count"] += 1
        recovered["ram_bytes"] += details["target"]["ram_bytes"]
        recovered["idle_seconds"] += details["target"]["idle_seconds"]
    row = {"at": end.isoformat(), "started": start.isoformat(), "model_calls": 0,
           "action": action, "details": details,
           "checks": projections.get("checks", []), "recovered": recovered,
           "decisions": count, "dispatched": dispatched, "idle": idle,
           "notification": idle if idle != prior.get("idle") else None,
           "waiting": waiting, "resources": projections["resources"], "decision": projections["decision"],
           "before": {**before, "calls_avoided": cumulative},
           "after": {**after, "calls_avoided": cumulative + count},
           "idle_seconds": prior.get("idle_seconds", 0) + elapsed}
    raw = json.dumps(row, sort_keys=True, allow_nan=False).encode() + b"\n"
    with (directory / FILE).open("ab") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return row


def compare(directory):
    """Amostras fechadas do último baseline até o último passe confirmado."""
    baseline = final = None
    counts = {}
    with (directory / FILE).open("rb") as stream:
        for raw in stream:
            if not raw.endswith(b"\n"):
                raise ValueError("ledger truncado")
            row = json.loads(raw)
            if row.get("action") == "baseline":
                baseline, counts = row, {}
            elif baseline:
                action = row["action"]
                counts[action] = counts.get(action, 0) + 1
            final = row
    if not baseline or final is baseline:
        raise ValueError("faltam baseline e coleta posterior")
    before, after = baseline["after"], final["after"]
    delta = {k: after[k] - before[k] for k in
             ("attempts", "failures", "measured", "receipts_expected", "calls_avoided")}
    delta["tokens"] = ((after["tokens"] or 0) - (before["tokens"] or 0)
                       if delta["measured"] else None)
    for k in ("accounts", "tokens_by_account"):
        delta[k] = {name: value - before[k].get(name, 0) for name, value in after[k].items()}
    delta["idle_seconds"] = final["idle_seconds"] - baseline["idle_seconds"]
    delta["recovered"] = {k: value - baseline.get("recovered", {}).get(k, 0)
                          for k, value in final.get("recovered", {}).items()}
    return {"before": baseline, "after": final, "delta": delta, "queries": counts}
