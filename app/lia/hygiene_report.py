"""Read a local Agent Hub hygiene report for the supervision panel."""
from __future__ import annotations

import copy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata

from . import engine_process

_REPORT_ENV = "LIA_HIGIENE_RELATORIO"
_HUB_MODULE = "lia_agenthub"
_HUB_CLI = "lia-agenthub"
_HUB_ARGS = ("higiene", "--once", "--json")
_TIMEOUT = 20
_CACHE_SECONDS = 60
_MAX_BYTES = 256 * 1024
_MAX_ITEMS = 50
_MAX_TEXT = 160

# Incoming protocol aliases, including the Hub's provisional resumo-v1.
_FIELDS = {
    "status": ("status", "estado"),
    "generated_at": ("generated_at", "gerado_em", "ts"),
    "counts": ("counts", "contagens"),
    "findings": ("findings", "achados", "anomalias"),
    "actions": ("actions", "acoes"),
    "kind": ("kind", "tipo", "codigo"),
    "count": ("count", "contagem", "qtd"),
    "detail": ("detail", "detalhe", "resumo"),
    "action": ("action", "acao", "ação"),
    "result": ("result", "resultado"),
    "host_ok": ("host_ok",),
}
_STATES = {
    "ok": "ok", "attention": "attention", "warning": "attention", "warn": "attention",
    "atenção": "attention", "atencao": "attention", "alerta": "attention",
    "unavailable": "unavailable", "indisponível": "unavailable", "indisponivel": "unavailable",
}
_SENSITIVE_TEXT = re.compile(
    r"[/\\@|`;$]|\b[a-z]:\S|(?:^|\s)--?\w|\b[\w.-]+\.(?:exe|cmd|bat|ps1|sh|py|js)\b\s+"
    r"|\b(?:pythonw?|py|node|pwsh|powershell|cmd|bash|sh|git|taskkill|codex|claude|"
    r"lia-agenthub|remove-item|stop-process)\b\s+\S",
    re.IGNORECASE,
)
_cache_lock = threading.Lock()
_cached = None


def _field(row, name):
    return next((row[key] for key in _FIELDS[name] if key in row), None)


def _unavailable(reason, generated_at=None):
    return {"status": "unavailable", "reason": reason, "generated_at": generated_at}


def _text(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value)
    value = "".join(char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
                    or char.isspace())
    value = " ".join(value.split())
    # Drop the entire affected field. Paths and arguments can contain spaces.
    return value[:_MAX_TEXT] if not _SENSITIVE_TEXT.search(value) else ""


def _count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _timestamp(value):
    if _count(value) and value <= 253402300799:
        return value
    if isinstance(value, str) and len(value) <= 40:
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def _project(report):
    if not isinstance(report, dict):
        raise ValueError("relatório deve ser um objeto")
    status = _field(report, "status")
    status = _STATES.get(status.strip().casefold()) if isinstance(status, str) else None
    if status is None:
        raise ValueError("estado do relatório inválido")
    generated_at = _timestamp(_field(report, "generated_at"))
    if status == "unavailable" or _field(report, "host_ok") is False:
        return _unavailable("O Agent Hub informou uma coleta indisponível ou incompleta.", generated_at)

    counts, findings, actions = {}, [], []
    raw_counts = _field(report, "counts")
    if isinstance(raw_counts, dict):
        for key, value in raw_counts.items():
            if (label := _text(key)) and _count(value):
                counts.setdefault(label, value)
                if len(counts) == _MAX_ITEMS:
                    break
    raw_findings = _field(report, "findings")
    if isinstance(raw_findings, list):
        for row in raw_findings[:_MAX_ITEMS]:
            if isinstance(row, dict) and (kind := _text(_field(row, "kind"))):
                count = _field(row, "count")
                detail = _text(_field(row, "detail"))
                findings.append({"kind": kind, "count": count if _count(count) else None, "detail": detail})
    raw_actions = _field(report, "actions")
    if isinstance(raw_actions, list):
        for row in raw_actions[:_MAX_ITEMS]:
            if isinstance(row, dict):
                action = _text(_field(row, "action"))
                result = _text(_field(row, "result"))
            else:
                action, result = _text(row), ""
            if action:
                actions.append({"action": action, "result": result})
    return {"status": status, "generated_at": generated_at,
            "counts": counts, "findings": findings, "actions": actions}


def _parse(content, *, stdout=False):
    if len(content) > _MAX_BYTES:
        raise ValueError("relatório excede o limite de leitura")
    source = content.decode("utf-8-sig").strip()
    try:
        return _project(json.loads(source))
    except json.JSONDecodeError:
        if stdout:
            offset = 0
            for line in source.splitlines(keepends=True):
                if line.lstrip().startswith("{"):
                    report, _ = json.JSONDecoder().raw_decode(source[offset:].lstrip())
                    return _project(report)
                offset += len(line)
        raise


def _hub_command(env):
    if os.name == "nt":
        launcher = engine_process.path_executable(_HUB_CLI, env)
    else:
        launcher = shutil.which(_HUB_CLI, path=env.get("PATH", ""))
    if launcher and Path(launcher).is_absolute():
        return [str(launcher), *_HUB_ARGS]
    if sys.executable and not getattr(sys, "frozen", False):
        return [sys.executable, "-E", "-P", "-B", "-X", "utf8", "-m", _HUB_MODULE, *_HUB_ARGS]
    raise FileNotFoundError


def _read(report_path):
    try:
        if report_path:
            path = Path(report_path)
            if report_path.startswith(("\\\\", "//")) or not path.is_file():
                raise OSError
            with path.open("rb") as report:
                return _parse(report.read(_MAX_BYTES + 1))
        env = engine_process.build_env()
        result = engine_process.run_command(_hub_command(env), timeout=_TIMEOUT, env=env)
        # In resumo-v1, code 1 is an alert. Require a matching report to distinguish it from failure.
        if result.returncode not in {0, 1}:
            return _unavailable("O comando de higiene do Agent Hub falhou.")
        if result.returncode == 1 and not result.stdout.strip():
            return _unavailable("O comando de higiene do Agent Hub está indisponível ou falhou.")
        report = _parse(result.stdout, stdout=True)
        if result.returncode == 1 and report["status"] != "attention":
            return _unavailable("O comando de higiene do Agent Hub falhou.")
        return report
    except FileNotFoundError:
        return _unavailable("Arquivo de relatório indisponível." if report_path else
                            "Comando de higiene do Agent Hub indisponível.")
    except subprocess.TimeoutExpired:
        return _unavailable("A consulta ao Agent Hub excedeu 20 segundos.")
    except OSError:
        return _unavailable("Não foi possível ler o arquivo de relatório." if report_path else
                            "Não foi possível executar a consulta ao Agent Hub.")
    except (ValueError, RecursionError):
        return _unavailable("Relatório de higiene inválido.")


def get_report():
    """Cache projected results, including failures, and coalesce concurrent requests."""
    global _cached
    report_path = os.environ.get(_REPORT_ENV)
    with _cache_lock:
        if _cached is None or _cached[0] != report_path or time.monotonic() >= _cached[1]:
            report = _read(report_path)
            _cached = (report_path, time.monotonic() + _CACHE_SECONDS, report)
        return copy.deepcopy(_cached[2])
