"""Adapter Unreal supervisionado: descoberta, inspeção, build (UBT) e testes.

* Descoberta e inspeção são somente leitura (registro do Windows, Build.version,
  .uproject, Source/*.Target.cs, estado Git). Nada é executado.
* ``build`` e ``test`` executam binários da engine instalada, via Job Object
  (supervisão de tempo de vida, NÃO sandbox: o processo roda com as permissões do
  usuário). Como modificam Intermediate/Binaries/Saved, só rodam em projeto com o
  marcador ``.lia-disposable`` na raiz (fixture descartável). Um projeto real,
  como o Relatos em R0, é recusado até autorização explícita de R1.
* O resultado registra o que ocorreu (código de saída, contagem de erros/avisos);
  não promove QA, gate nem "jogo validado".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path

from . import editor_runs, engine_process, godot, godot_runs, validation_sessions
from .storage import StorageError

NAME = "unreal_runs.json"
DISPOSABLE_MARKER = ".lia-disposable"
ACTIONS = ("build", "test")
AUTOMATION_TIMEOUT_S = 20 * 60
CONFIGS = ("Development", "DebugGame", "Shipping", "Test", "Debug")
SAFE = re.compile(r"[A-Za-z0-9_.\-+]{1,128}")
FILTER = re.compile(r"[A-Za-z0-9_.\-+ ]{1,128}")
STATES = godot_runs.STATES
_active: dict[tuple, object] = {}
_lock = threading.Lock()

UBT_REL = Path("Engine/Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.exe")
CMD_REL = Path("Engine/Binaries/Win64/UnrealEditor-Cmd.exe")
EDITOR_REL = Path("Engine/Binaries/Win64/UnrealEditor.exe")
VERSION_REL = Path("Engine/Build/Build.version")


# ---------------------------------------------------------------- descoberta
def _registry_roots() -> list[tuple[str, str]]:
    """(rótulo, caminho) declarados no registro do Windows; sem verificar ainda."""
    if os.name != "nt":
        return []
    import winreg
    found: list[tuple[str, str]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds") as key:
            for i in range(64):
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                if isinstance(value, str):
                    found.append((name, value))
    except OSError:
        pass
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine",
                                0, winreg.KEY_READ | view) as key:
                for i in range(64):
                    try:
                        version = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, version) as sub:
                            found.append((version, winreg.QueryValueEx(sub, "InstalledDirectory")[0]))
                    except OSError:
                        break
        except OSError:
            continue
    return found


def read_install(root: str | Path, label: str = "") -> dict:
    """Confere uma pasta de engine pelo Build.version real e pelos binários."""
    base = Path(root)
    result = {"label": label, "root": str(base), "verified": False}
    try:
        data = json.loads((base / VERSION_REL).read_text(encoding="utf-8-sig"))
        result.update(version=f"{int(data['MajorVersion'])}.{int(data['MinorVersion'])}.{int(data['PatchVersion'])}",
                      changelist=int(data.get("Changelist", 0)), branch=str(data.get("BranchName", "")))
    except (OSError, ValueError, KeyError, TypeError):
        result["problem"] = "Build.version ausente ou inválido"
        return result
    result["tools"] = {k: (base / rel).is_file() for k, rel in
                       (("ubt", UBT_REL), ("editor_cmd", CMD_REL), ("editor", EDITOR_REL))}
    result["verified"] = all(result["tools"].values())
    return result


def discover_installs(extra_roots: list[str] | None = None) -> list[dict]:
    seen, installs = set(), []
    for label, root in [*_registry_roots(), *[("manual", r) for r in (extra_roots or [])]]:
        key = os.path.normcase(os.path.normpath(root))
        if key in seen:
            continue
        seen.add(key)
        installs.append(read_install(root, label))
    return installs


def _install_for(association: str, installs: list[dict]) -> dict | None:
    """Associa EngineAssociation ('5.9', GUID ou caminho) a uma instalação verificada."""
    for item in installs:
        if not item.get("verified"):
            continue
        if association in (item["label"], item["root"]) or (
                re.fullmatch(r"\d+\.\d+", association) and item["version"].startswith(association + ".")):
            return item
    return None


# ------------------------------------------------------------------ inspeção
def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def inspect_project(uproject: str, installs: list[dict] | None = None) -> dict:
    """Leitura somente: módulos, targets, plugins, engine associada e estado Git."""
    path = godot._local_path(Path(uproject))
    if path.suffix.casefold() != ".uproject" or not path.is_file():
        raise StorageError("selecione um arquivo .uproject local")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise StorageError(".uproject ilegível ou inválido") from exc
    if type(data) is not dict:
        raise StorageError(".uproject inválido")
    root = path.parent
    association = str(data.get("EngineAssociation", ""))
    installs = discover_installs() if installs is None else installs
    engine = _install_for(association, installs)
    targets = sorted(p.name[:-len(".Target.cs")] for p in (root / "Source").glob("*.Target.cs")) \
        if (root / "Source").is_dir() else []
    porcelain = _git(root, "status", "--porcelain")
    return {
        "project": path.stem, "uproject": str(path), "root": str(root),
        "engine_association": association,
        "engine": engine, "engine_found": engine is not None,
        "modules": [m.get("Name") for m in data.get("Modules", []) if isinstance(m, dict)],
        "plugins_enabled": sorted(p["Name"] for p in data.get("Plugins", [])
                                  if isinstance(p, dict) and p.get("Enabled") and "Name" in p),
        "targets": targets, "has_cpp": bool(targets),
        "git": {"branch": _git(root, "branch", "--show-current"),
                "head": _git(root, "rev-parse", "--short", "HEAD"),
                "dirty": None if porcelain is None else bool(porcelain)},
        "disposable": (root / DISPOSABLE_MARKER).is_file(),
        "engine_verified": False, "gameplay_verified": False,
    }


def workspace(storage, pid, *, installs=None):
    """Reabre o vínculo externo persistido pelo fluxo de editores do Studio."""
    config = editor_runs.get_config(storage, pid).get("unreal")
    if config is None:
        return {"binding": None, "project": None}
    return {"binding": config, "project": inspect_project(config["project_path"], installs)}


def _selected_project(storage, pid, data):
    if "revision" not in data:
        if "uproject" not in data:
            raise StorageError("informe um .uproject ou a revisão do projeto vinculado")
        return data["uproject"]
    if "uproject" in data:
        raise StorageError("selecione apenas uma origem para o .uproject")
    binding = editor_runs.get_config(storage, pid).get("unreal")
    if not binding or binding["revision"] != data["revision"]:
        raise StorageError("vínculo Unreal mudou; consulte o workspace e confirme novamente")
    return binding["project_path"]


# ------------------------------------------------------------------- comandos
def report_dir(uproject: Path, rid: str) -> Path:
    return uproject.parent / "Saved" / "LiaAutomation" / rid


def build_argv(engine: dict, uproject: Path, action: str, *, target: str = "",
               configuration: str = "Development", test_filter: str = "", rid: str = "x") -> list[str]:
    if action == "build":
        if not SAFE.fullmatch(target or "") or configuration not in CONFIGS:
            raise StorageError("target ou configuração inválidos")
        return [str(Path(engine["root"]) / UBT_REL), target, "Win64", configuration,
                f"-Project={uproject}", "-WaitMutex", "-NoHotReload"]
    if action == "test":
        if not FILTER.fullmatch(test_filter or ""):
            raise StorageError("filtro de testes inválido")
        return [str(Path(engine["root"]) / CMD_REL), str(uproject),
                f"-ExecCmds=Automation RunTests {test_filter}; Quit",
                "-unattended", "-nullrhi", "-nosplash", "-NoSound", "-stdout", "-FullStdOutLogOutput",
                f"-ReportExportPath={report_dir(uproject, rid)}"]
    raise StorageError("ação Unreal desconhecida")


def _require_disposable(info: dict) -> None:
    if not info["disposable"]:
        raise StorageError(
            "build/testes modificam Intermediate/Binaries/Saved; só em fixture descartável "
            f"(arquivo {DISPOSABLE_MARKER} na raiz). Projeto real permanece em R0 sem autorização de R1")
    if not info["engine_found"]:
        raise StorageError("engine associada ao .uproject não encontrada/verificada neste Windows")


# ------------------------------------------------------------------ execuções
_FIELDS = {"id", "action", "module_id", "task_id", "uproject", "target", "configuration",
           "test_filter", "engine_version", "state", "started_at", "finished_at", "result"}


def validate_entries(records) -> None:
    if type(records) is not list:
        raise StorageError("histórico Unreal inválido")
    seen = set()
    for r in records:
        if (type(r) is not dict or set(r) != _FIELDS or r["action"] not in ACTIONS
                or type(r["id"]) is not str or not validation_sessions.ID.fullmatch(r["id"])
                or r["id"] in seen or r["state"] not in STATES
                or type(r["uproject"]) is not str or not 0 < len(r["uproject"]) <= 4096):
            raise StorageError("registro Unreal inválido")
        seen.add(r["id"])


def _load(storage, pid):
    records = storage.read_structured(pid, NAME)
    validate_entries(records)
    return records


def _key(storage, pid, rid):
    return storage.projects_dir, pid, rid


def has_active(storage, pid) -> bool:
    with _lock:
        return any(k[:2] == (storage.projects_dir, pid) for k in _active)


def public_run(storage, pid, record, *, logs=False):
    with _lock:
        live = _active.get(_key(storage, pid, record["id"]))
    item = {**record, "status": record["state"] if live is not None or record["finished_at"] else "interrupted",
            "kind": "unreal-" + record["action"]}
    if record["result"] and not logs:
        item["result"] = {k: v for k, v in record["result"].items() if k not in ("stdout", "stderr")}
    if logs and live is not None and record["finished_at"] is None:
        partial = godot_runs._result("running", **live.snapshot())
        item["live"] = {k: partial[k] for k in ("stdout", "stderr", "truncated", "warnings", "errors")}
    return item


def list_runs(storage, pid, *, logs=False) -> list[dict]:
    with storage.stage_lock:
        return [public_run(storage, pid, record, logs=logs) for record in _load(storage, pid)]


def get_run(storage, pid, rid) -> dict:
    with storage.stage_lock:
        record = next((item for item in _load(storage, pid) if item["id"] == rid), None)
        if record is None:
            raise StorageError("execução Unreal não encontrada neste projeto")
        return public_run(storage, pid, record, logs=True)

def _evidence_bytes(path: Path, max_bytes: int) -> bytes | None:
    try:
        path = godot._local_path(path)
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
    except (OSError, StorageError):
        return None
    return raw if len(raw) <= max_bytes else None


def read_automation_report(directory: Path) -> dict | None:
    """Valida totais e estados do relatório da Unreal Automation."""
    raw = _evidence_bytes(directory / "index.json", 8 * 1024 * 1024)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    if type(data) is not dict or type(data.get("tests")) is not list:
        return None
    counters = ("succeeded", "succeededWithWarnings", "failed", "notRun", "inProcess")
    counts = {key: data.get(key, 0) for key in counters}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return None
    tests = data["tests"]
    if len(tests) != sum(counts.values()) or any(type(test) is not dict for test in tests):
        return None
    failures = [test for test in tests if test.get("state") == "Fail"]
    successes = sum(test.get("state") == "Success" for test in tests)
    passed = counts["succeeded"] + counts["succeededWithWarnings"]
    if len(failures) != counts["failed"] or successes != passed:
        return None
    return {"succeeded": passed, "failed": counts["failed"], "not_run": counts["notRun"],
            "in_process": counts["inProcess"], "total": len(tests),
            "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "failed_names": [str(test.get("fullTestPath") or test.get("testDisplayName") or "")[:256]
                             for test in failures[:20]]}

def run_evidence(record):
    """Projeta a evidência de Automation sem reclassificar o resultado salvo."""
    result = record["result"] or {}
    if record["action"] == "test":
        expected = result.get("automation") or {}
        path = report_dir(Path(record["uproject"]), record["id"]) / "index.json"
        origin, limit = "unreal-automation-report", 8 * 1024 * 1024
    else:
        expected = result.get("descriptor") or {}
        path = Path(record["uproject"])
        origin, limit = "unreal-build-project-reference", 256 * 1024
    digest, size = expected.get("sha256"), expected.get("bytes")
    integrity = "unavailable"
    if digest and size is not None:
        raw = _evidence_bytes(path, limit)
        if raw is not None:
            integrity = "intact" if (hashlib.sha256(raw).hexdigest(), len(raw)) == (digest, size) else "changed"
    return {"id": f"source-{record['id']}", "path": str(path), "kind": "file",
            "origin": origin, "integrity": integrity, "sha256": digest, "bytes": size,
            "recorded_at": record["finished_at"] or record["started_at"]}


def _build_prerequisite(records, run_id, info, module_id, task_id, descriptor):
    build = next((item for item in records if item["id"] == run_id), None)
    if (not build or build["action"] != "build" or build["state"] != "completed"
        or not build["finished_at"] or (build["result"] or {}).get("exit_code") != 0):
        raise StorageError("escolha um build UBT concluído com código de saída zero")
    if (os.path.normcase(build["uproject"]) != os.path.normcase(info["uproject"])
        or build["engine_version"] != info["engine"]["version"]
        or (build["module_id"], build["task_id"]) != (module_id, task_id)
        or (build["result"] or {}).get("descriptor") != descriptor
        or not build["target"].endswith("Editor")):
        raise StorageError("build incompatível com o projeto, o descritor, a engine ou a Task")
    return {"id": build["id"], "target": build["target"], "configuration": build["configuration"],
            "finished_at": build["finished_at"], "descriptor_sha256": descriptor["sha256"]}


def _finish(storage, pid, rid, output, failure=None, *, descriptor=None, prerequisite=None):
    with storage.stage_lock:
        records = _load(storage, pid)
        current = next((r for r in records if r["id"] == rid), None)
        if not current or current["finished_at"] is not None:
            raise StorageError("resultado terminal Unreal não pode ser alterado")
        if failure:
            state, result = "failed", godot_runs._result(failure)
        else:
            code_ = output["exit_code"]
            cancelled = (current["state"] == "cancellation_pending"
                         and code_ == engine_process.CANCEL_EXIT_CODE)
            state = "cancelled" if cancelled else "completed" if code_ == 0 else "failed"
            result = godot_runs._result("cancelled" if cancelled else
                                        "exit_zero" if code_ == 0 else "exit_nonzero", **output)
            if current["action"] == "test" and not cancelled:
                report = read_automation_report(report_dir(Path(current["uproject"]), rid))
                result["automation"] = report
                if report is not None and report["failed"]:
                    state = "failed"
                    result.update(code="tests_failed", validation_status="failed")
                elif state == "completed":
                    if report is None or not report["total"] or report["succeeded"] != report["total"]:
                        state = "failed"
                        result["code"] = ("no_report" if report is None else
                                          "no_tests_ran" if not report["total"] else "tests_incomplete")
                    else:
                        result["validation_status"] = "passed"
        if descriptor is not None:
            result["descriptor"] = descriptor
        if prerequisite is not None:
            result["build_prerequisite"] = prerequisite
        current.update(state=state, result=result,
                       finished_at=max(godot_runs._now(), current["started_at"]))
        validate_entries(records)
        storage.write_history(pid, NAME, records)
        return current


def _wait(storage, pid, rid, process, descriptor, prerequisite, timeout):
    output, failure = None, None
    try:
        output = process.wait(timeout=timeout)
    except TimeoutError:
        # O supervisor fecha o Job Object e libera a árvore antes de reportar timeout.
        failure = "timeout"
    except Exception:
        failure = "supervision_error"
    try:
        _finish(storage, pid, rid, output, failure, descriptor=descriptor, prerequisite=prerequisite)
    except (OSError, StorageError):
        pass
    finally:
        with _lock:
            _active.pop(_key(storage, pid, rid), None)


def run(storage, pid, data: dict, *, installs: list[dict] | None = None) -> dict:
    """Inicia build/test supervisionado. ``data``: action, uproject, module_id, task_id,
    target|test_filter, configuration, confirm."""
    if os.name != "nt":
        raise StorageError("build/testes Unreal exigem Studio em Windows")
    allowed = {"action", "uproject", "module_id", "task_id", "target", "configuration",
               "test_filter", "confirm", "revision", "build_run_id"}
    if (type(data) is not dict or set(data) - allowed or data.get("confirm") is not True
            or data.get("action") not in ACTIONS
            or any(type(data.get(k, "")) is not str for k in allowed - {"confirm"})):
        raise StorageError("confirme a ação Unreal e informe campos válidos")
    mid, tid = data.get("module_id", ""), data.get("task_id", "")
    godot_runs._validate_target(storage, pid, mid, tid)
    project_path = _selected_project(storage, pid, data)
    info = inspect_project(project_path, installs)
    _require_disposable(info)
    action = data["action"]
    build_run_id = data.get("build_run_id")
    if build_run_id is not None and (action != "test" or not validation_sessions.ID.fullmatch(build_run_id)):
        raise StorageError("build_run_id deve identificar um build anterior para a Automation")
    if action == "build" and data.get("target") not in info["targets"]:
        raise StorageError("selecione um target declarado pelo projeto Unreal")
    uproject = Path(info["uproject"])
    rid = uuid.uuid4().hex[:12]
    argv = build_argv(info["engine"], uproject, action, target=data.get("target", ""),
                      configuration=data.get("configuration") or "Development",
                      test_filter=data.get("test_filter", ""), rid=rid)
    with storage.stage_lock:
        entry = storage.get_entry(pid)
        if not entry or entry.get("archived"):
            raise StorageError("reabra o projeto antes de executar")
        _selected_project(storage, pid, data)  # revalida a revisão sob o lock de gravação
        if has_active(storage, pid):
            raise StorageError("encerre a execução Unreal ativa antes de iniciar outra")
        records = _load(storage, pid)
        descriptor = None
        prerequisite = None
        if action == "build" or build_run_id:
            raw = _evidence_bytes(uproject, 256 * 1024)
            if raw is None:
                raise StorageError("não foi possível registrar o descritor Unreal")
            descriptor = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
        if build_run_id:
            prerequisite = _build_prerequisite(records, build_run_id, info, mid, tid, descriptor)
        record = {"id": rid, "action": action, "module_id": mid, "task_id": tid,
                  "uproject": str(uproject), "target": data.get("target", ""),
                  "configuration": data.get("configuration") or "Development",
                  "test_filter": data.get("test_filter", ""),
                  "engine_version": info["engine"]["version"], "state": "running",
                  "started_at": godot_runs._now(), "finished_at": None, "result": None}
        records.append(record)
        validate_entries(records)
        storage.write_history(pid, NAME, records)
        try:
            process = engine_process.start(argv, uproject.parent, engine_process.build_env())
        except OSError:
            _finish(storage, pid, rid, None, "start_error", descriptor=descriptor, prerequisite=prerequisite)
            return list_runs(storage, pid)[-1]
        with _lock:
            _active[_key(storage, pid, rid)] = process
        timeout = AUTOMATION_TIMEOUT_S if action == "test" else None
        worker = threading.Thread(target=_wait, args=(storage, pid, rid, process, descriptor, prerequisite, timeout),
                                  daemon=True)
        try:
            worker.start()
        except RuntimeError:
            try:
                try:
                    process.cancel()
                finally:
                    process.wait(timeout=5)
            except (OSError, TimeoutError, RuntimeError):
                pass
            finally:
                with _lock:
                    _active.pop(_key(storage, pid, rid), None)
            failed = _finish(storage, pid, rid, None, "supervision_error",
                             descriptor=descriptor, prerequisite=prerequisite)
            return public_run(storage, pid, failed)
    return {k: record[k] for k in _FIELDS if k != "result"} | {"status": "running"}


def cancel(storage, pid, rid, data) -> dict:
    if data != {"confirm": True}:
        raise StorageError("confirme o cancelamento")
    with storage.stage_lock:
        records = _load(storage, pid)
        record = next((r for r in records if r["id"] == rid), None)
        with _lock:
            process = _active.get(_key(storage, pid, rid))
        if not record or record["finished_at"] is not None or process is None:
            raise StorageError("execução Unreal não está ativa no Studio")
        record["state"] = "cancellation_pending"
        storage.write_history(pid, NAME, records)
    try:
        process.cancel()
    except OSError as exc:
        raise StorageError("cancelamento não confirmado; consulte o estado") from exc
    return {"id": rid, "status": "cancellation_pending"}


def wait_for(storage, pid, rid, timeout=600) -> dict:
    """Utilitário de teste/CLI: aguarda o término e devolve o registro com logs."""
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        item = get_run(storage, pid, rid)
        if item["finished_at"]:
            return item
        time.sleep(0.5)
    raise TimeoutError("execução Unreal não terminou no prazo")
