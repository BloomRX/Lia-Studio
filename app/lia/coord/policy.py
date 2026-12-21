"""Autorizações privadas. As observações vêm exclusivamente da projeção gerada."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import re

from .. import agent_budget
from .resources import Limits

PRIMARY = ("P1", "P2", "P3", "P4")
RESERVE = "reserva"
LABELS = (*PRIMARY, RESERVE)
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("campo duplicado")
    return result


def _labels(values):
    if type(values) is not list or any(label not in LABELS for label in values):
        raise ValueError("perfis inválidos")
    return values


def read_policy(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (type(data) is not dict or type(data.get("version")) is not int or data["version"] != 1
            or data.keys() - {"version", "limits", "profiles", "deny", "tasks", "reserve_home"}):
        raise ValueError("política inválida")
    Limits(**data.get("limits", {}))
    _labels(data.get("deny", []))
    profiles = data.get("profiles", {})
    if type(profiles) is not dict or profiles.keys() - set(LABELS):
        raise ValueError("contas inválidas")
    for profile in profiles.values():
        if type(profile) is not dict or profile.keys() - {
            "allowed", "revoked", "billing", "credits"
        }:
            raise ValueError("perfil inválido")
    for name, rule in data.get("tasks", {}).items():
        if (not ID.fullmatch(name) or type(rule) is not dict
                or rule.keys() - {"key", "gate", "profiles", "superseded_by", "review", "conflict",
                                  "legacy_digest", "budget", "estimated_prompt_tokens"}
                or ("legacy_digest" in rule and not re.fullmatch("[a-f0-9]{64}", rule["legacy_digest"]))
                or any(not ID.fullmatch(rule[k]) for k in ("key", "gate", "superseded_by") if k in rule)
                or any(type(rule[k]) is not bool for k in ("review", "conflict") if k in rule)):
            raise ValueError("escopo inválido")
        if "profiles" in rule and not _labels(rule["profiles"]):
            raise ValueError("nenhum candidato")
        if "budget" in rule:
            agent_budget.validate(rule["budget"])
        if "estimated_prompt_tokens" in rule and (type(rule["estimated_prompt_tokens"]) is not int
                                                  or rule["estimated_prompt_tokens"] < 0):
            raise ValueError("estimativa inválida")
    return data


def _timestamp(value):
    if isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value)
            if parsed.tzinfo:
                return parsed
        except ValueError:
            pass
    return None


def quota(profile, now, ttl):
    observed = _timestamp(profile.get("observed_at"))
    if observed is None or not 0 <= (now - observed).total_seconds() < ttl:
        return None
    sample = {}
    for name in ("5h", "week"):
        window = profile.get(name)
        if not isinstance(window, dict):
            return None
        left = window.get("remaining_percent")
        reset = _timestamp(window.get("resets_at"))
        if (type(left) not in (int, float) or not 0 <= left <= 100
                or reset is None or reset <= now):
            return None
        sample[name] = (100 - left, reset)
    return sample


def accounts(api, directory, policy):
    if "studio_labels" in policy:
        return policy["studio_labels"]
    labels = api.account_labels(directory) or {}
    if "reserve_home" in policy:
        home = Path(policy["reserve_home"])
        if not home.is_absolute():
            raise ValueError("reserva sem caminho absoluto")
        home = api.profile_path(str(home))
        if home in labels:
            raise ValueError("reserva ambígua")
        labels[home] = RESERVE
    return labels


def select(api, queue, policy, labels, now, busy, candidates, cost):
    options = []
    reasons = []
    ttl = Limits(**policy.get("limits", {})).quota_ttl_seconds
    for label in dict.fromkeys(candidates):
        if label in policy.get("studio_blocked", {}):
            reasons.append("conta_indisponivel")
            continue
        profile = policy.get("profiles", {}).get(label, {})
        if (label in policy.get("deny", []) or profile.get("allowed") is not True
                or profile.get("revoked", False) is not False):
            reasons.append("revogada")
            continue
        if profile.get("billing") != "subscription" or profile.get("credits") is not False:
            reasons.append("custo")
            continue
        home = next((path for path, name in labels.items() if name == label), None)
        if home is None or label in busy:
            reasons.append("sem_mapa" if home is None else "ocupada")
            continue
        opaque = "codex-" + api.profile_key(home)[:16]
        retry = queue.data.get("quota_backoff", {}).get(opaque)
        if retry and (_timestamp(retry.get("until")) or dt.datetime.max.replace(tzinfo=dt.UTC)) > now:
            reasons.append("backoff")
            continue
        sample = quota(policy.get("observations", {}).get(opaque, {}), now, ttl)
        if sample is None:
            reasons.append("franquia_desconhecida")
            continue
        assessment, reason = api.assess_quota(sample, now, cost)
        if reason:
            reasons.append("franquia_insuficiente")
            continue
        rank, _ = assessment
        options.append((label == RESERVE, rank, label))
    if options:
        return min(options)[2], None
    return None, ",".join(dict.fromkeys(reasons)) or "sem_mapa"
