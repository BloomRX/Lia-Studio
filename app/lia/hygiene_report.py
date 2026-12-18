"""Read a local Agent Hub hygiene report for the supervision panel."""
from __future__ import annotations

import copy
from datetime import datetime
from importlib.machinery import PathFinder
import json
import math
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
_MAX_TEXT = 160

_STATES = {"ok": "ok", "atencao": "attention", "alerta": "alert"}
_SENSITIVE_TEXT = re.compile(
    r"[/\\@|`;$<>]|\b[a-z]:\S|(?:^|\s)--?\w|\b[\w.-]+\.(?:exe|com|cmd|bat|ps1|sh|py|js)\b\s+"
    r"|\b(?:pythonw?|py|node|pwsh|powershell|cmd|bash|sh|git|taskkill|codex|claude|"
    r"lia-agenthub|npm|npx|pnpm|yarn|curl|wget|ssh|netstat|robocopy|remove-item|stop-process)\b\s+\S",
    re.IGNORECASE,
)
_DATE_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_cache_lock = threading.Lock()
_cached = None
_pending = None
_MISSING = object()


def _unavailable(reason):
    return {"status": "unavailable", "reason": reason}


def _text(value):
    value = unicodedata.normalize("NFKC", value)
    value = "".join(char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
                    or char.isspace())
    value = " ".join(value.split())
    return value[:_MAX_TEXT] if not _SENSITIVE_TEXT.search(value) else ""


def _count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _number(value):
    return _count(value) or (type(value) is float and math.isfinite(value) and value >= 0)


def _nullable_number(value):
    return value is None or _number(value)


def _percentage(value):
    return value is None or (_number(value) and value <= 100)


def _positive_count(value):
    return _count(value) and value > 0


def _string(value):
    return isinstance(value, str)


def _boolean(value):
    return type(value) is bool


def _timestamp(value):
    if _string(value) and _DATE_TIME.fullmatch(value):
        try:
            return datetime.fromisoformat(value.upper()).isoformat()
        except ValueError:
            pass
    return None


_INVENTORY = {"caminho": _string, "bytes": _count, "entradas": _count,
              "antigos": _count, "parcial": _boolean, "idade_dias": _nullable_number}
_FIELDS = {
    "ts": _timestamp,
    "host_ok": _boolean,
    "estado": tuple(_STATES),
    "modo": {"limpar": _boolean, "dry_run": _boolean},
    "recursos": {
        "ram_livre_gb": _nullable_number, "ram_uso_pct": _percentage, "cpu_pct": _percentage,
        "vram_gb": _nullable_number, "vram_motivo": lambda value: value is None or _string(value),
        "disco": [{"unidade": _string, "livre_gb": _number}],
    },
    "contagens": {"processos": _count, "processos_sem_consulta": _count, "candidatos_limpeza": _count},
    "acoes": [{
        "categoria": _string, "pid": _positive_count, "nome": _string,
        "acao": ("candidato", "simular", "encerrar"), "justificativa": _string,
        "resultado": ("observado", "encerraria", "encerrado", "limite_excedido", "acesso_negado",
                      "condicao_mudou", "erro"),
        "recuperado_mb": _number,
    }],
    "recuperado": {"processos": _count, "ram_mb": _number},
    "anomalias": [{"codigo": _string, "severidade": ("info", "aviso", "critico"),
                   "resumo": _string, "qtd": _positive_count}],
    "relatado_apenas": {
        "temporarios": [_INVENTORY], "caches": [_INVENTORY],
        "worktrees": [{"caminho": _string, "idade_dias": _number, "alteracoes": _count}],
    },
}


def _validated_fields(report):
    """Keep individual valid fields and track whether the whole report is complete."""
    complete = True

    def read(value, rule):
        nonlocal complete
        if isinstance(rule, dict) and isinstance(value, dict):
            return {key: item for key, field in rule.items()
                    if (item := read(value.get(key, _MISSING), field)) is not _MISSING}
        if isinstance(rule, list) and isinstance(value, list):
            return [item for row in value if (item := read(row, rule[0])) is not _MISSING]
        if isinstance(rule, tuple):
            if value in rule:
                return value
        elif callable(rule) and rule(value):
            return value
        complete = False
        return _MISSING

    fields = read(report, _FIELDS)
    if "contagens" in fields:
        for key, value in report["contagens"].items():
            if read(value, _count) is not _MISSING:
                fields["contagens"][key] = value
    for key in ("desde", "resolvido_em"):
        if key in report:
            read(report[key], _timestamp)
    return fields, complete


def _project(report, exit_code):
    if not isinstance(report, dict):
        raise ValueError("relatório deve ser um objeto")
    if "v" not in report:
        raise ValueError("relatório sem versão")
    if type(report["v"]) is not int or report["v"] != 1:
        return _unavailable("Versão desconhecida do relatório de higiene.")

    fields, complete = _validated_fields(report)
    state = fields.pop("estado", None)
    if state is None or (exit_code == 1 and state != "alerta") or (exit_code == 2 and not complete):
        raise ValueError("relatório inválido para o resultado da coleta")

    fields["status"] = _STATES[state]
    if exit_code == 2 or (exit_code is None and fields.get("host_ok") is False):
        fields.update(status="attention", reason="Coleta incompleta do Agent Hub.")
    if "ts" in fields:
        fields["generated_at"] = _timestamp(fields.pop("ts"))

    resources = fields.get("recursos", {})
    if "disco" in resources:
        disks = resources.pop("disco")
        disk_free = min((row["livre_gb"] for row in disks if "livre_gb" in row), default=None)
        resources["menor_disco_livre_gb"] = disk_free
    if resources.get("vram_motivo") is not None:
        resources["vram_motivo"] = _text(resources["vram_motivo"])
    if "contagens" in fields:
        fields["contagens"] = {key: value for key, value in fields["contagens"].items()
                               if _code(key)}
    if "anomalias" in fields:
        anomalies = fields["anomalias"]
        fields["anomalias_total"] = sum(bool(row) for row in anomalies)
        fields["anomalias"] = [
            {**row, "resumo": _text(row["resumo"])} if "resumo" in row else row
            for row in anomalies if _code(row.get("codigo", ""))
        ][:5]
    if "acoes" in fields:
        fields["acoes"] = [
            {key: value for key, value in row.items()
             if key in {"acao", "resultado", "recuperado_mb"} or (key == "categoria" and _code(value))}
            for row in fields["acoes"] if "acao" in row or "resultado" in row
        ]
    for rows in fields.get("relatado_apenas", {}).values():
        for row in rows:
            row.pop("caminho", None)
        rows[:] = [row for row in rows if row]
    return fields


def _code(value):
    return re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value)


def _parse(content, *, exit_code=None):
    if len(content) > _MAX_BYTES:
        raise ValueError("relatório excede o limite de leitura")
    source = content.decode("utf-8-sig").strip()
    try:
        report = json.loads(source)
    except json.JSONDecodeError:
        if exit_code is None:
            raise
        # The Hub emits one JSON line. Tolerate diagnostic lines around it.
        for line in reversed(source.splitlines()):
            if line.lstrip().startswith("{"):
                try:
                    report = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(report, dict) and "v" in report:
                    break
        else:
            raise
    return _project(report, exit_code)


def _hub_source():
    root = Path(__file__).resolve().parents[2]
    configured = os.environ.get("LIA_AGENTHUB_ROOT")
    candidates = [Path(configured)] if configured else []
    if os.environ.get("LIA_TEST_SANDBOX") == "1":
        sandbox = Path(os.environ["LIA_TEST_ROOT"])
        if (not configured or not Path(os.path.abspath(configured)).is_relative_to(sandbox)
                or not Path(configured).resolve().is_relative_to(sandbox)):
            return None
    else:
        candidates.extend(parent / "Lia-AgentHub" for parent in root.parents)
    for candidate in candidates:
        src = candidate / "src"
        if src.is_absolute() and (src / _HUB_MODULE / "__main__.py").is_file():
            return src
    return None


def _hub_command(env):
    if os.name == "nt":
        launcher = engine_process.path_executable(_HUB_CLI, env)
    else:
        launcher = shutil.which(_HUB_CLI, path=env.get("PATH", ""))
    if launcher and Path(launcher).is_absolute():
        if env.get("LIA_TEST_SANDBOX") == "1" and Path(launcher).parent != Path(env["LIA_TEST_ROOT"]) / "bin":
            raise FileNotFoundError
        return [str(launcher), *_HUB_ARGS]
    if sys.executable and not getattr(sys, "frozen", False):
        flags = ["-E", "-P", "-B", "-X", "utf8"]
        installed = PathFinder.find_spec(_HUB_MODULE, [path for path in sys.path if Path(path).is_absolute()])
        source = _hub_source() if installed is None else None
        if env.get("LIA_TEST_SANDBOX") == "1" and source is None:
            raise FileNotFoundError
        if source:
            env["PYTHONPATH"] = str(source)
            flags.remove("-E")
        return [sys.executable, *flags, "-m", _HUB_MODULE, *_HUB_ARGS]
    raise FileNotFoundError


def _collect(env):
    """Limit the panel wait without terminating an in-flight Hub pass."""
    global _pending
    if _pending is not None and _pending.is_alive():
        raise subprocess.TimeoutExpired(_HUB_CLI, _TIMEOUT)
    command = _hub_command(env)
    process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    result = []

    def finish():
        try:
            with process:
                output = process.stdout.read(_MAX_BYTES + 1)
                # Drain excess output to let the collector finish without buffering it.
                while process.stdout.read(_MAX_BYTES):
                    pass
        except OSError:
            return
        result.append((process.returncode, output))

    _pending = threading.Thread(target=finish, daemon=True)
    _pending.start()
    _pending.join(_TIMEOUT)
    if _pending.is_alive():
        raise subprocess.TimeoutExpired(_HUB_CLI, _TIMEOUT)
    if not result:
        raise OSError
    return result[0]


def _read(report_path):
    try:
        if report_path:
            path = Path(report_path)
            if report_path.startswith(("\\\\", "//")) or not path.is_file():
                raise OSError
            with path.open("rb") as report:
                return _parse(report.read(_MAX_BYTES + 1))
        exit_code, output = _collect(engine_process.build_env())
        if exit_code not in {0, 1, 2} or (exit_code and not output.strip()):
            return _unavailable("O comando de higiene do Agent Hub falhou.")
        return _parse(output, exit_code=exit_code)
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
