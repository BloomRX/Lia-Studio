"""Orquestra os gates locais do Studio. Uso e contrato em docs/RUNNER-GATES.md."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from p05 import bench
from app.lia import engine_process
from app.lia.coord import policy, resources
from app.lia.env_contract import Profile, env_for, owner_guard

TEMP_LIMIT = 40
DIRECT = {
    "kernel": "test_kernel.py",
    "runtime_owner": "test_runtime_owner.py",
    "test_sandbox": "test_sandbox.py",
    "compat": "compat_versions.py",
    "history": "history.py",
}
NOT_RUN = "NAO-EXECUTADA"
ENV = "ambiente-comprovado"
UNKNOWN = "nao-classificada"
PRODUCT = "produto"
INCOMPLETE = "INCOMPLETO"
REQUIRED = "OBRIGATORIA"
OPTIONAL = "OPCIONAL"

# Apenas integrações com ferramentas reais. Uma suíte mista continua obrigatória.
OPTIONAL_SUITES = {
    "unreal_toolchain_containment": "LIA_TEST_UNREAL_CONTAINMENT_ROOT e LIA_TEST_UNREAL_TEMP"
                                    " (LPAC também requer LIA_TEST_UNREAL_TOOLCHAIN_LPAC=1)",
    "windows_msvc_containment": "LIA_TEST_MSVC_CONTAINMENT_ROOT, LIA_TEST_UNREAL_WINDOWS_KITS"
                                " e LIA_TEST_UNREAL_CONTAINMENT_ROOT",
    "unreal_mcp_live": "LIA_TEST_UNREAL_MCP_ROOT",
    "unreal_pie": "LIA_TEST_UNREAL_ROOT",
    "unreal_package": "LIA_TEST_UNREAL_ROOT",
}
BUILD_INPUTS = ("LIA_TEST_UNREAL_BUILD_CONTAINMENT=1, LIA_TEST_UNREAL_CONTAINMENT_ROOT"
                " e LIA_TEST_UNREAL_TEMP")
OPTIONAL_TESTS = {
    ("unreal_build_containment", "test_uht_requires_delegate_config_in_appcontainer"): BUILD_INPUTS,
    ("unreal_build_containment", "test_ubt_builds_project_dll_using_private_toolchain_in_appcontainer"):
        BUILD_INPUTS + ", LIA_TEST_UNREAL_MSVC_ROOT e LIA_TEST_UNREAL_WINDOWS_KITS",
    ("unreal_build_containment", "test_unreal_editor_dispatches_a_commandlet_in_appcontainer"):
        BUILD_INPUTS + " e LIA_TEST_UNREAL_EDITOR_CONTAINMENT=1",
    ("unreal_plugins", "test_editor_profile_changes_targets_resolved_by_ubt"): "LIA_TEST_UNREAL_PLUGIN_ROOT",
    ("unreal_development_resources", "test_installed_engine_metadata_without_starting_unreal"):
        "LIA_TEST_UNREAL_DEVELOPMENT_RESOURCES=1",
    ("headless", "test_headless_with_real_ubt_and_pie"): "LIA_TEST_UNREAL_ROOT",
    ("worker_engine", "test_native_unreal_worker_diagnoses_corrects_and_runs_pie"):
        "LIA_TEST_UNREAL_WORKER_ROOT e LIA_TEST_UNREAL_TEMP",
}


class Blocked(Exception):
    """Motivo seguro para o recibo, sem stderr nem ambiente do host."""


class EnvironmentFault(Blocked):
    """Falha de pré-requisito observada antes de lançar um teste."""


# Além da regra geral de skips, estas suítes exigem resumo positivo do unittest.
ALETHE_REQUIRED = frozenset(Path(path).stem.removeprefix("test_") for path in bench.ALETHE_SUITES)
TRUNCATED = "A saída desta verificação excedeu o limite de captura."  # aviso de verify_alpha


def literal(file, name):
    tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
    values = [ast.literal_eval(stmt.value) for stmt in tree.body if isinstance(stmt, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)]
    if len(values) != 1 or not values[0]:
        raise Blocked(f"inventário inválido em {file} ({name})")
    return values[0]


def inventory():
    # Ler sem importar testes ou instalar os hooks da bancada no coordenador.
    parts = literal("verify_alpha.py", "PARTS")
    plan = {f"part{i}": {"args": ["verify_alpha.py", "--part", str(i)], "keys": list(keys)}
            for i, (_, keys) in enumerate(parts, 1)}
    if any(not job["keys"] for job in plan.values()):
        raise Blocked("parte vazia")
    # O compilador .NET e o executável da fixture ficam fora da lista de
    # lançamentos da P05. A classe nativa usa um Job e TEMP exclusivos.
    plan["homologa_cli"] = {"args": ["tests/test_homologa_janela.py", "NativeCLI", "-v"]}
    for name, file in DIRECT.items():
        plan[name] = {"args": ["tests/p05/" + file, *([] if name == "history" else ["-v"])]}
    plan["history"]["red"] = [f"{ref} {case}" for ref in literal("tests/p05/bench.py", "HISTORY")
                              for case in literal("tests/p05/history.py", "CASES")]
    return plan


def external(value):
    if not value or not Path(value).is_absolute():
        raise Blocked("informe um caminho externo absoluto")
    path = Path(value).resolve()
    if path.is_relative_to(ROOT) or any((p / ".git").exists() for p in (path, *path.parents)):
        raise Blocked("diretório dentro de um repositório")
    return path


def base_receipt(path, head):
    """Anexo informativo da execução separada. Não importa o log bruto nem substitui checks."""
    try:
        data = json.loads(external(path).read_bytes().decode("utf-8-sig"), object_pairs_hook=policy._unique)
    except (OSError, ValueError, RecursionError) as exc:
        raise Blocked("recibo do Python base ilegível") from exc
    if type(data) is not dict or data.get("head") != head:
        raise Blocked("SHA ausente ou divergente no recibo do Python base")
    if (data.keys() != {"head", "python", "status", "ran", "skipped", "log_sha256"}
            or type(data["python"]) is not str or not re.fullmatch(r"3\.11\.\d+", data["python"])
            or data["status"] not in ("OK", "FAILED")
            or type(data["ran"]) is not int or type(data["skipped"]) is not int
            or not 0 <= data["skipped"] <= data["ran"] or not data["ran"]
            or type(data["log_sha256"]) is not str or not re.fullmatch("[0-9a-f]{64}", data["log_sha256"])):
        raise Blocked("recibo do Python base inválido")
    return data


def grant_user(folder):
    # A bancada rebaixa a integridade das pastas de trabalho (icacls /setintegritylevel),
    # o que exige WRITE_OWNER. O %TEMP% do usuario concede Controle Total a ele; uma raiz
    # fora do perfil so concede Modificar e os testes de AppContainer falham com codigo 5.
    # A pasta e exclusiva desta tentativa: o grant vale so para o usuario que a criou.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
    if not env.get("SYSTEMROOT"):
        raise EnvironmentFault("SYSTEMROOT ausente no ambiente do coordenador")
    system = Path(env["SYSTEMROOT"]) / "System32"
    who = subprocess.run([str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"], capture_output=True,
                         stdin=subprocess.DEVNULL, timeout=30, check=False, env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    sid = re.search(r'"(S-1-[0-9-]+)"', who.stdout.decode("ascii", "replace"))
    if who.returncode or not sid:
        raise EnvironmentFault("SID do usuario indisponivel")
    grant = subprocess.run([str(system / "icacls.exe"), str(folder), "/grant", f"*{sid[1]}:(OI)(CI)F"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=30, check=False, env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if grant.returncode:
        raise EnvironmentFault(f"TEMP: icacls /grant recusado (rc={grant.returncode}). Verifique WRITE_DAC "
                               "para conceder WRITE_OWNER herdável antes de /setintegritylevel.")


@contextmanager
def scratch(root):
    # mkdir exclusivo herda a ACL do pai no Windows, como em bench._temporary_root.
    folder = root / ("g" + secrets.token_hex(4))
    length = len(str(folder).encode("utf-16-le")) // 2
    if length > TEMP_LIMIT:
        raise EnvironmentFault(f"TEMP com {length} unidades UTF-16, limite {TEMP_LIMIT}")
    root.mkdir(parents=True, exist_ok=True)
    folder.mkdir()
    identity = folder.stat()
    try:
        if folder.resolve(strict=True) != folder:
            raise Blocked("TEMP redirecionado")
        # Sem AppData/Local no perfil isolado, o Windows PowerShell não acha a pasta local do
        # usuário, grava o cache de módulos na pasta atual e suja o worktree no meio do gate.
        (folder / "AppData/Local").mkdir(parents=True)
        grant_user(folder)
        probe = folder / ".write"
        probe.write_bytes(b"ok")
        probe.unlink()
        inherited = folder / ".acl"
        inherited.mkdir()
        try:
            bench.check_workspace_acl(inherited)
        except bench.Violation as exc:
            raise EnvironmentFault(str(exc)) from exc
        inherited.rmdir()
        yield folder
    finally:
        if folder.resolve() != folder or not os.path.samestat(identity, folder.stat()):
            raise Blocked("identidade do TEMP mudou")
        shutil.rmtree(folder)


@contextmanager
def exclusive():
    # A vida do handle delimita a reserva, mesmo após queda do coordenador.
    from ctypes import wintypes as wt
    from app.lia.windows_process_launch import bind
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    create = bind(kernel, "CreateMutexW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
    close = bind(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
    key = hashlib.sha256(os.fsencode(os.path.normcase(ROOT))).hexdigest()
    ctypes.set_last_error(0)
    handle = create(None, False, "Global\\LiaStudioGates-" + key)
    if not handle:
        raise Blocked("reserva do worktree indisponível")
    try:
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise Blocked("outro gate reservou o worktree")
        yield
    finally:
        close(handle)


def environment(folder, python, node, git):
    # Lista positiva. Nunca copiar o ambiente do coordenador para depois filtrá-lo.
    env = {k: os.environ[k] for k in (
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "OS",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE") if k in os.environ}
    if not env.get("SYSTEMROOT"):
        raise EnvironmentFault("SYSTEMROOT ausente no ambiente do coordenador")
    system = Path(env["SYSTEMROOT"]) / "System32"
    env["PATH"] = os.pathsep.join(map(str, (python.parent, node.parent, git.parent, system,
                                         system.parent, system / "WindowsPowerShell/v1.0")))
    for key in ("TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        env[key] = str(folder)
    return env


def alethe_option(job):
    """Canal só da verificação: o perfil TOOL não herda a variável e continua assim."""
    queue = os.environ.get("ALETHE_QUEUE_PY", "")
    if (set(job.get("keys", ())) & set(ALETHE_REQUIRED) and queue
            and Path(queue).is_absolute() and Path(queue).is_file()):
        return ["--alethe-queue=" + queue]
    return []


def query(argv, parent):
    env = env_for(Profile.GIT, parent, {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                                       "GIT_ALLOW_PROTOCOL": "file"})
    result = engine_process.run_command(list(map(str, argv)), cwd=ROOT, env=env, timeout=30)
    if result.returncode:
        raise Blocked(f"consulta recusada por {Path(argv[0]).name} (rc={result.returncode})")
    return result.stdout.decode("utf-8").strip()


def revision(git, env):
    prefix = [git, "--no-optional-locks", "-c", "core.fsmonitor=false"]
    head = query([*prefix, "rev-parse", "--verify", "HEAD"], env)
    if not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        raise Blocked("HEAD inválido")
    status = query([*prefix, "status", "--porcelain=v1", "--untracked-files=all",
                    "--ignore-submodules=none"], env)
    return {"head": head, "clean": not status}


def processes(env):
    # WMI filtra no provedor. Nenhuma linha de comando volta da consulta.
    # Comandos relativos sem raiz comprovada
    # bloqueiam por precaução. O mutex cobre a corrida entre dois orquestradores.
    shell = Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = r"""
$ErrorActionPreference = 'Stop'
$root = (Get-Location).Path.TrimEnd('\').Replace('[','[[]').Replace('_','[_]').Replace('%','[%]').Replace("'","\'")
$back = $root.Replace('\','\\') + '\\'
$slash = $root.Replace('\','/') + '/'
$here = "(CommandLine LIKE '%$back%' OR CommandLine LIKE '%$slash%')"
$python = "Name LIKE 'python%.exe'"
$gate = "(CommandLine LIKE '%verify[_]alpha.py%' OR CommandLine LIKE '%test[_]homologa[_]janela.py%')"
$kernel = "(CommandLine LIKE '%p05%test[_]kernel.py%' OR CommandLine LIKE '%p05%test[_]runtime[_]owner.py%' OR CommandLine LIKE '%p05%test[_]sandbox.py%' OR CommandLine LIKE '%p05%compat[_]versions.py%' OR CommandLine LIKE '%p05%history.py%')"
$engine = "(Name LIKE 'Godot%.exe' OR Name LIKE 'Unreal%.exe' OR Name='Unity.exe' OR (Name='dotnet.exe' AND CommandLine LIKE '%UnrealBuildTool%'))"
$relative = "(CommandLine LIKE '%[ ""]verify[_]alpha.py%' OR CommandLine LIKE '%[ ""].[/\\]verify[_]alpha.py%' OR CommandLine LIKE '%[ ""]tests[/\\]p05%' OR CommandLine LIKE '%[ ""].[/\\]tests[/\\]p05%' OR CommandLine LIKE '%[ ""]tests[/\\]test[_]homologa[_]janela.py%' OR CommandLine LIKE '%[ ""].[/\\]tests[/\\]test[_]homologa[_]janela.py%')"
function Measure-GateProcesses([string]$filter) {
    @(Get-CimInstance -Query "SELECT ProcessId FROM Win32_Process WHERE $filter").Count
}
$counts = @{
    verify_alpha = Measure-GateProcesses "$python AND $gate AND $here"
    kernel = Measure-GateProcesses "$python AND $kernel AND $here"
    engine = Measure-GateProcesses "$engine AND ($here OR ExecutablePath LIKE '$back%')"
    ambiguous = Measure-GateProcesses "$python AND ($gate OR $kernel) AND $relative AND NOT $here"
}
$counts | ConvertTo-Json -Compress
"""
    counts = json.loads(query([shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script], env))
    if (set(counts) != {"verify_alpha", "kernel", "engine", "ambiguous"}
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise Blocked("inventário de processos incompleto")
    return counts


# TOOL não herda opções de Python e Node. Aplicá-las só no filho isolado,
# sem alargar o contrato de ambiente do produto nem importar app no verificador.
BOOT = """import os, runpy, sys
os.environ.update(NODE_DISABLE_COMPILE_CACHE='1', PYTHONDONTWRITEBYTECODE='1',
                  GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='file')
if sys.argv[1].startswith('--alethe-queue='):
    os.environ['ALETHE_QUEUE_PY'] = sys.argv.pop(1).partition('=')[2]
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
PROBE = """import json, shutil, sys
print(json.dumps([sys.version.split()[0], sys.prefix, sys.base_prefix,
                  shutil.which('python'), shutil.which('node'), shutil.which('git')]))
"""


def check_tools(env, python, node, git):
    for exe in (python, node, git):
        if not exe.is_file():
            raise EnvironmentFault(f"executável ausente {exe.name}")
    version, prefix, base, *found = json.loads(query([python, "-I", "-B", "-c", PROBE], env))
    if (not version.startswith("3.11.") or Path(prefix) == Path(base)
            or Path(prefix).resolve() != python.parent.parent):
        raise Blocked("exigido venv Python 3.11")
    if [Path(p).resolve() if p else None for p in found] != [python, node, git]:
        raise Blocked("PATH divergente para Python, Node ou Git")
    node_version = query([node, "--version"], env)
    if not re.fullmatch(r"v\d+\.\d+\.\d+", node_version):
        raise Blocked("Node inválido")
    return {"python": version, "node": node_version, "git": query([git, "--version"], env)}


def capacity(sample, limits, requested):
    decision = resources.decision(sample, limits)
    if decision == "segurar":
        raise Blocked("recursos insuficientes ou desconhecidos")
    if decision == "reduzir":
        return 1
    spare = min(sample["ram_mib"] - limits.ram_mib, sample["commit_mib"] - limits.commit_mib)
    return min(requested, 1 + (spare - sample.get("reserved_mib", 0)) // limits.ram_mib)


def supervise(argv, parent, timeout, record):
    if reason := policy.child_issue({"argv": argv, "timeout_seconds": timeout}):
        raise Blocked(reason)
    out, err = bytearray(), bytearray()
    samples = record["samples"] = []
    start = time.monotonic()
    process = engine_process.start(argv, ROOT, env_for(Profile.TOOL, parent), unattended=False)

    def tick():
        elapsed = round(time.monotonic() - start, 2)
        if elapsed < (samples[-1]["s"] if samples else 0) + 2:
            return
        sample = resources.sample(ROOT)
        samples.append({"s": elapsed, "cpu_percent": sample["cpu_percent"],
                        "ram_mib": sample["ram_mib"], "commit_mib": sample["commit_mib"],
                        "locks": b"== C2 ==" in out and b"CHECK_RESULT locks " not in out})

    def stdout(chunk):
        out.extend(chunk)
        if "locks_end_s" not in record and b"CHECK_RESULT locks FAIL" in out:
            record["locks_end_s"] = round(time.monotonic() - start, 2)

    try:
        result = process.wait(timeout, on_tick=tick, on_stdout=stdout, on_stderr=err.extend,
                              require_eof=True)
        record["rc"] = result["exit_code"]
    except TimeoutError:
        record["timeout"] = "externo"
    except (OSError, RuntimeError) as exc:
        record["error"] = type(exc).__name__
    finally:
        process.close()
        record["duration_s"] = round(time.monotonic() - start, 2)
        record["job"] = process.resource_usage()
    return (out + b"\n" + err).decode("utf-8", "replace").replace("\r\n", "\n")


def covered(segment):
    """Suíte obrigatória: resumo final completo, N>0, OK sem skip e saída não truncada."""
    runs = re.findall(r"^Ran (\d+) tests? in [^\n]*\n\s*^(.*)$", segment, re.M)
    return (bool(runs) and int(runs[-1][0]) > 0 and runs[-1][1].strip() == "OK"
            and not re.search(r"\bskipped=\d+", segment) and TRUNCATED not in segment)


def skip_details(segment, key, total):
    # -v do unittest, TAP e repórter spec do Node. Os resumos continuam sendo
    # uma fonte independente quando faltam linhas individuais (logs antigos).
    entries = []
    description = None
    for line in segment.splitlines():
        match = (re.match(r"^\s*(.+?) \.\.\. skipped (.+)$", line)
                 or re.match(r"^\s*ok \d+ - (.+?) # SKIP\b\s*(.*)$", line, re.I)
                 or re.match(r"^\s*﹣ (.+?)(?: \([\d.]+ms\))?(?: # (.*))?$", line))
        if match:
            test, reason = match.groups()
            entries.append((description or test, (reason or "").strip("'\"") or "motivo não informado pelo teste"))
        # unittest pode imprimir a docstring entre a identificação e o resultado.
        if line.strip():
            description = line.strip() if re.fullmatch(r"\s*test\S* \([^)]+\)", line) else None
    missing = ("opt-in externo Unreal/MSVC sem detalhe na saída" if key in OPTIONAL_SUITES
               else "nome e motivo ausentes na saída")
    entries.extend((f"#{i}", missing) for i in range(len(entries) + 1, total + 1))
    details = []
    for test, reason in entries:
        method = test.partition(" ")[0].split(".")[-1]
        inputs = OPTIONAL_SUITES.get(key) or OPTIONAL_TESTS.get((key, method))
        detail = dict(test=test, reason=reason, requirement=OPTIONAL if inputs else REQUIRED)
        if inputs:
            detail["enable"] = (f"No Windows, fora da bancada, defina {inputs} e execute "
                                f"py -3.11 -B tests/test_{key}.py -v com a raiz e tests no PYTHONPATH")
        details.append(detail)
    return details


def suite_counts(segment, key="direct"):
    tests = re.findall(r"^Ran (\d+) tests? in ", segment, re.M)
    tests += re.findall(r"^(?:ℹ|#) tests (\d+)$", segment, re.M)
    skips = re.findall(r"^(?:OK|FAILED) \([^\n]*\bskipped=(\d+)", segment, re.M)
    skips += re.findall(r"^(?:ℹ|#) skipped (\d+)$", segment, re.M)
    details = skip_details(segment, key, sum(map(int, skips)))
    ran, skipped = sum(map(int, tests)), len(details)
    return dict(ran=ran, skipped=skipped, fully_skipped=ran > 0 and skipped == ran and TRUNCATED not in segment,
                requirement=OPTIONAL if key in OPTIONAL_SUITES else REQUIRED, skips=details)


def classify(job, log, record, cpu_limit, *, name="direct"):
    checks = re.findall(r"^CHECK_RESULT (\S+) (PASS|FAIL)$", log, re.M)
    failed = [key for key, state in checks if state == "FAIL"]
    tests = re.findall(r"^Ran (\d+) tests? in ", log, re.M)
    failures = sum(int(n) for line in re.findall(r"^FAILED \(.*\)$", log, re.M)
                   for n in re.findall(r"\b(?:failures|errors)=(\d+)", line)) if "keys" not in job else 0
    invalid, suites, start = [], {}, 0
    for found in re.finditer(r"^CHECK_RESULT (\S+) (PASS|FAIL)$", log, re.M):
        segment = log[start:found.start()]
        key = found.group(1)
        suites[key] = suite_counts(segment, key)
        if (key in ALETHE_REQUIRED and found.group(2) == "PASS"
                and not suites[key]["skipped"] and not covered(segment)):
            invalid.append(key)
        start = found.end()
    if "keys" not in job:
        suites = {name: suite_counts(log, name)}
    elif (tail := suite_counts(log[start:]))["skipped"]:
        suites["sem_suite"] = tail
    omitted = [key for key, counts in suites.items()
               if key in invalid or any(s["requirement"] == REQUIRED for s in counts["skips"])]
    record.update(ran=sum(map(int, tests)), checks=len(checks), FAIL=len(failed) + failures + len(invalid),
                  skipped=sum(s["skipped"] for s in suites.values()), suites=suites, failed=failed,
                  coverage_omitted=omitted)
    if "keys" in job:
        complete = ([k for k, _ in checks] == job["keys"]
                    and re.search(rf"^OK: parte {job['args'][-1]}/\d+ concluída\.", log, re.M)
                    and "NÃO EXECUTADO (Node.js" not in log)
    elif "red" in job:
        complete = re.findall(r"^(\S+ \S+) RED \(recorte histórico\)", log, re.M) == job["red"]
    else:
        complete = record["ran"] > 0 and len(re.findall(r"^OK(?: \(.*\))?$", log, re.M)) == len(tests)
    bad = re.findall(r"^(?:FAIL|ERROR|FAILED|AssertionError)\b.*", log, re.M)
    if record.get("error") or (record.get("job") or {}).get("job_active_processes") != 0:
        return UNKNOWN
    if invalid:
        return PRODUCT
    if TRUNCATED in log or ("0" in tests and not omitted):
        return PRODUCT if failed or bad else UNKNOWN
    if record["rc"] == 0 and complete and not record["FAIL"] and not bad and not record.get("timeout"):
        return INCOMPLETE if omitted else None
    # O erro precisa identificar o worker, a duração e a única checagem afetada.
    b20 = (record["rc"] == 1 and failed == ["locks"] and [k for k, _ in checks] == job.get("keys")
           and len(bad) == 2 and bad[0].startswith("ERROR: test_b20_policy_and_accounts ")
           and re.fullmatch(r"FAILED \(errors=1(?:, skipped=\d+)?\)", bad[1])
           and re.search(r"^subprocess\.TimeoutExpired: .*test_locks\.py.*--worker.*timed out after 180 seconds$",
                         log, re.M))
    if b20:
        record["timeout"] = "B20"
    if not omitted and (b20 or (record.get("timeout") == "externo" and not failed and not bad)):
        end = record.get("locks_end_s", 0) if b20 else record["duration_s"]
        window = [s for s in record["samples"] if 0 <= end - s["s"] <= 10 and (not b20 or s["locks"])]
        if len(window) >= 3 and all((s["cpu_percent"] or 0) >= cpu_limit for s in window[-3:]):
            record["proof"] = {"cpu_limit": cpu_limit, "samples": window[-3:]}
            return ENV
        return UNKNOWN
    return PRODUCT if failed or bad else UNKNOWN


def decide(row):
    attempts = row["attempts"]
    if not attempts:
        return
    first, last = attempts[0]["classification"], attempts[-1]["classification"]
    if last == INCOMPLETE and first in (INCOMPLETE, ENV):
        row.update(status=INCOMPLETE, classification=last)
    elif len(attempts) == 2 and last:
        row.update(status="FAIL", classification=PRODUCT)
    elif not last and first in (None, ENV):
        row.update(status="PASS", classification=first)
    else:
        row.update(status="FAIL", classification=first)


def attempt(name, job, options, tools, number, head):
    python = tools[0]
    timeout = options.part_timeout if "keys" in job else options.direct_timeout
    queue = alethe_option(job)
    argv = [str(python), "-I", "-B", "-X", "utf8"]
    if queue and options.coord_fixtures:
        argv.extend(["-X", f"lia_coord_fixtures={options.coord_fixtures}"])
    argv.extend(["-c", BOOT, *queue, *job["args"]])
    output = f"{name}.txt" if number == 1 else f"{name}.retry.txt"
    record = {"head": head, "argv": argv, "timeout_s": timeout, "rc": None,
              "output": output, "utc": datetime.now(timezone.utc).isoformat()}
    with scratch(options.temp_root) as folder:
        env = environment(folder, *tools)
        record["environment"] = {"TEMP": str(folder), "TMP": str(folder), "PATH": env["PATH"],
                                 "NODE_DISABLE_COMPILE_CACHE": "1"}
        log = supervise(argv, env, timeout, record)
        (options.evidence / output).write_text(log, encoding="utf-8")
        record["classification"] = classify(job, log, record, options.limits.cpu_percent, name=name)
    return record


def checkpoint(options, report, tools, stage):
    state = revision(tools[2], environment(options.evidence, *tools))
    report[stage] = state
    with (options.evidence / "HASH-TESTADO.txt").open("a", encoding="utf-8") as stream:
        stream.write(f"{stage} HEAD={state['head']} clean={state['clean']}\n")
    if not state["clean"] or ("before" in report and state["head"] != report["before"]["head"]):
        raise Blocked("worktree sujo ou HEAD divergente")


def preflight(options, tools, report, name, retry):
    info = {"next": name, "retry": retry, "utc": datetime.now(timezone.utc).isoformat()}
    report["preflight"].append(info)
    with scratch(options.temp_root) as folder:
        env = environment(folder, *tools)
        info["versions"] = check_tools(env, *tools)
        info["active"] = processes(env)
        if any(info["active"].values()):
            raise Blocked("gate ou engine ativo no worktree, ou comando relativo ambíguo")
        info["git"] = revision(tools[2], env)
        if info["git"] != report["before"]:
            raise Blocked("worktree sujo ou HEAD divergente antes da partida")
        snapshot = info["resources"] = resources.sample(ROOT)
        disks = info["free_mib"] = {
            "worktree": snapshot["disk_mib"], "temp": shutil.disk_usage(folder).free // 2**20,
            "evidence": shutil.disk_usage(options.evidence).free // 2**20,
        }
        snapshot["disk_mib"] = min(disks.values())
        slots = capacity(snapshot, options.limits, options.jobs)
        info["slots"] = slots if name in DIRECT and not retry else 1
    return info["slots"]


def save(folder, report):
    lines = [f"{report['status']} {report.get('reason', '')}".rstrip(), report["root"],
             subprocess.list2cmdline(report["command"])]
    totals = {REQUIRED: 0, OPTIONAL: 0}
    if base := report.get("base_receipt"):
        lines.append(f"Python base {base['python']} {base['status']} HEAD={base['head']} "
                     f"ran={base['ran']} skipped={base['skipped']} log_sha256={base['log_sha256']}")
    for name, row in report["parts"].items():
        label = row.get("classification")
        suffix = f" {label}" if label and label != row["status"] else ""
        lines.append(f"{name} {row['status']}{suffix}")
        for item in row["attempts"]:
            lines.append("  " + " ".join(f"{key}={item.get(key)}" for key in (
                "output", "rc", "ran", "checks", "FAIL", "skipped", "duration_s", "classification")))
            lines.append(f"  TEMP={item['environment']['TEMP']} timeout_s={item['timeout_s']}")
            for key, counts in item["suites"].items():
                flag = " [INTEIRAMENTE PULADA]" if counts["fully_skipped"] else ""
                lines.append(f"    {key} ran={counts['ran']} skipped={counts['skipped']}{flag} {counts['requirement']}")
                for skip in counts["skips"]:
                    totals[skip["requirement"]] += 1
                    hint = " | " + skip["enable"] if "enable" in skip else ""
                    lines.append(f"      {skip['requirement']} {skip['test']} | {skip['reason']}{hint}")
    report["skip_totals"] = totals
    lines.insert(1, f"Pulos nas tentativas | {REQUIRED}={totals[REQUIRED]} {OPTIONAL}={totals[OPTIONAL]}")
    for file, data in (("preflight.json", {k: v for k, v in report.items() if k != "parts"}),
                       ("resumo.json", report)):
        (folder / file).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "resumo.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "\n".join(lines)


def schedule(options, tools, plan, report):
    rows = report["parts"]
    pending = list(plan)
    if options.part:
        pending = list(dict.fromkeys(f"part{n}" for n in options.part))
        missing = [name for name in pending if name not in plan]
        if missing:
            rows.update({name: {"status": NOT_RUN, "attempts": []} for name in missing})
            raise Blocked("parte inexistente " + ", ".join(missing))
    while pending:
        name = pending[0]
        retry = bool(rows[name]["attempts"])
        slots = preflight(options, tools, report, name, retry)
        batch, pending = pending[:slots], pending[slots:]
        save(options.evidence, report)
        # Uma onda só contém testes diretos ou uma única parte oficial.
        # As repetições entram no início da fila depois da barreira.
        errors = []
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            tasks = {key: pool.submit(attempt, key, plan[key], options, tools,
                                      2 if retry else 1, report["before"]["head"]) for key in batch}
            for key, task in tasks.items():
                row = rows[key]
                if problem := task.exception():
                    row["error"] = type(problem).__name__
                    errors.append(problem)
                    continue
                record = task.result()
                row["attempts"].append(record)
                decide(row)
                if record.get("error") or (record.get("job") or {}).get("job_active_processes") != 0:
                    errors.append(Blocked(f"supervisão inconclusiva em {key}"))
        save(options.evidence, report)
        if errors:
            raise errors[0]
        if options.retry and not retry:
            pending[:0] = [key for key in batch if rows[key]["status"] == "FAIL"]


def run(options, plan):
    report = {"status": "RUNNING", "root": str(ROOT), "command": options.command,
              "limits": vars(options.limits), "preflight": [],
              "parts": {name: {"status": NOT_RUN, "attempts": []} for name in plan}}
    try:
        save(options.evidence, report)
        if os.name != "nt":
            raise Blocked("supervisão e medição de commit exigem Windows")
        git = shutil.which("git.exe")
        if not git:
            raise EnvironmentFault("executável ausente git.exe")
        tools = (options.venv.resolve() / "Scripts/python.exe", options.node.resolve(), Path(git).resolve())
        report["executables"] = [str(exe) for exe in tools]
        with exclusive():
            try:
                checkpoint(options, report, tools, "before")
                if options.base_receipt is not None:
                    report["base_receipt"] = base_receipt(options.base_receipt, report["before"]["head"])
                if options.coord_fixtures is not None:
                    options.coord_fixtures = external(options.coord_fixtures)
                    if not options.coord_fixtures.is_dir():
                        raise Blocked("diretório de fixtures da coordenação ausente")
                if not options.temp_root:
                    raise EnvironmentFault("raiz de TEMP vazia ou ausente")
                options.temp_root = external(options.temp_root)
                schedule(options, tools, plan, report)
            finally:
                checkpoint(options, report, tools, "after")
        states = {row["status"] for row in report["parts"].values()}
        if states == {"PASS"}:
            report["status"] = "PASS"
        elif NOT_RUN in states:
            report["reason"] = "cobertura incompleta"
        elif INCOMPLETE in states and "FAIL" not in states:
            report["status"] = INCOMPLETE
        else:
            report["status"] = "FAIL"
    except Blocked as exc:
        report["reason"] = str(exc)
        report["classification"] = ENV if isinstance(exc, EnvironmentFault) else UNKNOWN
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report["reason"] = f"falha de infraestrutura ({type(exc).__name__})"
        report["classification"] = UNKNOWN
    except KeyboardInterrupt:
        report["reason"] = "interrompido"
    if "reason" in report:
        report["status"] = "BLOCKED"
    return report


def main(argv=None):
    bench.utf8_output()
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", help="nova pasta absoluta fora de Git")
    parser.add_argument("--base-receipt", help="recibo JSON externo do Python base no mesmo SHA")
    parser.add_argument("--coord-fixtures", help="diretório externo de cópias de teste sanitizadas da coordenação")
    parser.add_argument("--temp-root", help="raiz absoluta curta fora de Git")
    parser.add_argument("--venv", type=Path, default=Path(sys.prefix))
    parser.add_argument("--node", type=Path, default=Path(shutil.which("node.exe") or "node.exe"))
    parser.add_argument("--part", action="append", type=int, help="diagnóstico parcial, bloqueia o verde")
    parser.add_argument("--jobs", type=int, choices=range(1, 6), default=1, help="somente testes diretos")
    parser.add_argument("--ram-mib", type=int, default=3072)
    parser.add_argument("--commit-mib", type=int, default=3072)
    parser.add_argument("--disk-mib", type=int, default=3072)
    parser.add_argument("--part-timeout", type=int, default=1500)
    parser.add_argument("--direct-timeout", type=int, default=900)
    parser.add_argument("--retry", action="store_true", help="autoriza uma repetição isolada por falha")
    parser.add_argument("--list", action="store_true", help="mostra o plano sem executar")
    parser.add_argument("--json", action="store_true")
    try:
        options = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code and "--json" in argv:
            print(json.dumps({"status": "BLOCKED", "reason": "argumentos inválidos"}))
            return 2
        raise
    try:
        plan = inventory()
        if options.list:
            print(json.dumps(plan, ensure_ascii=False) if options.json else "\n".join(plan))
            return 0
        options.command = [sys.executable, "-B", "tools/gate_runner.py", *argv]
        options.limits = resources.Limits(options.ram_mib, options.commit_mib, options.disk_mib)
        if min(options.part_timeout, options.direct_timeout) <= 0:
            raise Blocked("timeout inválido")
        options.evidence = external(options.evidence)
        options.evidence.mkdir(parents=True, exist_ok=False)
        # Processo de QA independente, sem abrir a raiz nem o perfil reais do Studio.
        owner_guard.arm(options.evidence / "projects", (), {}, "")
        report = run(options, plan)
        summary = save(options.evidence, report)
    except (Blocked, OSError, ValueError, SyntaxError) as exc:
        reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        report = {"status": "BLOCKED", "reason": reason}
        summary = "BLOCKED " + reason
    print(json.dumps(report, ensure_ascii=False) if options.json else summary)
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2, INCOMPLETE: 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
