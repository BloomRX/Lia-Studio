"""Adaptador opt-in para AletheFila 68ab9d7, sem importar a Skill no boot do Studio."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import os
from pathlib import Path
import sys

from . import accounts, dispatcher, history, ledger, planning, policy, processes, resources, telemetry

QUEUE_HASHES = frozenset({
    "e80cca07208b2b4ca16080e0a955075029fc02363b8b72d9e24d66ece9571b1b",  # 0141d09e
    "6a37840d5afc3e1b0b9550f29626306f33f4ac94a7479e80fce0074a1e98bd3b",  # 4814be77
})
RUNNER_SHA = "0e9ec62fec92df6f243fd36289a1ac773cf98d80c64c3004432ece3b7a776e05"
WORKER_ENV = "ALETHE_ORCHESTRATE_WORKER"


# Exact LF bytes of the reviewed pilot ZIP. No combinations across releases.
CONDUCTOR_BUILD = (
    "499585680e545680d1f064ff422e8398f1753f4104c6f8f7cea919fc1254add0",
    "97f6080a2b0e6dfc0263f8050ac0ff9a59c95f678fc3090961b4fec42a5039cd",
    "59b797b12c4c3570f396d8eaa90f7ff9349160e922bcc87552ecc6c4709f1885",
)

PREVIOUS_CONDUCTOR_BUILD = (
    "e43b262653328d307c98c2cc773b920c9dc8a5294334c5605fb8e0534e873f1b",
    "68f9c66c288e55b9bf2b282de2184e20816a16a695f7a6a51ecef10633451d79",
    "6d30f54afd0bc0fb74ce4db1d4309f498e93245c60caa577f65e52ab9cc9d663",
)


def load(script):
    script = script.resolve(strict=True)
    runner = script.parents[2] / ".agents/skills/alethe/scripts/orchestrate.py"
    queue_hash = hashlib.sha256(script.read_bytes()).hexdigest()
    pilot = next((pins for pins in (CONDUCTOR_BUILD, PREVIOUS_CONDUCTOR_BUILD)
                  if queue_hash == pins[0]), None)
    if pilot:
        module = script.with_name("conductor.py")
        if (not module.is_file() or not runner.is_file()
                or hashlib.sha256(runner.read_bytes()).hexdigest() != pilot[1]
                or hashlib.sha256(module.read_bytes()).hexdigest() != pilot[2]):
            raise ValueError("distribuição Conductor incompatível")
    elif queue_hash not in QUEUE_HASHES or hashlib.sha256(runner.read_bytes()).hexdigest() != RUNNER_SHA:
        raise ValueError("distribuição Alethe incompatível")
    spec = importlib.util.spec_from_file_location("alethe_queue", script)
    api = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(api)
        if pilot:
            verified = api.conductor()
            api.conductor = lambda: verified
        if api.alethe.WORKER_ENV_FLAG != WORKER_ENV:
            raise ValueError("contrato de worker incompatível")
    finally:
        sys.dont_write_bytecode = previous
    return api


def _forbid(*args, **kwargs):
    raise PermissionError("lançamento de planos desligado")


def is_worker():
    return bool(os.environ.get(WORKER_ENV))


def _clock():
    return dt.datetime.now(dt.timezone.utc)


def _gate_queue(api, directory, revalidate):
    class LocalQueue(api.Queue):
        def reconcile(self, task, probe):
            # Planos ativos pertencem ao supervisor original. A reconciliação deles
            # leria sessões privadas para completar os recibos.
            return

        dispatch = staticmethod(_forbid)

        def approved_gate(self, task, allowlist, *, migrate=False):
            gate = super().approved_gate(task, allowlist, migrate=False)
            if gate is not None and not policy.child_issue(gate) and revalidate(self, task, gate):
                return gate
            return None

        def event(self, task, kind, **details):
            if kind == "dispatch":
                details.update(coord_key=self.request_key, coord_account=self.account)
            super().event(task, kind, **details)

    return LocalQueue(directory)


def _tick(api, directory, path, allowlist, sample, clock, *, reconcile_only=False, process_source=None):
    """O chamador possui queue_lock. No máximo uma reserva pesada por passe."""
    start = clock()
    if not reconcile_only:
        dispatcher.guard(api, directory, path, allowlist)
    config = policy.read_policy(path)
    if accounts.adopted(directory):
        accounts.verify(directory, config, start)
    limits = resources.Limits(**config.get("limits", {}))
    last = ledger.latest(directory)

    def revalidate(queue, task, gate):
        # Alethe chama novamente depois de preparar o checkout e obter o lock.
        dispatcher.guard(api, directory, path, allowlist)
        current = policy.read_policy(path)
        current = telemetry.attach(api, queue, current, clock())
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
        projection["resources"] = read()
        projection["decision"] = resources.decision(projection["resources"], limits, memory)
        projection["checks"].append(resources.check(task["id"], projection["resources"], projection["decision"]))
        if projection["decision"] == "segurar":
            waiting[task["id"]] = "recursos"
            return False
        return True

    queue = _gate_queue(api, directory, revalidate)
    before = history.summarize(queue.tasks)["totals"]
    # Na versão fixada, gates_only sem allowlist faz só a reconciliação.
    queue.tick(launch=_forbid, gates_only=True)
    config = telemetry.attach(api, queue, config, start)
    read = telemetry.reader(queue, config, sample, source=process_source)
    initial_labels = planning.account_map(api, queue, config)
    projection = planning.plan(api, queue, config, allowlist, read, clock(), labels=initial_labels)
    waiting = dict(projection["waiting"])
    dispatched = []
    for name, account in (() if reconcile_only else projection["dispatch"].items()):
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
    return ledger.record(directory, last, start, clock(), projection, before, after, dispatched, waiting,
                         action="tick" if reconcile_only else "admit")


def _process_pass(queue, config, path, pid, apply, sample, clock, source):
    start = clock()
    view = {}
    if source is None:
        if os.name != "nt":
            raise PermissionError("inventário exige Windows")
        source = processes.Windows()
    read = telemetry.reader(queue, config, sample, source=source, inventory=view, pid=pid)
    current = read()
    alert = telemetry.divergence(queue.tasks, view)
    if not apply:
        return {"dry_run": True, "resources": current, "divergence": alert, **view}
    if (is_worker() or os.name != "nt" or not path or type(pid) is not int
            or config.get("processes", {}).get("allow_terminate") is not True):
        raise PermissionError("encerramento sem autorização explícita")
    last = ledger.latest(queue.directory)
    totals = history.summarize(queue.tasks)["totals"]

    def candidate():
        target = next((r for r in view["rows"] if r["pid"] == pid), None)
        if not target or target["verdict"] != "candidato" or target["owner"] != "coordenacao":
            raise PermissionError("abandono sem comprovação")
        return target

    initial = candidate()
    current = read()
    target = candidate()
    if (any(target[k] != initial[k] for k in ("birth", "command_sha256", "io_bytes", "ppid"))
            or policy.read_policy(path) != config or is_worker()):
        raise PermissionError("identidade ou autoridade alterada")
    source.terminate(target)
    try:
        after = read()
    except OSError:
        after = {}
    delta = {key: after[key] - current[key] if after.get(key) is not None
             and current.get(key) is not None else None for key in ("ram_mib", "cpu_percent")}
    details = {"confirmed": True, "target": target, "host_delta": delta,
               "released_cpu_percent": target["cpu_percent"], "released_ram_bytes": target["ram_bytes"],
               "after": {k: after.get(k) for k in ("observed_at", "ram_mib", "cpu_percent")}}
    projection = {"decision": "encerrado", "resources": current}
    return ledger.record(queue.directory, last, start, clock(), projection, totals, totals,
                         [], {}, action="processes", details=details)


def execute(api, directory, command, *, path=None, allowlist=None, apply=False, studio=None,
            sample=None, clock=_clock, source=None, reset=False, cycles=1, ids=(),
            pid=None, process_source=None):
    if sample is None:
        sample = resources.sample
    if command == "processes" and apply and (os.name != "nt" or is_worker() or not path
                                              or type(pid) is not int or not 4 < pid <= 0xffffffff):
        raise PermissionError("encerramento exige operador Windows, política e PID")
    directory = Path(directory).resolve(strict=True)
    if not (directory / ".queue.lock").is_file():
        raise ValueError("inicialize a fila com a CLI do Alethe")
    if command in ("activate", "rollback", "tick") and not apply:
        raise ValueError("confirme a operação com --apply")
    if command in ("admit", "activate", "rollback", "tick", "shadow") and apply:
        if os.name != "nt" or is_worker():
            raise PermissionError("admissão requer operador Windows fora de worker")
        if not path or not allowlist:
            raise ValueError("informe política e allowlist")
        allowlist = api.gate_allowlist_path(directory, allowlist)
    with api.queue_lock(directory, timeout=10):
        start = clock()
        queue = api.Queue(directory, read_only=True)
        if type(queue.data.get("version")) is not int or queue.data["version"] != 1:
            raise ValueError("versão inválida")
        planning.graph(queue.tasks, {})
        if apply and command in ("admit", "tick"):
            return _tick(api, directory, path, allowlist, sample, clock, reconcile_only=command == "tick",
                         process_source=process_source)
        if command in ("activate", "rollback"):
            return dispatcher.switch(api, queue, path, allowlist, rollback=command == "rollback", cycles=cycles)
        if command == "compare":
            return ledger.compare(directory)
        if command == "status":
            if any(not policy.ID.fullmatch(name) for name in ids):
                raise ValueError("identificador inválido")
            return {"tasks": {name: queue.tasks.get(name, {}).get("state", "missing")
                              for name in ids or queue.tasks},
                    "exhausted": [name for name in ids if name in queue.tasks
                                  and queue.tasks[name]["state"] == "interrupted"
                                  and queue.tasks[name]["attempts"] >= queue.tasks[name]["max_attempts"]]}
        if command == "ledger":
            return ledger.latest(directory)
        config = policy.read_policy(path) if path else {}
        if command == "processes":
            return _process_pass(queue, config, path, pid, apply, sample, clock, process_source)
        view = {}
        if command == "report":
            current = telemetry.reader(queue, config, sample, source=process_source, inventory=view)()
            return {**history.summarize(queue.tasks), "ledger": ledger.latest(directory),
                    "resources": current, "divergence": telemetry.divergence(queue.tasks, view)}
        if command in ("accounts-migrate", "accounts-derive"):
            if apply and is_worker():
                raise PermissionError("adoção reservada ao operador")
            return accounts.migrate(api, queue, config, start, studio, apply=apply,
                                    refresh=command == "accounts-derive")
        if command == "accounts-check":
            contract, link, expected = accounts.verify(directory, config, start, root=studio)
            return {"version": 1, "labels": sorted(expected), "sha256": link["sha256"],
                    "contract_sha256": contract["sha256"]}
        if command == "quota":
            if accounts.adopted(directory):
                if apply or source is not None:
                    raise ValueError("franquia do Studio é somente leitura")
                current = telemetry.attach(api, queue, config, start)
                return {"dry_run": True, "status": {
                    label: "observada" if "codex-" + api.profile_key(home)[:16] in current["observations"]
                    else "desconhecida" for home, label in current["studio_labels"].items()}}
            cache, status = telemetry.generate(api, queue, config, start, source)
            if apply:
                api.alethe.atomic_write_json(directory / telemetry.FILE, cache)
            return {"generated_at": cache["generated_at"], "status": status, "dry_run": not apply}
        config = telemetry.attach(api, queue, config, start)
        read = telemetry.reader(queue, config, sample, source=process_source,
                                inventory=view if command in ("digest", "baseline") else None)
        projection = planning.plan(api, queue, config, allowlist, read, start)
        if command in ("plan", "admit"):
            return {"dry_run": True, **projection}
        totals = history.summarize(queue.tasks)["totals"]
        last = ledger.latest(directory)
        if command == "shadow":
            if not path or not allowlist:
                raise ValueError("informe política e allowlist")
            state, comparison = dispatcher.shadow(api, queue, path, allowlist, projection, reset)
            if apply:
                ledger.record(directory, last, start, clock(), projection, totals, totals, [],
                              projection["waiting"], action=command, details=comparison)
                api.alethe.atomic_write_json(directory / dispatcher.FILE, state)
            return {**comparison, **{k: state[k] for k in ("cycles", "matches", "differences")}}
        if command in ("digest", "baseline"):
            projection["divergence"] = telemetry.divergence(queue.tasks, view)
            cursor = directory / "coord-digest.json"
            initial = not cursor.exists()
            previous = [] if initial else api.read_record(cursor)
            delta, current = history.digest(queue.tasks, config.get("tasks", {}), previous,
                                            projection=projection)
            if "roles" in projection and delta["items"]:
                delta["coordinator"] = projection["roles"]["coordinator"]
            if command == "baseline" and initial:
                current = [history._hash(item) for item in delta["items"]
                           if item["kind"] in ("falha", "bloqueio_humano")]
            if apply:
                ledger.record(directory, last, start, clock(), projection, totals, totals, [],
                              projection["waiting"], action=command,
                              details={"hash": delta["hash"], "items": len(delta["items"])})
                if initial or (command == "digest" and current != previous):
                    api.alethe.atomic_write_json(cursor, current)
            if command == "baseline":
                return {"at": start.isoformat(), "totals": totals, "resources": projection["resources"],
                        "historical_signals": len(current) if initial else 0}
            return delta
        raise ValueError("operação inválida")
