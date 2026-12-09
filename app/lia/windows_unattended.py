"""Owner preparation and read-only Windows Firewall checks for Studio-owned tools."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from . import engine_process, godot
from .storage import StorageError


SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "Prepare-Unattended.ps1"
UBA_FILES = ("UbaCli.exe", "UbaHost.dll", "UbaDetours.dll", "UbaHost.toml")


def firewall_state(program):
    """Never elevate. Only an effective rule verified by the OS counts."""
    if os.name != "nt":
        return "unavailable"
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = engine_process.run_command([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive",
                                             "-File", str(SCRIPT), "-Program", str(program)], timeout=20)
        rows = json.loads(result.stdout.decode("utf-8-sig")) if not result.returncode else []
        if (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                and Path(rows[0]["Program"]) == program and rows[0]["State"] in ("prepared", "missing", "conflict")):
            return rows[0]["State"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        pass
    return "unavailable"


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


def preparation(storage, project_paths):
    from . import agent_runtime, headless_request_cli, project_source, unreal_adapter

    projects, programs = [], set()
    for path in project_paths:
        pid = headless_request_cli._linked_project(storage, path)
        _, descriptor, kind, _ = project_source.source_of(storage, pid)
        contract = agent_runtime.get_contract(storage, pid)
        clients = []
        for agent, settings in contract["agents"].items():
            exe = settings["executable"]
            clients.append({"agent": agent, "installed": Path(exe).is_file(),
                            "interactive": agent == "claude" and settings["billing"] == "subscription"})
        projects.append({"project": str(descriptor), "engine": kind, "runtime_enabled": contract["enabled"],
                         "clients": clients, "authentication": "rechecked_before_run"})
        if kind != "unreal":
            continue
        parent = storage.project_path(pid) / "unreal_worker"
        if parent.is_dir():
            for bundle in godot._local_path(parent).iterdir():
                if re.fullmatch(r"[a-f0-9]{24}-[a-f0-9]{8}", bundle.name):
                    exe = bundle / "ue" / unreal_adapter.CMD_REL
                    if exe.is_file():
                        programs.add(godot._local_path(exe))
    rows = [{"program": str(path), "state": firewall_state(path), "purpose": "optional_block_for_contained_editor"}
            for path in sorted(programs)]
    if engine_root := os.environ.get("LIA_TEST_UNREAL_CONTAINMENT_ROOT"):
        if os.environ.get("LIA_TEST_UNREAL_WINDOWS_KITS"):
            diagnostic = diagnostic_uba(Path(engine_root), prepare=True)
            rows.append({"program": str(diagnostic), "state": firewall_state(diagnostic),
                         "purpose": "required_for_uncontained_uba_diagnostic"})
    return {"schema": 1, "projects": projects, "coordinator_bind": "127.0.0.1", "codex_app_server": "stdio",
            "firewall": rows, "owner_script": str(SCRIPT), "elevated_workers": False}
