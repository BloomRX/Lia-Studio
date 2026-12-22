"""Owner preparation and read-only Windows Firewall checks for Studio-owned tools."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock
from time import monotonic

from .env_contract import Profile, env_for, redact
from . import engine_process, godot
from .storage import StorageError


SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "Prepare-Unattended.ps1"
UBA_FILES = ("UbaCli.exe", "UbaHost.dll", "UbaDetours.dll", "UbaHost.toml")


def firewall_states(programs, *, is_cancelled=None):
    """Fetch effective rule status in one unelevated invocation, even for many paths."""
    states = dict.fromkeys(programs, "unavailable")
    if not states or os.name != "nt" or (is_cancelled and is_cancelled()):
        return states
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"

    def check_cancelled():
        if is_cancelled():
            raise InterruptedError("consulta do Firewall cancelada")

    try:
        report = {"schema": 1, "coordinator_bind": "127.0.0.1",
                  "firewall": [{"program": str(program)} for program in states]}
        with tempfile.TemporaryDirectory(prefix="lia-firewall-inspect-") as folder:
            manifest = Path(folder) / "inspect.json"
            manifest.write_text(redact(json.dumps(report, ensure_ascii=True)), encoding="utf-8")
            result = engine_process.run_command([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive",
                                                 "-File", str(SCRIPT), "-PlanFile", str(manifest)], timeout=40,
                                                env=env_for(Profile.TOOL, os.environ),
                                                on_windows_tick=check_cancelled if is_cancelled else None)
        rows = json.loads(result.stdout.decode("utf-8-sig")) if not result.returncode else []
        if isinstance(rows, list) and len(rows) == len(states):
            verified = {Path(row["Program"]): row["State"] for row in rows}
            if verified.keys() == states.keys() and all(value in ("prepared", "missing", "inactive", "conflict")
                                                         for value in verified.values()):
                return verified
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        pass
    return states


def firewall_state(program):
    return firewall_states([program])[program]


def _uba_inputs(engine):
    source = godot._local_path(engine / "Engine/Binaries/Win64/UnrealBuildAccelerator/x64")
    blobs = {}
    for name in UBA_FILES:
        path = godot._local_path(source / name)
        with path.open("rb") as stream:
            data = stream.read(32 * 1024**2 + 1)
        if not data or len(data) > 32 * 1024**2:
            raise StorageError("insumo do diagnóstico UBA ausente ou acima do limite")
        blobs[name] = data
    hashes = {name: hashlib.sha256(value).hexdigest() for name, value in blobs.items()}
    identity = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    base = godot._local_path(Path(os.environ["LOCALAPPDATA"]))
    return base / "LiaStudio/diagnostics/uba" / identity, blobs


def diagnostic_uba(engine, *, prepare=False):
    """Keep the private A/B control at one content-addressed path across fixtures."""
    folder, blobs = _uba_inputs(engine)
    if prepare:
        parent = godot._local_path(Path(os.environ["LOCALAPPDATA"]))
        for name in ("LiaStudio", "diagnostics", "uba"):
            parent = parent / name
            parent.mkdir(exist_ok=True)
            parent = godot._local_path(parent)
        if not os.path.lexists(folder):
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=parent) as tmp:
                stage = Path(tmp) / "tools"
                stage.mkdir()
                for name, blob in blobs.items():
                    (stage / name).write_bytes(blob)
                try:
                    stage.rename(folder)
                except FileExistsError:
                    pass
        if {item.name for item in godot._local_path(folder).iterdir()} != set(blobs):
            raise StorageError("a cópia privada do UBA contém arquivos inesperados")
        for name, blob in blobs.items():
            path = godot._local_path(folder / name)
            if path.stat().st_nlink != 1 or path.stat().st_size != len(blob) or path.read_bytes() != blob:
                raise StorageError("a cópia privada do UBA diverge da instalação")
    return folder / "UbaCli.exe"


def _development_scopes(storage, pid, workspace):
    from . import headless

    if not workspace:
        return []
    return [grant["scope"] for grant in headless.approval_status(storage, pid)["requests"]
            if grant["action"] == headless.DEVELOPMENT and grant["state"] == "approved"
            and grant["contract_matches"] and Path(grant["workspace"]) == Path(workspace)]


def _warm_inputs(storage, pid, descriptor, workspace, inputs, is_cancelled, progress):
    from . import project_source

    def has_scope():
        entry, linked, _, _ = project_source.source_of(storage, pid)
        if entry.get("archived") or linked != descriptor:
            return False
        return any({"build", "test"}.intersection(scope["engine_actions"])
                   for scope in _development_scopes(storage, pid, workspace))

    if not has_scope():
        return {"worker_toolchain": "development_scope_required"}
    policy_lock = Lock()
    next_check = monotonic() + 1
    lost_scope = False

    def stopped():
        nonlocal next_check, lost_scope
        if is_cancelled() or lost_scope:
            return True
        if monotonic() >= next_check:
            # Parallel copy streams share one policy read per interval.
            with policy_lock:
                if monotonic() >= next_check:
                    lost_scope = lost_scope or not has_scope()
                    next_check = monotonic() + 1
        return lost_scope

    def confirm_ready():
        nonlocal lost_scope
        lost_scope = lost_scope or not has_scope() or project_source.repository(descriptor.parent) != workspace
        if lost_scope or is_cancelled():
            raise StorageError("a preparação foi interrompida antes de disponibilizar a cópia")

    try:
        inputs.prepare(storage.project_path(pid), stopped, progress=progress, confirm_ready=confirm_ready)
    except StorageError as exc:
        if lost_scope:
            return {"worker_toolchain": "development_scope_required"}
        if is_cancelled():
            return {"worker_toolchain": "cancelled"}
        return {"worker_toolchain": "preparation_blocked", "reason": str(exc)}
    return {"worker_toolchain": "prepared"}


def preparation(storage, project_paths, *, warm_toolchain=False, is_cancelled=lambda: False, progress=None):
    from . import (agent_accounts, agent_runtime, editor_runs, headless_request_cli, project_source, unreal_adapter,
                   unreal_plugins, unreal_worker_inputs)

    windows = os.name == "nt"
    launch = ("unsupported_platform" if not windows else
              "unelevated_session_required" if engine_process.windows_process_launch.elevated() else "available")
    has_git = windows and engine_process.path_executable("git", env_for(Profile.TOOL, os.environ)) is not None
    projects, programs, diagnostics = [], set(), []
    for path in project_paths:
        if is_cancelled():
            break
        try:
            pid = headless_request_cli._linked_project(storage, path)
            entry, descriptor, kind, project_root = project_source.source_of(storage, pid)
            contract = agent_runtime.get_contract(storage, pid)
        except (StorageError, OSError, ValueError) as exc:
            message = str(exc) if isinstance(exc, (StorageError, ValueError)) else "descritor ou vínculo local inacessível"
            projects.append({"project": path, "status": "blocked", "reason": message})
            continue
        workspace = None
        try:
            if contract["enabled"] and not entry.get("archived"):
                workspace = project_source.repository(project_root)
            scopes = _development_scopes(storage, pid, workspace)
        except (OSError, StorageError):
            scopes = None
        clients = []
        for agent, settings in contract["agents"].items():
            exe = settings["executable"]
            installed = Path(exe).is_file()
            console = agent == "claude" and settings["billing"] == "subscription"
            readiness = ("executable_unavailable" if not installed else "official_console_required" if console
                         else "authentication_check_at_launch")
            client = {"agent": agent, "installed": installed, "interactive": console, "readiness": readiness}
            if settings["billing"] == "subscription" and scopes is None:
                client["account_registry"] = "authority_unavailable"
            elif settings["billing"] == "subscription":
                ids = {aid for scope in scopes if agent in scope["agents"] for aid in scope["account_ids"]}
                try:
                    client["authorized_accounts"] = agent_accounts.preparation_accounts(storage, agent, ids) if ids else []
                except (OSError, StorageError):
                    client["account_registry"] = "unavailable"
            clients.append(client)
        details = {"project": str(descriptor), "engine": kind, "runtime_enabled": contract["enabled"],
                   "clients": clients, "authentication": "rechecked_before_run"}
        projects.append(details)
        if entry.get("archived"):
            details.update(status="blocked", reason="projeto arquivado")
            continue
        if kind == "generic":
            details["status"] = "checked"
            continue
        if kind != "unreal":
            try:
                details["engine_installation"] = editor_runs.binding_status(storage, pid, kind, descriptor)
                details["status"] = "checked"
            except (StorageError, OSError, ValueError):
                details.update(status="blocked", reason="não foi possível conferir o vínculo da engine")
            continue
        try:
            descriptor_data, _ = unreal_plugins._read_descriptor(descriptor, ".uproject")
            install = unreal_adapter._install_for(str(descriptor_data.get("EngineAssociation", "")),
                                                    unreal_adapter.discover_installs())
            details["engine_installation"] = {"state": "detected" if install else "unavailable",
                                               "version": install["version"] if install else None}
            prepared = unreal_worker_inputs.discover(install) if install else None
            details["worker_toolchain"] = "supported" if prepared else "unavailable"
            details["status"] = "checked"
        except (StorageError, OSError, ValueError):
            details.update(status="blocked", reason="não foi possível verificar a instalação ou o toolchain Unreal")
            prepared = None
        if warm_toolchain and prepared is not None and contract["enabled"]:
            if launch != "available":
                details["worker_toolchain"] = launch
            else:
                try:
                    details.update(_warm_inputs(storage, pid, descriptor, workspace, prepared, is_cancelled, progress))
                except (StorageError, OSError):
                    details["worker_toolchain"] = "cancelled" if is_cancelled() else "preparation_blocked"
        try:
            parent = storage.project_path(pid) / "unreal_worker"
            if parent.is_dir():
                for bundle in godot._local_path(parent).iterdir():
                    if re.fullmatch(r"[a-f0-9]{24}-[a-f0-9]{8}", bundle.name):
                        exe = bundle / "ue" / unreal_adapter.CMD_REL
                        if exe.is_file():
                            programs.add(godot._local_path(exe))
        except (StorageError, OSError):
            details["private_copies"] = "unavailable"
    purposes = dict.fromkeys(sorted(programs), "optional_block_for_contained_editor")
    if engine_root := os.environ.get("LIA_TEST_UNREAL_CONTAINMENT_ROOT"):
        if os.environ.get("LIA_TEST_UNREAL_WINDOWS_KITS") and not is_cancelled():
            try:
                if launch != "available":
                    raise StorageError("prepare a cópia do diagnóstico na sessão comum")
                diagnostic = diagnostic_uba(Path(engine_root), prepare=True)
            except StorageError as exc:
                diagnostics.append({"diagnostic": "uba", "status": "blocked", "reason": str(exc)})
            except (OSError, ValueError):
                diagnostics.append({"diagnostic": "uba", "status": "blocked", "reason": "insumos indisponíveis"})
            else:
                purposes[diagnostic] = "required_for_uncontained_uba_diagnostic"
    rules = {} if is_cancelled() else firewall_states(purposes, is_cancelled=is_cancelled)
    rows = [{"program": str(path), "state": state, "purpose": purposes[path]} for path, state in rules.items()]
    return {"schema": 1, "projects": projects, "coordinator_bind": "127.0.0.1", "codex_app_server": "stdio",
            "cancelled": is_cancelled(),
            "host": {"worker_launch": launch, "git_for_edits": "available" if has_git else "unavailable"},
            "diagnostics": diagnostics,
            "firewall": rows, "owner_script": str(SCRIPT), "elevated_workers": False}
