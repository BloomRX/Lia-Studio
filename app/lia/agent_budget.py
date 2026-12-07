"""Apply the Alethe v19 budget fields supported by the existing Agent Runtime."""
from __future__ import annotations

from .storage import FieldError, StorageError

FIELDS = {"maxCalls", "maxEstimatedPromptTokens", "maxReportedTokens"}


class Blocked(StorageError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def validate(value):
    if type(value) is not dict or value.keys() - FIELDS:
        raise FieldError("budget", "objeto inválido ou com campos desconhecidos",
                         "objeto com maxCalls, maxEstimatedPromptTokens e maxReportedTokens opcionais",
                         "envie somente os limites Alethe suportados")
    for field, limit in value.items():
        if type(limit) is not int or not 1 <= limit <= 10**9:
            raise FieldError(f"budget.{field}", "limite inválido", "inteiro entre 1 e 1000000000",
                             "corrija ou omita este limite opcional")
    return value


def estimate(prompt):
    # Alethe v19 uses chars / 4. This covers only the locally prepared brief and Skills.
    return (len(prompt) + 3) // 4


def reserve(limit, estimated_prompt):
    """Studio safety margin for observed usage; the provider does not enforce it."""
    return max(estimated_prompt, (limit + 9) // 10)


def _started(records):
    return [item for item in records if (item.get("result") or {}).get("code") != "start_error"]


def totals(records):
    started = _started(records)
    estimates, measured = [], []
    all_reported = True
    for record in started:
        estimates.append(record.get("execution_policy", {}).get("estimated_prompt_tokens"))
        observed = (record.get("result") or {}).get("observation") or {}
        measured.append(observed.get("counted_tokens"))
        all_reported = all_reported and observed.get("tokens_complete", False)
    return {
        "calls": len(started),
        "estimated_prompt_tokens": sum(value for value in estimates if value is not None),
        "estimated_complete": None not in estimates,
        "reported_tokens": sum(value for value in measured if value is not None),
        "reported_complete": all_reported and None not in measured,
    }


def check(budget, records, upcoming):
    observed = totals(records)
    if "maxCalls" in budget and observed["calls"] >= budget["maxCalls"]:
        raise Blocked("agent_budget_calls", "o orçamento Alethe de chamadas desta Task foi atingido")
    if "maxEstimatedPromptTokens" in budget:
        if not observed["estimated_complete"]:
            raise Blocked("agent_budget_unknown", "faltam estimativas das chamadas anteriores")
        if observed["estimated_prompt_tokens"] + upcoming > budget["maxEstimatedPromptTokens"]:
            raise Blocked("agent_budget_prompt", "o prompt estimado ultrapassa o orçamento restante da Task")
    if "maxReportedTokens" in budget:
        if not observed["reported_complete"]:
            raise Blocked("agent_budget_unknown", "uma chamada anterior não informou consumo completo")
        limit = budget["maxReportedTokens"]
        if limit - observed["reported_tokens"] < reserve(limit, upcoming):
            raise Blocked("agent_budget_reported", "o orçamento restante ficou abaixo da margem para outra chamada")
    return observed
