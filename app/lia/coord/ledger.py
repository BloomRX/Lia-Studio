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


def record(directory, last, start, end, projections, before, after, dispatched, waiting):
    prior = last or {}
    elapsed = 0
    if prior.get("idle"):
        elapsed = max(0, (start - dt.datetime.fromisoformat(prior["at"])).total_seconds())
    idle = None
    if not dispatched:
        idle = "sem trabalho autorizado: aguardando " + (", ".join(sorted(waiting)) or "novas tarefas")
    # Uma decisão por tarefa avaliada no passe, ou uma pela fila vazia.
    count = max(1, len(set(projections["available"]) | set(projections["waiting"])))
    cumulative = prior.get("after", {}).get("calls_avoided", 0)
    row = {"at": end.isoformat(), "started": start.isoformat(), "model_calls": 0,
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
