"""Árvore do host e evidência de abandono. Nenhum estado paralelo à fila."""
from __future__ import annotations

import datetime as dt
import os
import time

from . import policy
from .windows_processes import Windows

TICKS = 10_000_000
EPOCH = dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
SHELLS = {"cmd", "bash", "sh", "powershell", "pwsh"}
AGENTS = {"claude", "codex"}
WORKLOADS = AGENTS | SHELLS | {"python", "python3", "pythonw", "node", "grep", "rg"}


def _tree(rows):
    children = {pid: [] for pid in rows}
    parents = {}
    for pid, row in rows.items():
        parent = rows.get(row["ppid"])
        if (parent and parent["pid"] != pid and parent["pid"] > 0
                and 0 < parent["birth"] <= row["birth"]):
            parents[pid] = parent["pid"]
            children[parent["pid"]].append(pid)
    return parents, children


def _roots(queue):
    """Um registro sem nascimento nunca transfere propriedade a um PID reutilizado."""
    roots = {}
    if queue is None:
        return roots

    def add(ref, role, task, lease):
        if not isinstance(ref, dict):
            return
        key = ref.get("pid"), ref.get("birth")
        if all(type(n) is int and n > 0 for n in key):
            roots.setdefault(key, []).append(dict(role=role, task=task, lease=lease))

    for name, task in queue.tasks.items():
        attempt = task.get("attempt") or {}
        running = task["state"] == "running"
        if running:
            add(attempt.get("owner"), "coordenacao", name, "running")
        add(attempt.get("child"), "gate", name, "running" if running else None)
        add(dict(pid=attempt.get("runner_pid"), birth=attempt.get("runner_birth")),
            "agente", name, "running" if running else None)
    for key in ("gate_lease", "plan_lease"):
        lease = queue.data.get(key) or {}
        add(lease.get("owner"), "coordenacao", lease.get("task"), key)
        add(lease.get("child"), "gate" if key == "gate_lease" else "worker", lease.get("task"), key)
    return roots


def verdict(row, rules):
    if row["owner"] != "coordenacao":
        return "protegido"
    if row["leases"]:
        return "lease_ativo"
    if not row["pinned"] or not row["command_sha256"]:
        return "sem_vinculo_direto"
    if row["children"] or row["pid"] == os.getpid():
        return "em_uso"
    if not (row["parent_dead"] or row["completed"]):
        return "sem_desligamento"
    if not row["no_progress"]:
        return "progresso_ou_amostra_incompleta"
    sustained = (len(row["cpu_samples"]) >= 2
                 and min(row["cpu_samples"]) >= rules.get("cpu_percent", 80))
    if sustained or row["age_seconds"] > rules.get("max_age_seconds", 3600):
        return "candidato"
    return "sem_pressao_ou_idade"


def _metrics(row, frames, trees):
    pid = row["pid"]
    samples = []
    unchanged = True
    for i, ((start, first), (end, last)) in enumerate(zip(frames, frames[1:])):
        a, b = first.get(pid), last.get(pid)
        if (not a or not b or a["birth"] != row["birth"] or b["birth"] != row["birth"]
                or end <= start or b["cpu_ticks"] < a["cpu_ticks"]):
            return [], False
        samples.append((b["cpu_ticks"] - a["cpu_ticks"]) * 100 / TICKS / (end - start))
        unchanged &= (a["io_bytes"] == b["io_bytes"] and a["ppid"] == b["ppid"]
                      and trees[i][1][pid] == trees[i + 1][1][pid])
    return samples, unchanged and len(samples) >= 2


def inventory(frames, source, now, *, queue=None, config=None, pid=None):
    """As três coletas são completas. A ausência em uma consulta parcial não prova morte."""
    rules = policy.process_rules((config or {}).get("processes", {}))
    tasks = queue.tasks if queue else {}
    roots = _roots(queue)
    trees = [_tree(frame) for _, frame in frames]
    parents, children = trees[-1]
    rows = frames[-1][1]
    duration = frames[-1][0] - frames[0][0]
    commands, pinned, active_sessions = {}, set(), set()
    for item in rules.get("bindings", []):
        until = policy._timestamp(item.get("lease_until"))
        if until and until > now:
            active_sessions.add(item["session"])
        key = item["pid"], item["birth"]
        target = rows.get(key[0])
        if (not target or target["birth"] != key[1] or target["system"] or target["foreign"]
                or target["image"].removesuffix(".exe") not in WORKLOADS):
            continue
        try:
            command = source.command(target)
        except OSError:
            continue
        if command[0] != item["command_sha256"]:
            continue
        pinned.add(key)
        commands[key] = command
        roots.setdefault(key, []).insert(0, item)

    result = []
    for n, raw in sorted(rows.items()):
        if not n:  # System Idle Process não é consumo de CPU.
            continue
        birth, image, parent = raw["birth"], raw["image"], raw["ppid"]
        exe = image.removesuffix(".exe")
        chain, links = [], []
        cursor = n
        while True:
            node = rows[cursor]
            if not node["system"] and not node["foreign"]:
                links.extend(roots.get((cursor, node["birth"]), []))
            if cursor not in parents:
                break
            cursor = parents[cursor]
            if cursor == n or cursor in chain:
                raise ValueError("ciclo na árvore do host")
            chain.append(cursor)
        owner = "sistema" if raw["system"] else "usuario"
        identity = n, birth
        role = None
        if links and not raw["system"] and not raw["foreign"] and exe in WORKLOADS:
            owner = "coordenacao"
            role = (links[0]["role"] if identity in roots else
                    "shell" if exe in SHELLS else "agente" if exe in AGENTS else "worker")
        # Só consultar argumentos para um alvo solicitado ou um vínculo operacional.
        selected = n == pid and owner == "usuario" and not raw["foreign"] and exe in WORKLOADS
        if (owner == "coordenacao" or selected) and identity not in commands:
            try:
                commands[identity] = source.command(raw)
            except OSError:
                pass
        digest, dash = commands.get(identity, (None, False))
        stdin = dash and exe.startswith("python")
        leases = {r["lease"] for r in links if r.get("lease")}
        sessions = {r["session"] for r in links if r.get("session")}
        if active_sessions & sessions:
            leases.add("sessao")
        names = {r["task"] for r in links if r.get("task")}
        if any(tasks.get(k, {}).get("state") == "running" for k in names):
            leases.add("running")
        if queue:
            for kind in ("gate_lease", "plan_lease"):
                lease = queue.data.get(kind)
                if lease is not None and (not names or lease.get("task") in names or not lease.get("task")):
                    leases.add(kind)
        if len(sessions) > 1 or len(names) > 1 or names - tasks.keys():
            leases.add("vinculo_incerto")
        name = next(iter(names)) if len(names) == 1 else None
        agent = next((r["agent"] for r in links if r.get("agent")), None)
        completed = (any(r.get("agent") == agent and r.get("agent_done") is True for r in links)
                     or tasks.get(name, {}).get("state") in
                     {"succeeded", "failed", "cancelled", "timeout", "skipped"})
        rates, unchanged = _metrics(raw, frames, trees)
        created = EPOCH + dt.timedelta(microseconds=birth // 10) if birth > 0 else None
        age = (now - created).total_seconds() if created else None
        dead = parent > 0 and parent != n and (
            parent not in rows or rows[parent]["birth"] > birth)
        row = dict(pid=n, ppid=parent, ancestors=chain, children=sorted(children[n]),
                   birth=birth, created_at=created.isoformat() if created else None, age_seconds=age,
                   image=image, command=(image + (" -" if stdin else " […]")) if digest else None,
                   command_sha256=digest, stdin=stdin, ram_bytes=raw["ram_bytes"], io_bytes=raw["io_bytes"],
                   cpu_seconds=raw["cpu_ticks"] / TICKS, cpu_samples=[round(r, 2) for r in rates],
                   cpu_percent=round(sum(rates) / len(rates), 2) if rates else None,
                   idle_seconds=round(duration, 3) if unchanged and not any(rates) else 0,
                   owner=owner, role=role, pinned=identity in pinned, task=name,
                   session=next((r["session"] for r in links if r.get("session")), None),
                   agent=agent,
                   leases=sorted(leases), parent_dead=dead, completed=completed,
                   no_progress=unchanged and birth > 0 and age >= 0)
        row["verdict"] = verdict(dict(row, cpu_samples=rates), rules)  # decisão sem arredondar
        # Triagem só na política de processos. Uma pista de atividade sem vínculo
        # jamais confere propriedade nem autoridade de encerramento.
        row["unverified_activity"] = (
            "processes" in (config or {}) and owner == "usuario" and not raw["foreign"]
            and n != os.getpid() and exe in WORKLOADS and dead and row["no_progress"]
            and (age > rules.get("max_age_seconds", 3600)
                 or min(rates) >= rules.get("cpu_percent", 80)))
        result.append(row)
    return {"observed_at": now.isoformat(), "sample_seconds": round(duration, 3), "rows": result}


def observe(*, queue=None, config=None, source=None, pid=None):
    if source is None:
        if os.name != "nt":
            raise OSError("inventário exige Windows")
        source = Windows()
    frames = []
    for i in range(3):
        if i:
            time.sleep(.26)
        rows = source.snapshot()
        frames.append((time.monotonic(), rows))
    return inventory(frames, source, dt.datetime.now(dt.timezone.utc), queue=queue, config=config, pid=pid)


def consumers(rows):
    groups = {}
    for row in rows:
        family = row["image"].removesuffix(".exe")
        if family.startswith("python"):
            family = "python"
        elif family not in AGENTS | {"node", "electron"}:
            family = "outros"
        for group in (row["owner"], family):
            groups.setdefault(group, []).append({key: row[key] for key in
                                                 ("pid", "image", "owner", "ram_bytes", "cpu_percent")})
    return {key: {field: sorted((r for r in group if r[field] is not None),
                                key=lambda r: -r[field])[:3] for field in ("ram_bytes", "cpu_percent")}
            for key, group in groups.items()}
