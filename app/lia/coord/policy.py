"""Autorizações privadas. As observações vêm exclusivamente da projeção gerada."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path, PureWindowsPath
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


def process_rules(rules):
    if type(rules) is not dict or rules.keys() - {
            "allow_terminate", "max_age_seconds", "cpu_percent", "bindings"}:
        raise ValueError("política de processos inválida")
    age, cpu = rules.get("max_age_seconds", 3600), rules.get("cpu_percent", 80)
    bindings = rules.get("bindings", [])
    if (type(rules.get("allow_terminate", False)) is not bool
            or type(age) is not int or age <= 0 or type(cpu) is not int or not 0 < cpu <= 100
            or type(bindings) is not list):
        raise ValueError("limites de processos inválidos")
    seen = set()
    for item in bindings:
        if (type(item) is not dict or item.keys() - {
                "pid", "birth", "command_sha256", "session", "agent", "role", "task",
                "agent_done", "lease_until"}
                or type(item.get("pid")) is not int or not 4 < item["pid"] <= 0xffffffff
                or item["pid"] in seen or type(item.get("birth")) is not int or item["birth"] <= 0
                or not re.fullmatch("[a-f0-9]{64}", item.get("command_sha256", ""))
                or item.get("role") not in ("coordenacao", "agente", "gate", "shell", "worker")
                or not ID.fullmatch(item.get("session", ""))
                or any(not ID.fullmatch(item[k]) for k in ("agent", "task") if k in item)
                or type(item.get("agent_done", False)) is not bool
                or item.get("agent_done") and "agent" not in item
                or "lease_until" in item and not _timestamp(item["lease_until"])):
            raise ValueError("vínculo de processo inválido")
        seen.add(item["pid"])
    return rules


def child_issue(gate):
    """Contrato do filho direto. O prazo do Job abrange todos os descendentes."""
    argv = gate.get("argv")
    if isinstance(argv, (list, tuple)) and argv and isinstance(argv[0], str):
        exe = PureWindowsPath(argv[0].strip('"')).name.lower().removesuffix(".exe")
        if re.fullmatch(r"python(?:3(?:\.\d+)?)?w?|py", exe):
            args = iter(argv[1:])
            for arg in args:
                if not isinstance(arg, str):
                    break
                if arg.strip('"') == "-":
                    return "gate_stdin"
                if arg in ("-X", "-W", "--check-hash-based-pycs"):
                    next(args, None)
                    continue
                if not arg.startswith("-") or arg in ("-m", "-c"):
                    break
            else:
                return "gate_stdin"
    timeout = gate.get("timeout_seconds")
    if type(timeout) is not int or not 0 < timeout <= 4294967:
        return "gate_timeout_invalido"
    return None


def read_policy(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (type(data) is not dict or type(data.get("version")) is not int or data["version"] != 1
            or data.keys() - {"version", "limits", "profiles", "deny", "tasks", "reserve_home", "processes"}):
        raise ValueError("política inválida")
    process_rules(data.get("processes", {}))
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
        if retry and (_timestamp(retry.get("until")) or dt.datetime.max.replace(tzinfo=dt.timezone.utc)) > now:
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
