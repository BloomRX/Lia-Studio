"""Adaptador opt-in para AletheFila 68ab9d7, sem importar a Skill no boot do Studio."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import os
from pathlib import Path
import sys

from . import history, ledger, planning, policy, resources

QUEUE_SHA = "e80cca07208b2b4ca16080e0a955075029fc02363b8b72d9e24d66ece9571b1b"
RUNNER_SHA = "0e9ec62fec92df6f243fd36289a1ac773cf98d80c64c3004432ece3b7a776e05"


def load(script):
    script = script.resolve(strict=True)
    runner = script.parents[2] / ".agents/skills/alethe/scripts/orchestrate.py"
    if (hashlib.sha256(script.read_bytes()).hexdigest() != QUEUE_SHA
            or hashlib.sha256(runner.read_bytes()).hexdigest() != RUNNER_SHA):
        raise ValueError("distribuição Alethe incompatível")
    spec = importlib.util.spec_from_file_location("alethe_queue", script)
    api = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(api)
    finally:
        sys.dont_write_bytecode = previous
    return api


def _forbid(*args, **kwargs):
    raise PermissionError("lançamento de planos desligado")


def _clock():
    return dt.datetime.now(dt.UTC)


def _gate_queue(api, directory, revalidate):
    class LocalQueue(api.Queue):
        def reconcile(self, task, probe):
            # Planos ativos pertencem ao supervisor original. A reconciliação deles
            # leria sessões privadas para completar os recibos.
            return

        dispatch = staticmethod(_forbid)

        def approved_gate(self, task, allowlist, *, migrate=False):
            gate = super().approved_gate(task, allowlist, migrate=False)
            if gate is not None and revalidate(self, task, gate):
                return gate
            return None

        def event(self, task, kind, **details):
            if kind == "dispatch":
                details.update(coord_key=self.request_key, coord_account=self.account)
            super().event(task, kind, **details)

    return LocalQueue(directory)


def _tick(api, directory, path, allowlist, sample, clock):
    """O chamador possui queue_lock. No máximo uma reserva pesada por passe."""
    start = clock()
    config = policy.read_policy(path)
    limits = resources.Limits(**config.get("limits", {}))
    last = ledger.latest(directory)

    def revalidate(queue, task, gate):
        # Alethe chama novamente depois de preparar o checkout e obter o lock.
        current = policy.read_policy(path)
        if current != config or task.get("authorized") is not True:
            waiting[task["id"]] = "politica_alterada"
            return False
        if queue.account:
            mapping = planning.account_map(api, queue, current)
            if mapping != initial_labels:
                waiting[task["id"]] = "mapa_alterado"
                return False
            account, reason = policy.select(api, queue, current, mapping, clock(), set(),
                                            [queue.account], api.COSTS["small"])
            if account is None:
                waiting[task["id"]] = reason
                return False
        memory = max(api.COSTS["small"].memory_mib, gate["min_memory_mib"])
        projection["resources"] = sample(directory)
        projection["decision"] = resources.decision(projection["resources"], limits, memory)
        if projection["decision"] == "segurar":
            waiting[task["id"]] = "recursos"
            return False
        return True

    queue = _gate_queue(api, directory, revalidate)
    before = history.summarize(queue.tasks)["totals"]
    # Na versão fixada, gates_only sem allowlist faz só a reconciliação.
    queue.tick(launch=_forbid, gates_only=True)
    snapshot = sample(directory)
    initial_labels = planning.account_map(api, queue, config)
    projection = planning.plan(api, queue, config, allowlist, snapshot, clock(), labels=initial_labels)
    waiting = dict(projection["waiting"])
    dispatched = []
    for name, account in projection["dispatch"].items():
        task = queue.tasks[name]
        queue.request_key = planning.key(name, config.get("tasks", {}))
        queue.account = account
        queue.remember_heavy_lock(allowlist)
        attempts = task["attempts"]
        queue.dispatch_gate(task, allowlist)
        if task["attempts"] > attempts:
            dispatched.append(name)
        else:
            waiting.setdefault(name, "gate_adiado")
    for name, task in queue.tasks.items():
        if task["state"] == "running":
            waiting[name] = "em_execucao"
    after = history.summarize(queue.tasks)["totals"]
    return ledger.record(directory, last, start, clock(), projection, before, after, dispatched, waiting)


def execute(api, directory, command, *, path=None, allowlist=None, apply=False,
            sample=resources.sample, clock=_clock):
    directory = Path(directory).resolve(strict=True)
    if not (directory / ".queue.lock").is_file():
        raise ValueError("inicialize a fila com a CLI do Alethe")
    if apply and command == "admit":
        if os.name != "nt" or os.environ.get(api.alethe.WORKER_ENV_FLAG):
            raise PermissionError("admissão requer operador Windows fora de worker")
        if not path or not allowlist:
            raise ValueError("informe política e allowlist")
        api.gate_allowlist_path(directory, allowlist)
    with api.queue_lock(directory, timeout=10):
        if apply and command == "admit":
            return _tick(api, directory, path, allowlist, sample, clock)
        if command == "ledger":
            return ledger.latest(directory)
        queue = api.Queue(directory, read_only=True)
        if command == "report":
            return {**history.summarize(queue.tasks), "ledger": ledger.latest(directory)}
        config = policy.read_policy(path) if path else {}
        if command == "digest":
            cursor = directory / "coord-digest.json"
            previous = api.read_record(cursor) if cursor.exists() else []
            rules = config.get("tasks", {})

            def gate_conflict(task):
                rule = rules.get(task["id"], {})
                return allowlist and planning.local_gate(api, directory, task, rule, allowlist) is None

            delta, current = history.digest(queue.tasks, rules, previous, gate_conflict=gate_conflict)
            if apply and current != previous:
                api.alethe.atomic_write_json(cursor, current)
            return delta
        if command not in ("plan", "admit"):
            raise ValueError("operação inválida")
        return {"dry_run": True, **planning.plan(api, queue, config, allowlist, sample(directory), clock())}
