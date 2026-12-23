"""Preferências globais e visão de leitura do registro. Nenhuma concessão ou inferência."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from . import agent_accounts as registry, agent_brief, agent_runtime, consent_text, local_model_discovery
from .coord import policy, resources
from .storage import CAPABILITIES_FILE, ROLES_FILE, FieldError, StorageError

ROLES = ("chat", "coordinator", "executors")
PENDING = ("agy", "copilot", "opencode")
LOCAL_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")
CLAUDE_ALIASES = sorted(set(agent_brief.TIER_MODEL.values()))
CLAUDE_FIXED = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5",
                "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")
# O Studio valida --effort para a CLI independentemente de --model. O catálogo não atesta o plano.
CLAUDE = {model: ["low", "medium", "high", "xhigh", "max", "ultracode"]
          for model in (*CLAUDE_ALIASES, *CLAUDE_FIXED)}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def validate(data, name=ROLES_FILE):
    if type(data) is not dict or type(data.get("version")) is not int or data["version"] != 1:
        raise StorageError("versão incompatível das preferências de agentes")
    if name == CAPABILITIES_FILE:
        if set(data) != {"version", "catalogs"} or type(data["catalogs"]) is not dict:
            raise StorageError("catálogos inválidos")
        for aid, entry in data["catalogs"].items():
            if (not registry.valid_id(aid) or type(entry) is not dict or set(entry) != {"binding", "models"}
                    or type(entry["binding"]) is not str or not registry.FINGERPRINT.fullmatch(entry["binding"])
                    or type(entry["models"]) is not dict
                    or any(not registry.MODEL.fullmatch(model) or type(levels) is not list
                           or any(not e or not registry.valid_effort("codex", e) for e in levels)
                           for model, levels in entry["models"].items())):
                raise StorageError("catálogo de modelos inválido")
        return
    if (set(data) != {"version", "roles"} or type(data["roles"]) is not dict
            or data["roles"].keys() - set(ROLES)):
        raise StorageError("papéis inválidos")
    for role, value in data["roles"].items():
        choices = value if role == "executors" else ([] if value is None else [value])
        if type(choices) is not list:
            raise StorageError("informe uma lista de executores")
        seen = set()
        for choice in choices:
            if (type(choice) is not dict or set(choice) != {"agent", "account_id", "model", "effort"}
                    or any(type(v) is not str for v in choice.values())):
                raise StorageError("informe apenas agente, conta, modelo e esforço")
            agent, aid = choice["agent"], choice["account_id"]
            model, effort = choice["model"], choice["effort"]
            if agent == "ollama":
                valid = role == "chat" and aid == "local" and not effort and (not model or LOCAL_MODEL.fullmatch(model))
            elif agent in PENDING:
                valid = role == "executors" and aid == agent and not model and not effort
            else:
                valid = (agent in registry.AGENTS and registry.valid_id(aid)
                         and agent_runtime.MODEL.fullmatch(model) and registry.valid_effort(agent, effort)
                         and (model or not effort))
            if not valid or aid in seen:
                raise StorageError("seleção incompatível ou conta repetida no papel")
            seen.add(aid)


def binding(aid, row, stamp, models):
    # Uma mudança de perfil, identidade, verificação ou binário invalida o catálogo.
    return digest([aid, row["profile"], row["identity"], row["last_verification"], stamp, models])


def remember_catalog(store, aid, rows, status):
    """Chamado sob L1 e lock do registro. Só atesta o catálogo sem créditos extras."""
    stamp = status.get("_cli_stamp")
    if (rows[aid]["agent"] != "codex" or status["state"] != "connected"
            or status.get("extra_credits_reported") is not False or not stamp):
        return
    models = {item["id"]: item.get("efforts", []) for item in status.get("models") or ()
              if type(item) is dict and type(item.get("id")) is str and registry.MODEL.fullmatch(item["id"])}
    catalogs = store.read_structured_global(CAPABILITIES_FILE).get("catalogs", {})
    catalogs = {key: item for key, item in catalogs.items() if key in rows}
    catalogs[aid] = {"binding": binding(aid, rows[aid], stamp, models), "models": models}
    store.write_structured_global(CAPABILITIES_FILE, {"version": 1, "catalogs": catalogs})


def observation(verification):
    """Duas janelas do mesmo resumo, sem renovar o instante de leitura."""
    result = {"observed_at": verification.get("verified_at")}
    for limit in verification.get("limits") or ():
        name = {300: "5h", 10080: "week"}.get(limit["window_minutes"])
        if limit["label"] != "codex" or not name:
            continue
        if name in result or limit["resets_at"] is None:
            return {}
        try:
            reset = dt.datetime.fromtimestamp(limit["resets_at"], dt.timezone.utc)
        except (OSError, OverflowError, ValueError):
            return {}
        result[name] = {"remaining_percent": 100 - limit["used_percent"], "resets_at": reset.isoformat()}
    return result if len(result) == 3 else {}


def account(store, aid, row, clis, catalogs, now, ttl):
    agent = row["agent"]
    saved = row.get("last_verification", {})
    key = registry._key(store, aid)
    live = registry._AUTH.get(key, {})
    catalog = catalogs.get(aid, {})
    stamp = registry._executable_stamp(clis.get(agent))
    models = catalog.get("models", {}) if agent == "codex" else {m: levels.copy() for m, levels in CLAUDE.items()}
    expiry = registry._auth_date(saved.get("login_expires_at"))
    windows = observation(saved) if agent == "codex" else {}
    reason = registry.external_issue(row)
    if reason:
        models = {}
    elif not row["enabled"]:
        reason = "Conta desabilitada."
    elif (not row["identity"] or saved.get("state") in ("identity_changed", "identity_unavailable")
          or live.get("_identity", row["identity"]) != row["identity"]):
        reason = "Identidade ausente ou divergente."
    elif not row["subscription_only"]:
        reason = "Confirme o uso exclusivo da assinatura."
    elif registry._busy(key) or registry.profile_busy(store, row):
        reason = "Conta em uso."
    elif stamp is None:
        reason = "Cliente oficial indisponível."
    elif not registry.profile_path(store, row["profile"]).is_dir():
        reason = "Perfil local indisponível."
    elif (saved.get("state") != "connected" or live.get("state", "connected") != "connected"
          or expiry and expiry <= now or registry._auth_date(saved["verified_at"]) > now):
        reason = "Verifique a autenticação e os limites da conta."
    elif agent == "codex" and (live.get("extra_credits_reported")
                              or catalog.get("binding") != binding(aid, row, stamp, models)):
        models = {}
        reason = "Verifique a conta para confirmar catálogo e ausência de créditos extras."
    elif agent == "codex" and (not policy.quota(windows, now, ttl)
                               or any(windows[name]["remaining_percent"] <= 0 for name in ("5h", "week"))):
        reason = "Franquia ausente, esgotada ou vencida."
    return {**{k: row[k] for k in ("agent", "profile", "enabled", "default", "subscription_only")},
            "models": models, "observation": windows, "reason": reason}


def defaults(accounts):
    choices = [{"agent": a["agent"], "account_id": aid, "model": "", "effort": ""}
               for aid, a in accounts.items() if a["enabled"]]
    claude = [c for c in choices if c["agent"] == "claude"]
    external = next((c for c in claude if accounts[c["account_id"]]["default"]),
                    claude[0] if len(claude) == 1 else None)
    return {"chat": {"agent": "ollama", "account_id": "local", "model": "", "effort": ""},
            "coordinator": external, "executors": choices}


def export(store, now, ttl=600):
    """Contrato privado determinístico. Não inclui nomes, caminhos, identidades ou respostas de CLI."""
    clis = agent_runtime.discover_clis()
    with store.kernel.request(), store.stage_lock:
        contract, _ = _snapshot(store, now, ttl, clis)
        return contract


def _snapshot(store, now, ttl, clis):
    with registry._LOCK:
        rows = registry._load(store)["accounts"]
        try:
            catalogs = store.read_structured_global(CAPABILITIES_FILE).get("catalogs", {})
        except StorageError:
            catalogs = {}  # Sem prova, nenhuma conta Codex fica elegível.
        accounts = {aid: account(store, aid, row, clis, catalogs, now, ttl)
                    for aid, row in sorted(rows.items())}
        preferences = store.read_structured_global(ROLES_FILE) or {"version": 1, "roles": {}}
        data = {"version": 1, "accounts": accounts, "preferences": preferences}
        scopes = {aid: (row["profile"], row["identity"]) for aid, row in rows.items()
                  if row["agent"] == "claude" and row["identity"]}
        return {**data, "sha256": digest(data)}, scopes


def _claude_observations(store, scopes):
    """Somente IDs em recibos locais. Não reabre sessões nem deduz a versão pelo pedido."""
    observed = {}
    counters = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
    if not scopes:
        return observed
    for runs in store.iter_optional_structured(agent_runtime.NAME):
        try:
            agent_runtime.validate_entries(runs)
        except StorageError:
            continue
        for run in runs:
            owner = run.get("account")
            result = run["result"]
            if (run["agent"] != "claude" or run["state"] != "completed" or not owner
                    or scopes.get(owner["id"]) != (owner["profile"], owner["identity"])
                    or type(result) is not dict or result.get("identity_confirmed", True) is not True
                    or result.get("reported_error") or result.get("is_error") or type(result.get("modelUsage")) is not dict):
                continue
            for model, usage in result["modelUsage"].items():
                if (model not in CLAUDE_FIXED or type(usage) is not dict
                        or not any(type(usage.get(k)) is int and usage[k] > 0 for k in counters)):
                    continue
                models = observed.setdefault(owner["id"], {})
                models.setdefault(model, set()).add(model)
                if not run["model"] or run["model"] in CLAUDE_ALIASES:
                    models.setdefault(run["model"], set()).add(model)
    return observed


def resolve(choice, accounts, local_models=(), *, pressure=False):
    reason = None
    if not choice:
        reason = "Sem conta selecionada."
    elif choice["agent"] in PENDING:
        reason = "Adaptador ainda não homologado."
    elif choice["agent"] == "ollama":
        if choice["model"] not in local_models:
            reason = "Consulte o Ollama local e selecione um modelo disponível."
    else:
        row = accounts.get(choice["account_id"])
        if not row or row["agent"] != choice["agent"]:
            reason = "Conta ausente ou de outro agente."
        elif row["reason"]:
            reason = row["reason"]
        elif choice["model"] and (choice["model"] not in row["models"]
                                  or choice["effort"] and choice["effort"] not in row["models"][choice["model"]]):
            reason = "Modelo ou esforço indisponível para a conta."
    if pressure and not reason:
        reason = "Recursos insuficientes ou sem medição."
    return {"selection": choice, "available": reason is None, "reason": reason}


def roles(contract, local_models=(), *, pressure=False):
    accounts = contract["accounts"]
    choices = {**defaults(accounts), **contract["preferences"]["roles"]}
    return {role: ([resolve(c, accounts, pressure=pressure) for c in value] if role == "executors"
                   else resolve(value, accounts, local_models, pressure=pressure))
            for role, value in choices.items()}


def _role_message(before, changes, rows):
    titles = {"chat": "Principal / chat", "coordinator": "Coordenador", "executors": "Executores"}
    levels = {"minimal": "mínimo", "low": "baixo", "medium": "médio", "high": "alto",
              "xhigh": "muito alto", "max": "máximo", "": "padrão"}
    lines = ["Salvar as alterações em Quem faz o quê?"]
    for role, title in titles.items():
        if role not in changes:
            continue
        lines.append("\n" + title)
        for label, value in (("Antes", before[role]), ("Depois", changes[role])):
            lines.append(label)
            if not value:
                lines.append("Sem seleção")
                continue
            for choice in (value if role == "executors" else [value]):
                agent, aid = choice["agent"], choice["account_id"]
                client = registry.AGENTS.get(agent, {}).get("label", agent)
                name = rows.get(aid, {}).get("name", "local" if agent == "ollama" else "indisponível")
                lines.extend((consent_text.field("Conta", f"{client} · {name} · {aid[:8]}", limit=160, exact=True),
                              consent_text.field("Modelo", choice["model"] or "padrão", limit=200, exact=True),
                              consent_text.field("Esforço", levels.get(choice["effort"], choice["effort"]), exact=True)))
    return "\n".join(lines)


def preferences(store, update=None, *, probe_local=False, consent=None, confirming=False):
    """PUT parcial por papel, com revisão otimista. O estado dinâmico nunca é persistido."""
    local = {}
    if probe_local:
        found = local_model_discovery.probe_local_model(True)
        local = {m: [] for m in found["models"] if LOCAL_MODEL.fullmatch(m)}
    pressure = resources.decision(resources.sample(store.projects_dir), resources.Limits()) == "segurar"
    clis = agent_runtime.discover_clis()
    with store.kernel.request(), store.stage_lock:
        contract, scopes = _snapshot(store, dt.datetime.now(dt.timezone.utc), resources.Limits().quota_ttl_seconds, clis)
        accounts = contract["accounts"]
        saved = contract["preferences"]
        if update is not None:
            if type(update) is not dict or set(update) != {"version", "roles", "revision"}:
                raise StorageError("informe versão, revisão e papéis")
            validate({"version": update["version"], "roles": update["roles"]})
            if (not consent and not update["roles"]) or update["revision"] != digest(saved):
                raise FieldError("revision", "recarregue as preferências", "revisão atual", "consulte novamente", status=409)
            changes = update["roles"]
            if consent:
                before = {**defaults(accounts), **saved["roles"]}
                changes = {k: v for k, v in changes.items() if v != before[k]}
            for role, value in changes.items():
                for choice in (value if role == "executors" else [value]):
                    if choice and choice["agent"] not in PENDING:
                        status = resolve(choice, accounts, local)
                        if not status["available"]:
                            raise StorageError(status["reason"])
            if consent:
                if changes:
                    with registry._LOCK:
                        message = _role_message(before, changes, registry._load(store)["accounts"])
                    preview = consent("role_preferences", update, message)
                    if preview:
                        return preview
                elif confirming:
                    raise FieldError("consent_id", "pedido diferente da prévia", "alteração aprovada",
                                     "confira os papéis novamente", status=403)
            if changes:
                saved = {"version": 1, "roles": {**saved["roles"], **changes}}
                store.write_structured_global(ROLES_FILE, saved)
                contract["preferences"] = saved
        options = [{"agent": a["agent"], "account_id": aid, "models": a["models"], "reason": a["reason"]}
                   for aid, a in accounts.items()]
        observed = _claude_observations(store, scopes)
        for option in options:
            if option["agent"] == "claude":
                usage = observed.get(option["account_id"], {})
                option.update(aliases=CLAUDE_ALIASES.copy(), observed_models={m: sorted(ids) for m, ids in usage.items()})
        options.append({"agent": "ollama", "account_id": "local", "models": local,
                        "reason": None if local else "Consulte os modelos locais."})
        options.extend({"agent": agent, "account_id": agent, "models": {}, "pending": True,
                        "reason": "Adaptador ainda não homologado."} for agent in PENDING)
        return {"version": 1, "revision": digest(saved), "configured": sorted(saved["roles"]),
                "roles": roles(contract, local, pressure=pressure), "options": options, "pressure": pressure}
