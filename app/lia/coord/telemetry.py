"""Projeção local das leituras oficiais já coletadas. Nunca abre o perfil."""
from __future__ import annotations

import datetime as dt
import json

from .. import agent_accounts
from . import accounts, policy, processes, resources

FILE = "coord-quota.json"


def reader(queue, config, sample, *, source=None, inventory=None, pid=None):
    """O plano solicita uma nova medição para cada avaliação, sob a trava da fila."""
    def read():
        if sample is resources.sample:
            return sample(queue.directory, queue=queue, config=config, source=source,
                          inventory=inventory, pid=pid)
        if inventory is not None and source is not None:
            inventory.update(processes.observe(queue=queue, config=config, source=source, pid=pid))
        return sample(queue.directory)
    return read


def divergence(tasks, inventory):
    if "rows" not in inventory:
        return None
    running = sorted(k for k, task in tasks.items() if task["state"] == "running")
    activities = [row for row in inventory["rows"] if row["owner"] == "coordenacao"]
    missing = sorted(set(running) - {row["task"] for row in activities})
    extra = [{k: row[k] for k in ("pid", "birth", "ppid", "owner", "role", "task", "age_seconds",
                                 "cpu_seconds", "cpu_percent", "verdict", "unverified_activity")}
             for row in inventory["rows"] if row["unverified_activity"]
             or row["owner"] == "coordenacao" and row["task"] not in running]
    if missing or extra:
        return {"kind": "divergencia_host", "running": running, "without_process": missing,
                "outside_queue": extra}
    return None


def official(api, result):
    limits, reached, extra = agent_accounts.parse_codex_limits(result)
    if reached or extra:
        return {}
    windows = {}
    for entry in limits or ():
        name = api.WINDOWS.get(entry["window_minutes"])
        if name is None or entry["label"] != "codex":
            continue
        if name in windows or type(entry["resets_at"]) is not int:
            return {}
        windows[name] = {"remaining_percent": 100 - entry["used_percent"],
                         "resets_at": dt.datetime.fromtimestamp(entry["resets_at"], dt.timezone.utc).isoformat()}
    return windows


def generate(api, queue, config, now, source=None):
    if accounts.adopted(queue.directory):
        raise ValueError("franquia fornecida diretamente pelo Studio")
    labels = policy.accounts(api, queue.directory, config)
    ttl = resources.Limits(**config.get("limits", {})).quota_ttl_seconds
    profiles = {"codex-" + api.profile_key(p)[:16]: label for p, label in labels.items()}
    latest = {}
    # quota_after se refere a uma leitura posterior à reserva. Não renovar a idade
    # na importação nem atribuir o instante de término a uma leitura mais antiga.
    for task in queue.tasks.values():
        starts = {}
        for event in task["history"]:
            opaque = event.get("profile")
            if not isinstance(opaque, str) or opaque not in profiles:
                continue
            attempt = event.get("attempt_id")
            at = policy._timestamp(event.get("at"))
            if event["event"] == "dispatch":
                starts[attempt] = at
            elif not event.get("result"):
                continue
            if at and (opaque not in latest or at >= latest[opaque][0]):
                latest[opaque] = (at, starts.get(attempt), event.get("quota_after") or {}, "alethe")

    # Exportação estruturada da resposta account/rateLimits/read, só sob demanda.
    if source is not None:
        rows = source if isinstance(source, dict) else json.loads(
            source.read_text(encoding="utf-8-sig"), object_pairs_hook=policy._unique)
        if type(rows) is not dict or rows.keys() - set(profiles.values()):
            raise ValueError("telemetria sem conta correspondente")
        for opaque, label in profiles.items():
            if label in rows:
                row = rows[label]
                at = policy._timestamp(row.get("observed_at"))
                if at is None or row.get("profile") != opaque:
                    raise ValueError("leitura sem carimbo ou de outra conta")
                if opaque not in latest or at >= latest[opaque][0]:
                    latest[opaque] = (at, at, official(api, row.get("result") or {}), "rateLimits")

    samples, status = {}, {}
    for opaque, label in profiles.items():
        status[label] = "desconhecida"
        if opaque not in latest:
            continue
        end, observed, windows, origin = latest[opaque]
        if not observed or not observed <= end <= now or type(windows) is not dict:
            continue
        row = {"observed_at": observed.isoformat(), "source": origin, "collected_at": end.isoformat()}
        normalized = policy.quota({**windows, **row}, now, ttl)
        if normalized is None:
            continue
        expiry = observed + dt.timedelta(seconds=ttl)
        for name, (used, reset) in normalized.items():
            row[name] = {"remaining_percent": 100 - used, "resets_at": reset.isoformat()}
            expiry = min(expiry, reset)
        row["expires_at"] = expiry.isoformat()
        samples[opaque] = row
        status[label] = "observada"
    return {"version": 1, "generated_at": now.isoformat(), "observations": samples}, status


def attach(api, queue, config, now):
    if accounts.adopted(queue.directory):
        current = accounts.attach(api, queue, config, now)
        return _after_usage(queue, current, current["observations"])
    cache = api.read_record(queue.directory / FILE)
    if cache is None:
        return config
    if type(cache.get("version")) is not int or cache["version"] != 1:
        raise ValueError("cache incompatível")
    observed = {}
    for key, row in cache["observations"].items():
        expiry = policy._timestamp(row.get("expires_at"))
        if expiry and now < expiry and row.get("source") in ("rateLimits", "alethe"):
            observed[key] = row
    return _after_usage(queue, config, observed)


def _after_usage(queue, config, observed):
    # O mapa de permissões não pode ressuscitar um saldo anterior ao uso
    # mais recente do perfil, mesmo dentro do TTL.
    stamps = {key: policy._timestamp(row.get("collected_at")) for key, row in observed.items()}
    for task in queue.tasks.values():
        for event in task["history"]:
            key = event.get("profile")
            if isinstance(key, str) and key in observed and (event["event"] == "dispatch" or event.get("result")):
                at = policy._timestamp(event.get("at"))
                if not stamps[key] or not at or at > stamps[key]:
                    observed.pop(key)
    return {**config, "observations": observed}
