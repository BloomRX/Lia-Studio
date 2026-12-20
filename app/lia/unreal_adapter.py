"""Adapter Unreal supervisionado: inspeção, UBT, Automation, pacote e playtest.

* Descoberta e inspeção são somente leitura (registro do Windows, Build.version,
  .uproject, Source/*.Target.cs, estado Git). Nada é executado.
* As operações executam binários locais via Job Object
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
import stat
import struct
import subprocess
import threading
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from .env_contract import Profile, env_for, redact
from . import editor_runs, engine_process, godot, godot_runs, snapshot_git, unreal_local_lfs, validation_sessions
from .editor_runs import UNREAL_FIXTURE_MARKER as DISPOSABLE_MARKER
from .storage import StorageError, _root_key, _validate_root
from .unreal_build_execution import BuildInputError
from .unreal_build_plan import _BuildPlanScope

NAME = "unreal_runs.json"
ACTIONS = ("build", "test", "package", "playtest")
MCP_TAGS_ACTION = "mcp-tags"
MCP_PLUGINS_ACTION = "mcp-plugins"
MCP_ADD_TAG_ACTION = "mcp-add-tag"
MCP_REPORTS = {
    MCP_TAGS_ACTION: ("tag_read", "mcp_tags_read", 64 * 1024),
    MCP_PLUGINS_ACTION: ("plugin_observation", "mcp_plugins_read", 2 * 1024 * 1024),
    MCP_ADD_TAG_ACTION: ("tag_write", "mcp_tag_added", 64 * 1024),
}
BUILD_TIMEOUT_S = 60 * 60
AUTOMATION_TIMEOUT_S = 20 * 60
AUTOMATION_REPORT_LIMIT = 8 * 1024 ** 2
PACKAGE_TIMEOUT_S = 25 * 60
PLAYTEST_LOG_LIMIT = 8 * 1024 ** 2
EDITOR_METADATA_LIMIT = 2 * 1024 ** 2
EDITOR_ARTIFACT_LIMIT = 4 * 1024 ** 3
EDITOR_ARTIFACT_COUNT = 512
EDITOR_ARTIFACT_SCHEMA = 3
EDITOR_BASELINE_ENTRIES = 8192
_PLUGIN_NON_DISCOVERY = {"binaries", "build", "config", "content", "deriveddatacache",
                         "intermediate", "resources", "saved", "source", ".git"}
CONFIGS = ("Development", "DebugGame", "Shipping", "Test", "Debug")
SAFE = re.compile(r"[A-Za-z0-9_.\-+]{1,128}")
FILTER = re.compile(r"[A-Za-z0-9_.\-+ ]{1,128}")
GIT_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
STATES = godot_runs.STATES
_active: dict[tuple, object] = {}
_lock = threading.Lock()
_prepared_roots: set[Path] = set()
_PREPARED_MARKER = ".lia-appcontainer-active"
_PREPARED_LOCK = ".lia-appcontainer-lock"
_PREPARED_PROTOCOL = b"1\n"


@dataclass(frozen=True)
class _PreparedBuildInputs:
    scope: _BuildPlanScope
    compiler_version: str
    windows_sdk_version: str

UAT_REL = Path("Engine/Binaries/DotNET/AutomationTool/AutomationTool.exe")
UBT_REL = Path("Engine/Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.exe")
CMD_REL = Path("Engine/Binaries/Win64/UnrealEditor-Cmd.exe")
EDITOR_REL = Path("Engine/Binaries/Win64/UnrealEditor.exe")
EDITOR_MODULES_REL = EDITOR_REL.with_suffix(".modules")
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
    result["package_available"] = (base / UAT_REL).is_file()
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
def _git(cwd: Path, *args: str, guarded=False) -> str | None:
    try:
        if guarded:
            out = snapshot_git.command(cwd, "--no-optional-locks", *args, timeout=15)
        else:
            out = engine_process.run_command(
                ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(cwd), *args],
                env=env_for(Profile.GIT, os.environ, {"GIT_TERMINAL_PROMPT": "0"}), timeout=15)
    except (OSError, subprocess.SubprocessError, StorageError):
        return None
    return out.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n").strip() if out.returncode == 0 else None


def _source_checkpoint(uproject, *, guarded=False):
    status = _git(uproject.parent, "status", "--porcelain=v2", "--branch", "--untracked-files=normal",
                  "--ignore-submodules=none", "--", ".", guarded=guarded)
    git = None
    if status is not None:
        lines = status.splitlines()
        head = next((line.removeprefix("# branch.oid ") for line in lines if line.startswith("# branch.oid ")), "")
        branch = next((line.removeprefix("# branch.head ") for line in lines if line.startswith("# branch.head ")), "")
        if GIT_COMMIT.fullmatch(head) and 0 < len(branch) <= 512:
            git = {"commit": head, "branch": None if branch == "(detached)" else branch,
                   "dirty": any(not line.startswith("# ") for line in lines)}
    raw = _evidence_bytes(uproject, 256 * 1024)
    return {"git": git, "descriptor_sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
            "descriptor_bytes": len(raw) if raw is not None else None}


def _source_comparison(start, finish):
    start_git, finish_git = start["git"], finish["git"]
    start_hash, finish_hash = start["descriptor_sha256"], finish["descriptor_sha256"]
    if start_hash and finish_hash and start_hash != finish_hash:
        return "changed"
    if start_git and finish_git:
        if any(start_git[field] != finish_git[field] for field in ("commit", "branch", "dirty")):
            return "changed"
        if start_hash and finish_hash and not start_git["dirty"]:
            return "matching_clean_checkpoints"
        return "unconfirmed"
    return "unavailable"


def inspect_project(uproject: str, installs: list[dict] | None = None, *, guarded_git=False) -> dict:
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
    porcelain = _git(root, "status", "--porcelain", guarded=guarded_git)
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
        "disposable": editor_runs.is_unreal_fixture(root),
        "engine_verified": False, "gameplay_verified": False,
    }


def workspace(storage, pid, *, installs=None):
    """Reabre o vínculo externo persistido pelo fluxo de editores do Studio."""
    config = editor_runs.get_config(storage, pid).get("unreal")
    if config is None:
        return {"binding": None, "project": None}
    project = inspect_project(config["project_path"], installs)
    project["package_targets"] = [target for target in project["targets"] if _is_game_target(project, target)]
    return {"binding": config, "project": project}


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


def package_dir(uproject: Path, rid: str) -> Path:
    return uproject.parent / "Saved" / "LiaPackages" / rid


def playtest_dir(uproject: Path, rid: str) -> Path:
    return uproject.parent / "Saved" / "LiaPlaytests" / rid


def _package_root(record):
    return package_dir(Path(record["uproject"]), record["id"]) / "Windows"


def _package_executable(record):
    return (_package_root(record) / Path(record["uproject"]).stem / "Binaries" / "Win64"
            / (record["target"] + ".exe"))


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
                *editor_runs.UNATTENDED_UNREAL, "-stdout", "-FullStdOutLogOutput",
                f"-ReportExportPath={report_dir(uproject, rid)}"]
    if action == "package":
        if configuration != "Development" or not SAFE.fullmatch(target or ""):
            raise StorageError("empacotamento exige target Game e configuração Development")
        if not engine.get("package_available"):
            raise StorageError("AutomationTool.exe indisponível nesta instalação Unreal")
        output = package_dir(uproject, rid)
        return [str(Path(engine["root"]) / UAT_REL), "BuildCookRun", f"-project={uproject}",
                f"-target={target}", "-platform=Win64", "-clientconfig=Development",
                "-build", "-cook", "-stage", "-pak", "-package", "-archive",
                f"-archivedirectory={output}", "-unattended", "-nop4", "-nosubmit",
                "-NoCompile", "-utf8output"]
    raise StorageError("ação Unreal desconhecida")


def worker_snapshot(root, agent_run_id, tree):
    if not validation_sessions.ID.fullmatch(agent_run_id) or not GIT_COMMIT.fullmatch(tree):
        raise StorageError("identidade do snapshot de worker inválida")
    # Keep UBT's redirected Win32 paths short. The record and detached Git tree
    # still carry the complete identities, which the adapter verifies at launch.
    key = hashlib.sha256(f"{agent_run_id}/{tree}".encode("ascii")).hexdigest()[:20]
    return root / "work" / key / "project"


def _require_disposable(info: dict, approved_worktree=None) -> None:
    root = Path(info["root"])
    if approved_worktree is not None:
        if godot._local_path(root) != approved_worktree:
            raise StorageError("o descritor Unreal está fora do worktree aprovado")
        descriptor = Path(info["uproject"])
        try:
            data = json.loads(descriptor.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise StorageError("descritor Unreal inválido no worktree aprovado") from exc
        if type(data) is not dict:
            raise StorageError("descritor Unreal inválido no worktree aprovado")
        for key in ("AdditionalPluginDirectories", "AdditionalRootDirectories"):
            entries = data.get(key, [])
            if type(entries) is not list or any(type(path) is not str or not path.strip() for path in entries):
                raise StorageError(f"{key} inválido no descritor Unreal")
            for path in entries:
                folder = godot._local_path(root / path) if not Path(path).anchor else None
                if folder is None or not folder.is_relative_to(root) or not folder.is_dir():
                    raise StorageError(f"{key} deve apontar para diretórios internos ao worktree aprovado")
        for leaf in ("Binaries", "Intermediate", "Saved", "Saved/LiaAutomation", "DerivedDataCache"):
            output = root / leaf
            if os.path.lexists(output) and not godot._local_path(output).is_dir():
                raise StorageError("diretório de saída Unreal inválido no worktree aprovado")
    elif not editor_runs.is_unreal_fixture(root):
        raise StorageError(
            "operações Unreal modificam Intermediate/Binaries/Saved; só em fixture descartável "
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
        if (type(r) is not dict or set(r) != _FIELDS or r["action"] not in (*ACTIONS, *MCP_REPORTS)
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


def active_paths(storage, pid):
    with _lock:
        ids = {key[2] for key in _active if key[:2] == (storage.projects_dir, pid)}
    return [Path(item["uproject"]).parent for item in _load(storage, pid) if item["id"] in ids] if ids else []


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


def _decode_automation_report(raw: bytes) -> dict | None:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    if type(data) is not dict or type(data.get("tests")) is not list:
        return None
    return data


def automation_report_tests(record: dict, expected: dict) -> list | None:
    """Read details from the same report bytes that produced the recorded verdict."""
    path = report_dir(Path(record["uproject"]), record["id"]) / "index.json"
    raw = _evidence_bytes(path, AUTOMATION_REPORT_LIMIT)
    if (raw is None or len(raw) != expected.get("bytes")
            or hashlib.sha256(raw).hexdigest() != expected.get("sha256")):
        return None
    data = _decode_automation_report(raw)
    return data["tests"] if data is not None else None


def read_automation_report(directory: Path) -> dict | None:
    """Valida totais e estados do relatório da Unreal Automation."""
    raw = _evidence_bytes(directory / "index.json", AUTOMATION_REPORT_LIMIT)
    if raw is None or (data := _decode_automation_report(raw)) is None:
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

def _packaged_artifact(record):
    """Checks the expected Win64 archive without opening it or trusting UAT stdout."""
    directory = _package_root(record)
    project = Path(record["uproject"]).stem
    executable = _package_executable(record)
    paks = directory / project / "Content" / "Paks"
    try:
        executable = godot._local_path(executable)
        blocks = godot._local_path(paks)
        cooked = []
        total_bytes = 0
        for item in blocks.iterdir():
            if item.suffix.casefold() in (".pak", ".utoc", ".ucas"):
                file = godot._local_path(item)
                if file.is_file() and file.stat().st_size:
                    if len(cooked) >= 64:
                        return None
                    remaining = 16 * 1024 ** 3 - total_bytes
                    digest, size = _binary_digest(file, limit=min(4 * 1024 ** 3, remaining))
                    total_bytes += size
                    cooked.append({"name": file.name, "sha256": digest, "bytes": size})
        names = {item["name"].casefold() for item in cooked}
        indexes = {name[:-5] for name in names if name.endswith(".utoc")}
        pairs_complete = all(base + ".ucas" in names for base in indexes)
        if (not pairs_complete or not (indexes or any(name.endswith(".pak") for name in names))
            or not executable.is_file() or not executable.stat().st_size):
            return None
        with executable.open("rb") as stream:
            if stream.read(2) != b"MZ":
                return None
        digest, size = _binary_digest(executable)
    except (StorageError, OSError):
        return None
    cooked.sort(key=lambda item: item["name"])
    return {"path": str(executable), "sha256": digest, "bytes": size,
            "cooked_containers": [item["name"] for item in cooked],
            "container_hashes": cooked, "platform": "Win64"}


def _binary_identity(info):
    # Windows adds execute bits from the filename in lstat, but not from a handle in fstat.
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns


def _require_editor_dll(stream, size):
    dos = stream.read(64)
    if len(dos) != 64 or dos[:2] != b"MZ":
        raise StorageError("binário Editor sem cabeçalho DOS válido")
    offset, = struct.unpack_from("<I", dos, 60)
    if not 64 <= offset <= 1024 ** 2:
        raise StorageError("posição do cabeçalho PE inválida")
    stream.seek(offset)
    pe = stream.read(26)
    if (len(pe) != 26 or pe[:4] != b"PE\0\0" or pe[4:6] != b"\x64\x86"
            or pe[24:26] != b"\x0b\x02"):
        raise StorageError("binário Editor sem cabeçalho PE32+ AMD64")
    optional_size, characteristics = struct.unpack_from("<HH", pe, 20)
    sections, = struct.unpack_from("<H", pe, 6)
    if (not 1 <= sections <= 96 or optional_size < 112
            or offset + 24 + optional_size + sections * 40 > size):
        raise StorageError("cabeçalhos do binário Editor incompletos")
    if (characteristics & 0x2002) != 0x2002:
        raise StorageError("binário Editor sem atributo de DLL executável")
    stream.seek(0)


def _binary_digest(path, *, limit=1024 ** 3, editor_dll=False):
    path = godot._local_path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        raise StorageError("artefato inválido ou acima do limite de evidência")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        if _binary_identity(before) != _binary_identity(os.fstat(stream.fileno())):
            raise StorageError("artefato mudou durante a abertura")
        if editor_dll:
            _require_editor_dll(stream, before.st_size)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            if size > limit:
                raise StorageError("artefato acima do limite de evidência")
            digest.update(block)
        if _binary_identity(before) != _binary_identity(os.fstat(stream.fileno())):
            raise StorageError("artefato mudou durante a leitura")
    after = godot._local_path(path).lstat()
    if size != before.st_size or godot._signature(before) != godot._signature(after):
        raise StorageError("artefato mudou durante a leitura")
    return digest.hexdigest(), size


def _editor_receipt(uproject, target):
    return uproject.parent / "Binaries" / "Win64" / f"{target}.target"


def _editor_metadata(path):
    raw = _evidence_bytes(path, EDITOR_METADATA_LIMIT)
    if not raw:
        raise StorageError("metadados do Editor indisponíveis")
    data = json.loads(raw.decode("utf-8-sig"))
    if type(data) is not dict:
        raise StorageError("metadados do Editor inválidos")
    return data, hashlib.sha256(raw).hexdigest()


def _editor_product_paths(receipt, root):
    products = receipt.get("BuildProducts")
    if type(products) is not list or not 1 <= len(products) <= 8192:
        raise StorageError("BuildProducts inválido no recibo UBT")
    artifacts = set()
    for product in products:
        value = product.get("Path") if type(product) is dict else None
        if type(value) is not str or not 1 <= len(value) <= 4096:
            raise StorageError("caminho de BuildProducts inválido")
        value = value.replace("\\", "/")
        if not value.lower().endswith((".dll", ".modules")):
            continue
        if value.lower().endswith(".dll") and product.get("Type") != "DynamicLibrary":
            raise StorageError("DLL sem tipo DynamicLibrary no recibo UBT")
        if value.startswith("$(EngineDir)/") and ".." not in Path(value).parts:
            continue  # The linked engine installation is outside the worker snapshot.
        path = root / value.removeprefix("$(ProjectDir)/")
        if not path.is_relative_to(root) or ".." in path.parts or "$(" in path.as_posix():
            raise StorageError("artefato do Editor fora do snapshot")
        artifacts.add(path)
        if len(artifacts) > EDITOR_ARTIFACT_COUNT:
            raise StorageError("build Editor acima do limite de artefatos")
    return artifacts


def _editor_engine_evidence(root):
    """Identify the installed Win64 Editor map eligibility checked by the module loader."""
    try:
        root = godot._local_path(Path(root))
        version, _ = _editor_metadata(root / VERSION_REL)
        numbers = tuple(version.get(key) for key in ("MajorVersion", "MinorVersion", "PatchVersion", "Changelist"))
        if any(type(value) is not int or value < 0 for value in numbers):
            return None
        path = root / EDITOR_MODULES_REL
        manifest, digest = _editor_metadata(path)
        build_id, modules = manifest.get("BuildId"), manifest.get("Modules")
        if (type(build_id) is not str or not 1 <= len(build_id) <= 256 or build_id != build_id.strip()
                or type(modules) is not dict or not modules or len(modules) > 8192
                or _binary_digest(path, limit=EDITOR_METADATA_LIMIT)[0] != digest):
            return None
        return {"root": str(root), "version": ".".join(map(str, numbers[:3])), "changelist": numbers[3],
                "build_id": build_id, "modules_sha256": digest}
    except (OSError, StorageError, TypeError, ValueError, RecursionError):
        return None


def _editor_artifacts(uproject, target, configuration, engine):
    """Fingerprint the snapshot's UBT receipt, local build products and eligible loader maps."""
    if not isinstance(target, str) or not SAFE.fullmatch(target) or not target.endswith("Editor"):
        return None
    try:
        uproject = godot._local_path(Path(uproject))
        root = uproject.parent
        receipt_path = _editor_receipt(uproject, target)
        receipt, receipt_hash = _editor_metadata(receipt_path)
        if (receipt.get("TargetName"), receipt.get("Platform"), receipt.get("Configuration"),
                receipt.get("TargetType")) != (target, "Win64", configuration, "Editor"):
            return None
        project = receipt.get("Project")
        version = receipt.get("Version")
        build_id = version.get("BuildId") if type(version) is dict else None
        if (type(project) is not str or not 1 <= len(project) <= 4096
                or Path(project) != Path(os.path.relpath(uproject, receipt_path.parent))
                or build_id != engine["build_id"]):
            return None
        artifacts = _editor_product_paths(receipt, root)
        dlls = {path for path in artifacts if path.suffix.lower() == ".dll"}
        modules = ({path for path in artifacts if path.suffix.lower() == ".modules"}
                   | {path.with_name("UnrealEditor.modules") for path in dlls
                      if path.name.lower().startswith("unrealeditor-")})
        metadata_hashes = {receipt_path: receipt_hash}
        mapped = set()
        if not modules or not dlls or len(modules) + len(dlls) + 1 > EDITOR_ARTIFACT_COUNT:
            return None
        for path in modules:
            manifest, metadata_hashes[path] = _editor_metadata(path)
            entries = manifest.get("Modules")
            if (manifest.get("BuildId") != build_id or type(entries) is not dict
                    or not entries or len(entries) > EDITOR_ARTIFACT_COUNT):
                return None
            for name in entries.values():
                if (type(name) is not str or not 1 <= len(name) <= 255 or name != Path(name).name
                        or path.with_name(name) not in dlls):
                    return None
                mapped.add(path.with_name(name).relative_to(root).as_posix())
        files, total = [], 0
        for path in sorted(dlls | modules | {receipt_path}):
            limit = EDITOR_METADATA_LIMIT if path in metadata_hashes else 1024 ** 3
            digest, size = _binary_digest(path, limit=min(limit, EDITOR_ARTIFACT_LIMIT - total), editor_dll=path in dlls)
            if not size or (path in metadata_hashes and digest != metadata_hashes[path]):
                return None
            files.append({"path": path.relative_to(root).as_posix(), "sha256": digest, "bytes": size})
            total += size
        combined = json.dumps({"engine": engine, "files": files}, ensure_ascii=True, sort_keys=True,
                              separators=(",", ":")).encode("ascii")
        return {"schema_version": EDITOR_ARTIFACT_SCHEMA, "receipt": receipt_path.relative_to(root).as_posix(),
                "engine": engine, "modules": sorted(mapped), "files": files, "bytes": total,
                "sha256": hashlib.sha256(combined).hexdigest()}
    except (OSError, StorageError, ValueError, RecursionError):
        return None


def _editor_baseline(uproject):
    """Read generated DLLs in bounded project and plugin output directories before UBT."""
    project, _ = _editor_metadata(uproject)
    root = uproject.parent
    output_dirs = {root / "Binaries/Win64"}
    pending = [root / "Plugins", root / "Mods",
               *(root / value for value in project.get("AdditionalPluginDirectories", []))]
    visited = set()
    remaining = EDITOR_BASELINE_ENTRIES
    while pending:
        directory = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            directory.lstat()
        except FileNotFoundError:
            continue
        directory = godot._local_path(directory)
        if not directory.is_relative_to(root) or directory == root:
            raise StorageError("pasta de plugins fora do escopo do snapshot")
        children, plugin = [], False
        with os.scandir(directory) as entries:
            for entry in entries:
                remaining -= 1
                if remaining < 0:
                    raise StorageError("busca de saídas Editor acima do limite")
                if entry.name.lower().endswith(".uplugin"):
                    plugin = True
                elif entry.name.lower() not in _PLUGIN_NON_DISCOVERY and entry.is_dir(follow_symlinks=False):
                    children.append(Path(entry.path))
        if plugin:
            output_dirs.add(directory / "Binaries/Win64")
        else:
            pending.extend(children)

    files, bytes_left = {}, EDITOR_ARTIFACT_LIMIT
    for folder in output_dirs:
        try:
            folder.lstat()
        except FileNotFoundError:
            continue
        folder = godot._local_path(folder)
        with os.scandir(folder) as entries:
            for entry in entries:
                remaining -= 1
                if remaining < 0 or len(files) >= EDITOR_ARTIFACT_COUNT:
                    raise StorageError("busca de saídas Editor acima do limite")
                if entry.name.lower().endswith(".dll"):
                    path = Path(entry.path)
                    digest, count = _binary_digest(path, limit=min(bytes_left, 1024 ** 3))
                    files[path] = digest
                    bytes_left -= count
    return output_dirs, files


def _editor_module_changed(uproject, manifest, baseline):
    output_dirs, previous = baseline
    for file in manifest["files"]:
        if file["path"] in manifest["modules"]:
            path = uproject.parent / file["path"]
            if path.parent in output_dirs and previous.get(path) != file["sha256"]:
                return True
    return False


def _same_verified_editor_build(records, current, initial, manifest):
    source = initial["source_provenance"]
    scope = ("agent_run_id", "technical_approval", "descriptor")
    identity = ("module_id", "task_id", "target", "configuration", "engine_version")
    engine = ("engine_root", "engine_changelist")
    checkpoint = source["start"]
    for record in reversed(records):
        result = record["result"] or {}
        prior_source = result.get("source_provenance") or {}
        if (record["action"] == "build" and record["finished_at"] and record["state"] == "completed"
                and result.get("exit_code") == 0 and result.get("worker_editor_evidence") is True
                and Path(record["uproject"]) == Path(current["uproject"])
                and all(record[key] == current[key] for key in identity)
                and all(result.get(key) == initial.get(key) for key in scope)
                and all(prior_source.get(key) == source[key] for key in engine)
                and prior_source.get("comparison") == "matching_clean_checkpoints"
                and prior_source.get("start") == prior_source.get("finish") == checkpoint
                and result.get("editor_artifacts") == manifest):
            return record["id"]
    return None


def _editor_artifact_integrity(uproject, target, configuration, expected):
    if not expected or expected.get("schema_version") != EDITOR_ARTIFACT_SCHEMA:
        return "unavailable"
    engine = expected.get("engine") or {}
    observed = _editor_engine_evidence(engine.get("root"))
    if observed is None:
        return "unavailable"
    if observed != engine:
        return "changed"
    current = _editor_artifacts(uproject, target, configuration, observed)
    return "unavailable" if current is None else "intact" if current == expected else "changed"


def editor_artifact_integrity(build):
    """Revalidate a worker build's persisted evidence without changing its result."""
    expected = (build.get("result") or {}).get("editor_artifacts")
    return _editor_artifact_integrity(build["uproject"], build["target"], build["configuration"], expected)


def _test_editor_integrity(uproject, prerequisite):
    expected = prerequisite.get("editor_artifacts")
    if not expected or prerequisite.get("editor_artifacts_sha256") != expected.get("sha256"):
        return "unavailable"
    return _editor_artifact_integrity(uproject, prerequisite["target"], prerequisite["configuration"], expected)


def _package_manifest(record):
    """Fingerprint the staged distribution, including DLLs and other loose files."""
    root = _package_root(record)
    runtime_marker = _package_executable(record).with_name("NotAllowedUnattendedBugReports")
    fingerprint = hashlib.sha256()
    files = entries = size = 0
    budget = 32 * 1024 ** 3
    try:
        root = godot._local_path(root)
        pending = [root]
        while pending:
            for path in sorted(pending.pop().iterdir()):
                entries += 1
                if entries > 8192:
                    return None
                path = godot._local_path(path)
                info = path.lstat()
                mode = info.st_mode
                name = path.relative_to(root).as_posix()
                if stat.S_ISDIR(mode):
                    pending.append(path)
                    item = [name, "dir"]
                elif stat.S_ISREG(mode):
                    # Unreal writes this empty crash-report preference beside the binary on launch.
                    if path == runtime_marker and path.name == runtime_marker.name and info.st_size == 0:
                        continue
                    digest, count = _binary_digest(path, limit=budget - size)
                    size += count
                    files += 1
                    item = [name, count, digest]
                else:
                    return None
                fingerprint.update(json.dumps(item, ensure_ascii=True).encode("ascii") + b"\n")
    except (OSError, StorageError):
        return None
    return {"sha256": fingerprint.hexdigest(), "files": files, "bytes": size} if files else None


def _mcp_report(project_root, action, rid):
    return project_root / "qa" / f"unreal-{action}-{rid}.json"


def record_mcp_observation(storage, pid, mid, tid, uproject, engine_version, started, action, observation):
    """Keep a bounded local report and an immutable Task result from an authorized MCP operation."""
    with storage.stage_lock:
        godot_runs._validate_target(storage, pid, mid, tid)
        if (storage.get_entry(pid) or {}).get("archived"):
            raise StorageError("reabra o projeto antes de registrar a consulta MCP")
        records = _load(storage, pid)
        rid = uuid.uuid4().hex[:12]
        root = godot._local_path(storage.project_path(pid))
        field, code, limit = MCP_REPORTS[action]
        path = _mcp_report(root, action, rid)
        raw = json.dumps({"run_id": rid, "module_id": mid, "task_id": tid, "engine_version": engine_version,
                          **observation}, ensure_ascii=False, indent=2) + "\n"
        payload = redact(raw).encode("utf-8")
        if len(payload) > limit:
            raise StorageError("a evidência MCP excedeu o limite de armazenamento")
        result = godot_runs._result(code)
        result.update({field: observation, "report": {"sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}})
        if action == MCP_ADD_TAG_ACTION:
            result["agent_run_id"] = observation["agent_run_id"]
        record = {"id": rid, "action": action, "module_id": mid, "task_id": tid,
                  "uproject": uproject, "target": "", "configuration": "", "test_filter": "",
                  "engine_version": engine_version, "state": "completed", "started_at": started,
                  "finished_at": max(started, godot_runs._now()), "result": result}
        records.append(record)
        validate_entries(records)
        storage.preflight_structured_write(pid, NAME)
        created = False
        try:
            path.parent.mkdir(exist_ok=True)
            godot._local_path(path.parent)
            with path.open("xb") as stream:
                created = True
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            storage.write_history(pid, NAME, records)
        except (OSError, StorageError) as exc:
            if created:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise StorageError("não foi possível registrar a consulta e a evidência MCP") from exc
        return public_run(storage, pid, record)


def run_evidence(record, project_root):
    """Projeta a evidência disponível sem reclassificar o resultado salvo."""
    result = record["result"] or {}
    if record["action"] == "test":
        expected = result.get("automation") or {}
        path = report_dir(Path(record["uproject"]), record["id"]) / "index.json"
        origin, limit = "unreal-automation-report", AUTOMATION_REPORT_LIMIT
    elif record["action"] == "build" and (result.get("worker_editor_evidence") or result.get("editor_artifacts")):
        expected = result.get("editor_artifacts") or {}
        receipt = next((item for item in expected.get("files", []) if item["path"] == expected.get("receipt")), {})
        path = _editor_receipt(Path(record["uproject"]), record["target"])
        return {"id": f"source-{record['id']}", "path": str(path), "kind": "file",
                "origin": "unreal-build-editor-artifacts", "integrity": editor_artifact_integrity(record),
                "sha256": receipt.get("sha256"), "bytes": receipt.get("bytes"),
                "manifest_sha256": expected.get("sha256"),
                "engine_modules_sha256": (expected.get("engine") or {}).get("modules_sha256"),
                "recorded_at": record["finished_at"] or record["started_at"]}
    elif record["action"] == "package":
        expected = result.get("package") or {}
        artifact = _packaged_artifact(record) if expected else None
        if artifact is None:
            integrity = "unavailable"
        else:
            fields = ("sha256", "bytes", "container_hashes")
            integrity = "intact" if all(artifact[key] == expected.get(key) for key in fields) else "changed"
            if integrity == "intact" and (manifest := expected.get("manifest")):
                current = _package_manifest(record)
                integrity = "unavailable" if current is None else "intact" if current == manifest else "changed"
        return {"id": f"source-{record['id']}",
                "path": expected.get("path") or str(package_dir(Path(record["uproject"]), record["id"])),
                "kind": "file", "origin": "unreal-packaged-executable", "integrity": integrity,
                "sha256": expected.get("sha256"), "bytes": expected.get("bytes"),
                "recorded_at": record["finished_at"] or record["started_at"]}
    elif record["action"] == "playtest":
        expected = result.get("log") or {}
        path = playtest_dir(Path(record["uproject"]), record["id"]) / "game.log"
        origin, limit = "unreal-playtest-log", PLAYTEST_LOG_LIMIT
    elif record["action"] in MCP_REPORTS:
        expected = result.get("report") or {}
        path = _mcp_report(project_root, record["action"], record["id"])
        origin, limit = f"unreal-{record['action']}-report", MCP_REPORTS[record["action"]][2]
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
    prerequisite = result.get("build_prerequisite") or {}
    if integrity == "intact" and record["action"] == "test" and prerequisite.get("editor_artifacts"):
        integrity = _test_editor_integrity(record["uproject"], prerequisite)
    return {"id": f"source-{record['id']}", "path": str(path),
            "kind": "log" if record["action"] == "playtest" else "file",
            "origin": origin, "integrity": integrity, "sha256": digest, "bytes": size,
            "recorded_at": record["finished_at"] or record["started_at"]}


def _build_prerequisite(records, run_id, info, module_id, task_id, descriptor, current_source, *,
                        worker_editor_evidence=False, agent_run_id=None, technical_approval=None, editor_engine=None,
                        require_contained=False):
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
    result = build["result"]
    build_source = result.get("source_provenance") or {}
    if build_source.get("comparison") == "changed":
        raise StorageError("a origem mudou durante o build; compile novamente antes da Automation")
    checked_git = (build_source.get("finish") or {}).get("git")
    current_git = current_source["git"]
    if checked_git and current_git and checked_git["commit"] != current_git["commit"]:
        raise StorageError("o commit Git mudou desde o build; compile novamente antes da Automation")
    prerequisite = {"id": build["id"], "target": build["target"], "configuration": build["configuration"],
                    "finished_at": build["finished_at"], "descriptor_sha256": descriptor["sha256"]}
    if worker_editor_evidence or result.get("worker_editor_evidence"):
        if (not worker_editor_evidence or not result.get("worker_editor_evidence")
                or result.get("agent_run_id") != agent_run_id
                or result.get("technical_approval") != technical_approval):
            raise StorageError("a Automation exige um build Editor do mesmo worker e autorização técnica")
    if require_contained != (result.get("containment") == "appcontainer"):
        raise StorageError("use um build Editor com a mesma política de contenção da Automation")
    if editor_engine is not None:
        if build_source.get("comparison") != "matching_clean_checkpoints" or checked_git != current_git:
            raise StorageError("a Automation exige o mesmo checkpoint Git limpo do build Editor")
        if (build_source.get("engine_root") != editor_engine["root"]
                or build_source.get("engine_changelist") != editor_engine["changelist"]):
            raise StorageError("a Automation exige a mesma instalação Unreal e changelist do build Editor")
        manifest = result.get("editor_artifacts") or {}
        if manifest.get("engine") != editor_engine:
            raise StorageError("o mapa de módulos da engine mudou desde o build Editor; compile novamente")
        if editor_artifact_integrity(build) != "intact":
            raise StorageError("os binários Editor estão ausentes ou foram alterados; compile novamente")
        prerequisite.update(editor_artifacts=manifest, editor_artifacts_sha256=manifest["sha256"])
    return prerequisite


def _playtest_source(records, source_id, info):
    source = next((item for item in records if item["id"] == source_id), None)
    if (not source or source["action"] != "package" or source["state"] != "completed"
        or not source["finished_at"] or not isinstance(source["target"], str) or not SAFE.fullmatch(source["target"])
        or os.path.normcase(source["uproject"]) != os.path.normcase(info["uproject"])
        or source["engine_version"] != info["engine"]["version"]):
        raise StorageError("selecione um pacote Win64 concluído deste projeto e engine")
    result = source["result"] or {}
    artifact = result.get("package") or {}
    expected = artifact.get("manifest")
    if result.get("exit_code") != 0 or not expected:
        raise StorageError("gere um pacote Win64 com manifesto para iniciar o playtest")
    current = _package_manifest(source)
    if current != expected:
        raise StorageError("a distribuição do pacote está ausente ou foi alterada; gere um novo pacote")
    executable = godot._local_path(_package_executable(source))
    if _binary_digest(executable) != (artifact.get("sha256"), artifact.get("bytes")):
        raise StorageError("o executável não corresponde à evidência registrada do pacote")
    provenance = {"id": source_id, "sha256": artifact["sha256"], "manifest_sha256": expected["sha256"]}
    if result.get("source_provenance"):
        provenance["source_provenance"] = result["source_provenance"]
    return source, executable, provenance


def _finish(storage, pid, rid, output, failure=None, *, source_finish=None, editor_baseline=None, resource_usage=None,
            contained=False):
    with storage.stage_lock:
        records = _load(storage, pid)
        current = next((r for r in records if r["id"] == rid), None)
        if not current or current["finished_at"] is not None:
            raise StorageError("resultado terminal Unreal não pode ser alterado")
        initial = current["result"] or {}
        source = initial.get("source_provenance")
        comparison = _source_comparison(source["start"], source_finish) if source and source_finish else "unavailable"
        if failure:
            state, result = "failed", godot_runs._result(failure, **(output or {}))
        else:
            code_ = output["exit_code"]
            cancelled = (current["state"] == "cancellation_pending"
                         and code_ == engine_process.CANCEL_EXIT_CODE)
            state = "cancelled" if cancelled else "completed" if code_ == 0 else "failed"
            result = godot_runs._result("cancelled" if cancelled else
                                        "exit_zero" if code_ == 0 else "exit_nonzero", **output)
            if (state == "failed" and current["action"] in ("build", "package")
                    and any("Unable to build while Live Coding is active" in output.get(key, "")
                            for key in ("stdout", "stderr"))):
                result["code"] = "unreal_live_coding_active"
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
                prerequisite = initial.get("build_prerequisite") or {}
                if prerequisite.get("editor_artifacts") and _test_editor_integrity(
                        current["uproject"], prerequisite) != "intact":
                    state = "failed"
                    result.update(code="editor_artifacts_changed", validation_status="failed")
            if current["action"] == "build" and state == "completed" and source and source.get("editor_engine"):
                engine = _editor_engine_evidence(source["engine_root"])
                if comparison != "matching_clean_checkpoints":
                    state = "failed"
                    result["code"] = "editor_source_unconfirmed"
                elif engine is None or engine != source.get("editor_engine"):
                    state = "failed"
                    result["code"] = "editor_engine_evidence_changed"
                elif (artifact := _editor_artifacts(
                        current["uproject"], current["target"], current["configuration"], engine)) is None:
                    state = "failed"
                    result["code"] = "editor_artifacts_missing"
                else:
                    changed = editor_baseline is not None and _editor_module_changed(
                        Path(current["uproject"]), artifact, editor_baseline)
                    prior = None if changed else _same_verified_editor_build(records, current, initial, artifact)
                    if changed or prior:
                        result["editor_artifacts"] = artifact
                        if prior:
                            result["editor_artifacts_reused_from"] = prior
                    else:
                        state = "failed"
                        result["code"] = "editor_artifacts_preexisting"
            if current["action"] == "package" and state == "completed":
                artifact = _packaged_artifact(current)
                if artifact is None:
                    state = "failed"
                    result["code"] = "package_missing"
                else:
                    artifact["manifest"] = _package_manifest(current)
                    result["package"] = artifact
        if current["action"] == "playtest":
            result["package_prerequisite"] = current["result"]["package_prerequisite"]
            log = _evidence_bytes(playtest_dir(Path(current["uproject"]), rid) / "game.log", PLAYTEST_LOG_LIMIT)
            if log:
                result["log"] = {"sha256": hashlib.sha256(log).hexdigest(), "bytes": len(log)}
        for key in ("descriptor", "build_prerequisite", "agent_run_id", "technical_approval", "worker_editor_evidence"):
            if key in initial:
                result[key] = initial[key]
        if source is not None:
            result["source_provenance"] = {**source, "finish": source_finish, "comparison": comparison}
        if resource_usage is not None:
            result["resource_usage"] = resource_usage
        if contained:
            result["containment"] = "appcontainer"
        current.update(state=state, result=result,
                       finished_at=max(godot_runs._now(), current["started_at"]))
        validate_entries(records)
        storage.write_history(pid, NAME, records)
        return current


def _close_editor_scope(process, scope):
    profile, _, quarantine = scope
    try:
        process.close()
    except (OSError, RuntimeError):
        # An unconfirmed shutdown requires discarding this prepared tree.
        quarantine.set()
        raise
    finally:
        try:
            profile.close()
        except (OSError, RuntimeError, StorageError):
            quarantine.set()
            raise


def _wait(storage, pid, rid, process, source_path, timeout, reservation=None, editor_baseline=None, editor_scope=None,
          composed=False):
    output, failure = None, None
    try:
        output = process.wait(timeout=timeout)
    except TimeoutError:
        # O supervisor fecha o Job Object e libera a árvore antes de reportar timeout.
        failure = "timeout"
    except BuildInputError:
        failure = "build_inputs_rejected"
    except engine_process.InteractionRequired as exc:
        failure, output = exc.code, process.snapshot()
    except Exception:
        failure = "supervision_error"
    with ExitStack() as publication:
        try:
            if editor_scope is not None:
                if failure == "supervision_error":
                    editor_scope[2].set()
                try:
                    _close_editor_scope(process, editor_scope)
                except (OSError, RuntimeError, StorageError):
                    failure = "supervision_error"
            finish = _source_checkpoint(source_path, guarded=editor_scope is not None) if source_path is not None else None
            if failure and composed:
                output = process.snapshot()
            usage = process.resource_usage() if composed or isinstance(process, engine_process.EngineProcess) else None
            publication.enter_context(storage.stage_lock)
            _finish(storage, pid, rid, output, failure, source_finish=finish, editor_baseline=editor_baseline,
                    resource_usage=usage, contained=editor_scope is not None and (not composed or usage is not None))
        except (OSError, StorageError):
            pass
        finally:
            with _lock:
                _active.pop(_key(storage, pid, rid), None)
            try:
                if editor_scope is not None:
                    editor_scope[1].close()
            finally:
                if reservation:
                    reservation.release()


def _is_game_target(info, target):
    if not SAFE.fullmatch(target):
        return False
    try:
        path = godot._local_path(Path(info["root"]) / "Source" / (target + ".Target.cs"))
        with path.open("rb") as stream:
            source = stream.read(128 * 1024 + 1)
    except (OSError, StorageError):
        return False
    return len(source) <= 128 * 1024 and re.search(
        rb"(?m)^\s*Type\s*=\s*TargetType\.Game\s*;", source) is not None


def _prepared_home(work, role, rid, profile_name):
    # Installed UBT starts its native diagnostics before opening its own log.
    # Count UTF-16 units and reserve the terminating NUL for the Win32 path.
    for name in (f".{role}-home-{rid}", rid):
        home = work / name
        trace = home / "Packages" / profile_name / "AC" / "UnrealBuildTool" / "Trace.uba"
        if len(str(trace).encode("utf-16-le")) < 2 * 260:
            return home
    raise StorageError("o caminho temporário do UBT excede o limite Win32 mesmo com o nome compacto; "
                       "use um armazenamento local do Studio com caminho mais curto")


@contextmanager
def _prepared_operation_file(root, *, create):
    path = root / _PREPARED_LOCK
    if create:
        try:
            with path.open("xb"):
                pass
        except FileExistsError:
            pass
    elif not os.path.lexists(path):
        yield None
        return
    path = godot._local_path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise StorageError("arquivo de exclusividade da Unreal inválido")
    with path.open("r+b", buffering=0) as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise StorageError("arquivo de exclusividade da Unreal mudou durante a abertura")
        yield stream


def _prepared_operation_state(root):
    from . import local_server

    marker = root / _PREPARED_MARKER
    with _prepared_operation_file(root, create=False) as stream:
        if stream is None:
            return "unverified" if os.path.lexists(marker) else "ready"
        if not local_server._acquire(stream):
            return "active"
        try:
            if not os.path.lexists(marker):
                return "ready"
            path = godot._local_path(marker)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return "unverified"
            with path.open("rb") as recorded:
                protocol = recorded.read(len(_PREPARED_PROTOCOL) + 1)
            return "quarantined" if protocol == _PREPARED_PROTOCOL else "unverified"
        finally:
            local_server._release(stream)


def _publish_prepared_marker(marker):
    # An abrupt exit while writing must not leave a partial protocol marker.
    pending = marker.with_name(f"{marker.name}-{uuid.uuid4().hex}")
    if os.path.lexists(marker):
        raise FileExistsError(marker)
    stream = pending.open("xb")
    try:
        with stream:
            stream.write(_PREPARED_PROTOCOL)
        pending.rename(marker)  # The Win64 adapter fails if an older operation already published it.
    finally:
        pending.unlink(missing_ok=True)


@contextmanager
def _prepared_editor_scope(root, installation, uproject, rid, build=None, *, is_cancelled=None):
    from . import local_server, windows_appcontainer

    root = godot._local_path(Path(root))
    root_key = _root_key(root)
    work_root = godot._local_path(root / "work")
    work = godot._local_path(uproject.parent.parent)
    engine = godot._local_path(root / "ue")
    if Path(installation["root"]) != engine or not work.is_relative_to(work_root):
        raise StorageError("o Editor e o projeto precisam pertencer à mesma área Unreal preparada")
    if not installation["version"].startswith("5.9."):
        raise StorageError("a área contida do Editor exige uma instalação Unreal 5.9 verificada")
    inputs = (engine,)
    if build is not None:
        sdk = godot._local_path(root / "sdk")
        if (build.scope.engine, build.scope.work, build.scope.project, build.scope.sdk) != (
                engine, work, uproject.parent, sdk):
            raise StorageError("o build e o SDK devem pertencer à mesma área Unreal preparada")
        inputs += (sdk,)

    quarantine = threading.Event()

    def release_root():
        with _lock:
            if not quarantine.is_set():
                _prepared_roots.remove(root)

    marker = root / _PREPARED_MARKER

    def release_marker():
        if not quarantine.is_set():
            _validate_root(root, root_key)
            marker.unlink()

    with ExitStack() as claim, ExitStack() as scope:
        with _lock:
            if any(root.is_relative_to(active) or active.is_relative_to(root) for active in _prepared_roots):
                raise StorageError("a área Unreal preparada já está em uso")
            _prepared_roots.add(root)
        claim.callback(release_root)
        _validate_root(root, root_key)
        operation = claim.enter_context(_prepared_operation_file(root, create=True))
        if not local_server._acquire(operation):
            raise StorageError("a área Unreal preparada já está em uso")
        claim.callback(local_server._release, operation)
        # An unclean shutdown releases the OS lock and leaves the generation in quarantine.
        try:
            _publish_prepared_marker(marker)
        except FileExistsError as exc:
            raise StorageError("a área Unreal preparada está ativa ou aguarda limpeza após uma interrupção") from exc
        claim.callback(release_marker)
        role = "editor" if build is None else "build"
        profile = scope.enter_context(windows_appcontainer.Profile(least_privileged=False))
        home = _prepared_home(work, role, rid, profile.name)
        _validate_root(root, root_key)
        home.mkdir()

        def release_acl():
            try:
                _validate_root(root, root_key)
                windows_appcontainer.release_workspace(profile, root, work, *inputs)
            except (OSError, StorageError):
                quarantine.set()
                raise

        scope.callback(release_acl)
        options = {"is_cancelled": is_cancelled} if is_cancelled else {}
        windows_appcontainer.prepare_workspace(profile, root, work, home, *inputs, **options)
        yield profile, home, scope, claim, quarantine


def _prepared_build_operation(build, profile, home, uproject, target, memory, *, cache_targets=False):
    from .unreal_build_execution import UnrealBuildExecution

    scope = build.scope
    plan = home / "Actions.json"
    config = home / "XmlConfigCache.bin"
    # Empty UBT 5.9 configuration cache, kept in the fixture's writable area.
    config.write_bytes(struct.pack("<iii", 2, 0, 0))
    uba = home / "uba"
    uba.mkdir()
    argv = [str(scope.dotnet), str(scope.ubt), target, "Win64", "Development",
            f"-Project={uproject}", "-UsePrecompiled", "-SkipPreBuildTargets", "-NoSharedPCH",
            "-MaxParallelActions=1", "-NoUBA", f"-UBARootDir={uba}", "-UBADisableRemote", "-nocache",
            "-UBAStoreCapacityGb=1", "-NoXGE", "-NoFASTBuild", "-NoSNDBS", "-Compiler=VisualStudio2022",
            f"-CompilerVersion={build.compiler_version}", f"-WindowsSDKVersion={build.windows_sdk_version}",
            f"-XmlConfigCache={config}", f"-Log={home / 'Build.log'}", "-NoVFS", f"-WriteOutdatedActions={plan}"]
    env = env_for(Profile.BUILD, os.environ, {
        **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(home)),
        "HOMEDRIVE": home.drive, "HOMEPATH": str(home)[len(home.drive):],
        "DOTNET_ROOT": str(scope.dotnet.parent), "DOTNET_CLI_HOME": str(home),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "UE_SDKS_ROOT": str(scope.sdk),
        "PATH": os.pathsep.join(map(str, (scope.compiler.parent, scope.resource_compiler.parent,
                                         scope.dotnet.parent, Path(os.environ["SystemRoot"]) / "System32"))),
    })
    options = {}
    if cache_targets:
        from .unreal_build_execution import TargetQuery

        candidate = scope.project / "Intermediate" / f"LiaTargetInfo-{home.name.removeprefix('.build-home-')}.json"
        query = (str(scope.dotnet), str(scope.ubt), "-Quiet", "-UsePrecompiled", "-Mode=QueryTargets",
                 f"-Project={uproject}", f"-Output={candidate}", "-IncludeAllTargets", "-DontIncludeParentAssembly",
                 "-DontIncludeProgramTargets", f"-XmlConfigCache={config}", f"-Log={home / 'EditorTargets.log'}")
        options["target_query"] = TargetQuery(argv=query, candidate=candidate, target=target)
    return UnrealBuildExecution(argv, plan, scope, profile=profile, env=env, memory_limit_bytes=memory, **options)


def run(storage, pid, data: dict, *, installs: list[dict] | None = None, agent_run_id: str | None = None,
        approved_worktree: Path | None = None, technical_approval: str | None = None,
        worker_editor_evidence: bool = False, prepared_root: Path | None = None,
        prepared_build: _PreparedBuildInputs | None = None, authorize_launch=None, is_cancelled=None) -> dict:
    """Start supervised Unreal. Only an internal caller may supply its own disposable prepared tree."""
    from . import agent_runtime, resource_admission
    if os.name != "nt":
        raise StorageError("build, testes e pacotes Unreal exigem Studio em Windows")
    if agent_run_id and engine_process.windows_process_launch.elevated():
        raise StorageError("inicie o Studio sem elevação para executar operações Unreal delegadas")
    allowed = {"action", "uproject", "module_id", "task_id", "target", "configuration",
               "test_filter", "confirm", "revision", "build_run_id", "package_run_id"}
    if (type(data) is not dict or set(data) - allowed or data.get("confirm") is not True
            or data.get("action") not in ACTIONS
            or any(type(data.get(k, "")) is not str for k in allowed - {"confirm"})):
        raise StorageError("confirme a ação Unreal e informe campos válidos")
    action = data["action"]
    if prepared_build is not None and (
            action != "build" or prepared_root is None or type(prepared_build) is not _PreparedBuildInputs
            or type(prepared_build.scope) is not _BuildPlanScope
            or type(prepared_build.compiler_version) is not str or type(prepared_build.windows_sdk_version) is not str
            or not re.fullmatch(r"\d+(?:\.\d+){2}", prepared_build.compiler_version)
            or not re.fullmatch(r"\d+(?:\.\d+){3}", prepared_build.windows_sdk_version)):
        raise StorageError("o build contido exige o escopo interno e as versões MSVC e Windows SDK")
    if prepared_root is not None and action != "test" and prepared_build is None:
        raise StorageError("a área Unreal preparada é exclusiva da Automation")
    if agent_run_id is not None and (action not in ("build", "test") or not validation_sessions.ID.fullmatch(agent_run_id)):
        raise StorageError("origem da execução de agente inválida")
    if approved_worktree is not None and (not agent_run_id or not technical_approval
                                         or not validation_sessions.ID.fullmatch(technical_approval)):
        raise StorageError("a validação do worktree exige uma aprovação técnica vinculada")
    if worker_editor_evidence and (approved_worktree is None or action not in ("build", "test")):
        raise StorageError("a evidência de binários Editor exige um snapshot autorizado de worker")
    playtest = action == "playtest"
    if playtest:
        if (set(data) != {"action", "revision", "package_run_id", "confirm"}
            or not validation_sessions.ID.fullmatch(data["package_run_id"])):
            raise StorageError("confirme o vínculo e um pacote Win64 registrado para o playtest")
    elif "package_run_id" in data:
        raise StorageError("package_run_id é exclusivo do playtest Win64")
    mid, tid = data.get("module_id", ""), data.get("task_id", "")
    godot_runs._validate_target(storage, pid, mid, tid)
    project_path = _selected_project(storage, pid, data)
    info = inspect_project(project_path, installs, guarded_git=prepared_root is not None)
    _require_disposable(info, approved_worktree)
    live_snapshot = prepared_root is not None and approved_worktree is not None and authorize_launch is not None
    if live_snapshot:
        root = godot._local_path(prepared_root)
        tree = _git(approved_worktree, "rev-parse", "HEAD^{tree}", guarded=True)
        if (not worker_editor_evidence or root.parent != storage.project_path(pid) / "unreal_worker"
                or not tree or not GIT_COMMIT.fullmatch(tree)
                or approved_worktree != worker_snapshot(root, agent_run_id, tree)):
            raise StorageError("a execução do worker exige o snapshot privado da revisão e da execução autorizadas")
    elif prepared_root is not None and approved_worktree is not None:
        _require_disposable(info)
    build_run_id = data.get("build_run_id")
    if build_run_id is not None and (action != "test" or not validation_sessions.ID.fullmatch(build_run_id)):
        raise StorageError("build_run_id deve identificar um build anterior para a Automation")
    if action in ("build", "package") and data.get("target") not in info["targets"]:
        raise StorageError("selecione um target declarado pelo projeto Unreal")
    if action == "package" and not _is_game_target(info, data["target"]):
        raise StorageError("o target de empacotamento deve ser declarado como TargetType.Game")
    uproject = Path(info["uproject"])
    rid = uuid.uuid4().hex[:12]
    target, configuration = data.get("target", ""), data.get("configuration") or "Development"
    if prepared_build is not None and (not target.endswith("Editor") or configuration != "Development"):
        raise StorageError("o build contido exige um target Editor em Development")
    if worker_editor_evidence and ((action == "build" and (not target.endswith("Editor") or configuration != "Development"))
                                   or (action == "test" and not build_run_id)):
        raise StorageError("escolha um target Editor em Development ou vincule seu build para a Automation")
    cwd = uproject.parent
    env = env_for(Profile.TOOL, os.environ)
    initial_result = None
    editor_baseline = None
    editor_engine = None
    if not playtest:
        argv = build_argv(info["engine"], uproject, action, target=target, configuration=configuration,
                          test_filter=data.get("test_filter", ""), rid=rid)
        from . import unreal_preflight
        unreal_preflight.check(action, uproject, target, configuration, info["engine"])
    # A preparação da área privada acontece antes da aquisição de L1.
    storage._check_root()
    prepared_context = (nullcontext() if prepared_root is None
                        else _prepared_editor_scope(prepared_root, info["engine"], uproject, rid, prepared_build,
                                                    is_cancelled=is_cancelled))
    with prepared_context as prepared, storage.stage_lock, resource_admission.reserve(action) as reservation:
        if authorize_launch is not None:
            authorize_launch()
        entry = storage.get_entry(pid)
        if not entry or entry.get("archived"):
            raise StorageError("reabra o projeto antes de executar")
        _selected_project(storage, pid, data)  # revalida a revisão sob o lock de gravação
        if agent_runtime.has_edit_at(storage, pid, cwd):
            raise agent_runtime.ProjectBusy("uma edição usa este worktree; aguarde antes de iniciar a Unreal")
        if has_active(storage, pid):
            raise StorageError("encerre a execução Unreal ativa antes de iniciar outra")
        _require_disposable(info, approved_worktree)
        if prepared is not None and approved_worktree is not None and not live_snapshot:
            _require_disposable(info)
        launch_options = {"unattended": False} if playtest else {}
        if prepared is not None:
            profile, home, scope, claim, quarantine = prepared
            if reservation.memory_budget_bytes is None:
                raise resource_admission.Busy("a execução contida exige uma medição de memória do host",
                                              resource_admission.status())
            if action == "test":
                launch_options.update(appcontainer=profile, memory_limit_bytes=reservation.memory_budget_bytes)
                env = env_for(Profile.OS_MIN, os.environ, {
                    **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(home)),
                    "UE_SKIP_UBT_SDK_SETUP": "1",
                })
                argv.extend(("-culture=en", "-DDC=(Memory=(Type=Memory))",
                             "-DDC-NoDefaultGraph", f"-UserDir={home}", f"-ABSLOG={home / 'Editor.log'}"))
        if action == "package":
            output = package_dir(uproject, rid)
            for parent in (output.parent.parent, output.parent):
                if os.path.lexists(parent) and not godot._local_path(parent).is_dir():
                    raise StorageError("diretório de saída de pacote inválido")
            if os.path.lexists(output):
                raise StorageError("diretório de saída já existe para este pacote")
        records = _load(storage, pid)
        if playtest:
            source, executable, provenance = _playtest_source(records, data["package_run_id"], info)
            _require_disposable(info)
            mid, tid = source["module_id"], source["task_id"]
            godot_runs._validate_target(storage, pid, mid, tid)
            target, configuration = source["target"], source["configuration"]
            output = playtest_dir(uproject, rid)
            for parent in (output.parent.parent, output.parent):
                if os.path.lexists(parent) and not godot._local_path(parent).is_dir():
                    raise StorageError("diretório de saída do playtest inválido")
            try:
                output.mkdir(parents=True, exist_ok=False)
            except OSError as exc:
                raise StorageError("não foi possível preparar a saída do playtest") from exc
            cwd = executable.parent
            env = env_for(Profile.OS_MIN, os.environ)
            argv = [str(executable), "-stdout", "-FullStdOutLogOutput", f"-abslog={output / 'game.log'}",
                    f"-UserDir={output}"]
            initial_result = {"package_prerequisite": provenance}
        if not playtest:
            checkpoint = _source_checkpoint(uproject, guarded=prepared is not None)
            if checkpoint["descriptor_sha256"] is None:
                raise StorageError("não foi possível registrar o descritor Unreal")
            descriptor = {"sha256": checkpoint["descriptor_sha256"], "bytes": checkpoint["descriptor_bytes"]}
            initial_result = {"descriptor": descriptor, "source_provenance": {
                "schema_version": 1, "start": checkpoint, "finish": None, "comparison": "pending",
                "engine_changelist": info["engine"].get("changelist"),
            }}
            if worker_editor_evidence or (prepared is not None and (prepared_build is not None or build_run_id)):
                editor_engine = _editor_engine_evidence(info["engine"]["root"])
                if (editor_engine is None or editor_engine["version"] != info["engine"]["version"]
                        or editor_engine["changelist"] != info["engine"].get("changelist")):
                    raise StorageError("verifique a instalação Unreal e seu mapa de módulos do Editor Win64")
            if build_run_id:
                initial_result["build_prerequisite"] = _build_prerequisite(records, build_run_id, info, mid, tid,
                                                                            descriptor, checkpoint,
                                                                            worker_editor_evidence=worker_editor_evidence,
                                                                            agent_run_id=agent_run_id,
                                                                            technical_approval=technical_approval,
                                                                            editor_engine=editor_engine,
                                                                            require_contained=prepared is not None)
            if agent_run_id:
                initial_result["agent_run_id"] = agent_run_id
            if technical_approval:
                initial_result["technical_approval"] = technical_approval
            if worker_editor_evidence:
                initial_result["worker_editor_evidence"] = True
            if editor_engine is not None:
                initial_result["source_provenance"].update(engine_root=editor_engine["root"], editor_engine=editor_engine)
                if action == "build":
                    try:
                        editor_baseline = _editor_baseline(uproject)
                    except (OSError, StorageError, ValueError, RecursionError) as exc:
                        raise StorageError("não foi possível verificar as saídas Editor anteriores no snapshot") from exc
        if live_snapshot:
            # The claim stays held until the process tree exits and the
            # pointer bytes are restored for the closing Git checkpoint.
            scope.enter_context(unreal_local_lfs.materialized(cwd, cwd.parent, quarantine, is_cancelled))
        record = {"id": rid, "action": action, "module_id": mid, "task_id": tid,
                  "uproject": str(uproject), "target": target,
                  "configuration": configuration,
                  "test_filter": data.get("test_filter", ""),
                  "engine_version": info["engine"]["version"], "state": "running",
                  "started_at": godot_runs._now(), "finished_at": None, "result": initial_result}
        records.append(record)
        validate_entries(records)
        storage.write_history(pid, NAME, records)
        try:
            if prepared_build is not None:
                process = _prepared_build_operation(prepared_build, profile, home, uproject, target,
                                                    reservation.memory_budget_bytes, cache_targets=worker_editor_evidence)
            else:
                process = engine_process.start(argv, cwd, env, **launch_options)
        except (OSError, ValueError) as exc:
            failure = "windows_elevation_required" if getattr(exc, "winerror", None) == 740 else "start_error"
            if prepared is not None:
                try:
                    scope.close()
                except (OSError, RuntimeError, StorageError):
                    failure = "supervision_error"
            _finish(storage, pid, rid, None, failure)
            return list_runs(storage, pid)[-1]
        editor_scope = None
        try:
            with _lock:
                _active[_key(storage, pid, rid)] = process
            editor_scope = (scope.pop_all(), claim.pop_all(), quarantine) if prepared is not None else None
            timeout = {"build": BUILD_TIMEOUT_S, "test": AUTOMATION_TIMEOUT_S, "package": PACKAGE_TIMEOUT_S}.get(action)
            worker = threading.Thread(target=_wait,
                                      args=(storage, pid, rid, process, None if playtest else uproject, timeout,
                                            reservation, editor_baseline, editor_scope, prepared_build is not None),
                                      daemon=True)
            worker.start()
        except BaseException as exc:
            try:
                if editor_scope is None:
                    process.close()
                else:
                    _close_editor_scope(process, editor_scope)
            except (OSError, TimeoutError, RuntimeError, StorageError):
                pass
            finally:
                with _lock:
                    _active.pop(_key(storage, pid, rid), None)
            try:
                if not isinstance(exc, RuntimeError):
                    raise
                failed = _finish(storage, pid, rid, None, "supervision_error", contained=editor_scope is not None)
                return public_run(storage, pid, failed)
            finally:
                if editor_scope is not None:
                    editor_scope[1].close()
        reservation.retain()
    return {k: record[k] for k in _FIELDS if k != "result"} | {"status": "running"}


def cancel(storage, pid, rid, data) -> dict:
    if type(data) is not dict or set(data) != {"confirm"} or data["confirm"] is not True:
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
