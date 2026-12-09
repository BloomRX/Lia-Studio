"""Opt-in UBT, UHT and Editor probes against disposable Unreal and AutoSDK copies."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import struct
import tempfile
import time
import unittest
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from uuid import UUID

from test_unreal_toolchain_containment import (
    _DOTNET, _SOURCE, _TEMP, _UBT, _command_output, _copy_inputs, _permissions, _prepare_private_package_temp,
)
from test_unreal_pie import PIE_TEST, PROJECT, create_fixture

from app.lia import engine_process, godot, resource_admission, unreal_adapter
from app.lia.storage import StorageError


_OPT_IN = "LIA_TEST_UNREAL_BUILD_CONTAINMENT"
_EDITOR_OPT_IN = "LIA_TEST_UNREAL_EDITOR_CONTAINMENT"
_AUTOMATION_OPT_IN = "LIA_TEST_UNREAL_AUTOMATION_CONTAINMENT"
_EXPORT_ACTIONS = "LIA_TEST_UNREAL_EXPORT_ACTIONS"
_REPLAY_ACTIONS = "LIA_TEST_UNREAL_REPLAY_ACTIONS"
_MSVC = "LIA_TEST_UNREAL_MSVC_ROOT"
_WINDOWS_KITS = "LIA_TEST_UNREAL_WINDOWS_KITS"
_MSVC_PACKAGE = "14.44.35207"
_MSVC_VERSION = "14.44.35228"
_SDK_VERSION = "10.0.22621.0"
_MAX_COPY_BYTES = 7 * 1024**3
_MEMORY_LIMIT = 2304 * 1024**2
_MIN_MEMORY = 1792 * 1024**2
_EXPORT_MIN_MEMORY = 1280 * 1024**2
_OUTPUT_RESERVE = 1024**3
_UHT_CONFIG = "Engine/Programs/UnrealHeaderTool/Config"
_MISSING_RUNTIME_SOURCE = re.compile(r"FilePatternSourceFileMissingException: Source file '([^\r\n]{1,2048})' does not exist")
_MISSING_EDITOR_DLL = re.compile(
    r"LogWindows: (?:File '([^\r\n]{1,2048}\.dll)' does not exist"
    r"|[ \t]*Missing import:[ \t]*([a-z0-9_.+-]{1,200}\.dll)[ \t]*\r?$)",
    re.IGNORECASE | re.MULTILINE,
)
_MISSING_EDITOR_CONTENT = re.compile(r"The uncooked file would be expected on disk at '([^\r\n]{1,2048})'\.")

_ENGINE_INPUTS = (
    "Engine/Binaries/Win64/UnrealEditor.exe",
    "Engine/Binaries/Win64/UnrealEditor.target",
    "Engine/Binaries/Win64/UnrealEditor.modules",
    "Engine/Binaries/Win64/UnrealEditor.version",
    "Engine/Binaries/Win64/UnrealBuildAccelerator/x64/UbaHost.toml",
    "Engine/Binaries/DotNET/AgentInterface.dll",
    "Engine/Binaries/ThirdParty/libsndfile/Win64",
    "Engine/Build/Windows",
    "Engine/Intermediate/Build/Win64/UnrealEditor",
    "Engine/Intermediate/Build/Win64/x64/UnrealEditor/Development",
    "Engine/Platforms/Windows",
    _UHT_CONFIG,
    "Engine/Shaders/Shaders.Build.cs",
    "Engine/Shaders/Public",
    "Engine/Shaders/Shared",
    "Engine/Source/UnrealEditor.Target.cs",
    "Engine/Source/UnrealGame.Target.cs",
    "Engine/Source/Programs/UnrealLightmass/Public",
    "Engine/Source/Developer",
    "Engine/Source/Editor",
    "Engine/Source/Runtime",
    "Engine/Source/ThirdParty",
)


_EDITOR_INPUTS = (
    "Engine/Binaries/Win64/UnrealEditor-Cmd.exe", "Engine/Binaries/Win64/UnrealEditor.modules",
    "Engine/Binaries/Win64/UnrealEditor.version", "Engine/Binaries/Win64/UnrealEditor.uclasses",
    # Native imports of UnrealEditor-UnrealEd and UnrealEditor-Core, outside the module map.
    "Engine/Binaries/Win64/libfbxsdk.dll", "Engine/Binaries/Win64/tbbmalloc.dll",
    "Engine/Binaries/Win64/tbb12.dll", "Engine/Binaries/Win64/embree4.dll",
    "Engine/Binaries/Win64/astcenc_thunk_win64_5.0.1.dll",
    "Engine/Binaries/Win64/oo2tex_win64_2.9.16.dll",
    "Engine/Binaries/Win64/metalirconverter.dll",
    "Engine/Binaries/ThirdParty/Ogg/Win64/VS2015", "Engine/Binaries/ThirdParty/Vorbis/Win64/VS2015",
    "Engine/Binaries/ThirdParty/ShaderConductor/Win64",
    "Engine/Binaries/Win64/UnrealEditor.target", "Engine/Build/Build.version", "Engine/Build/InstalledBuild.txt",
    "Engine/Config", "Engine/Shaders", "Engine/Content/Internationalization/icudt78l",
    "Engine/Content/Maps/Entry.umap", "Engine/Content/Maps/Entry_BuiltData.uasset",
    "Engine/Content/Slate", "Engine/Content/EngineFonts", "Engine/Content/EngineMaterials", "Engine/Content/EngineMeshes",
    "Engine/Content/EngineResources", "Engine/Content/Editor", "Engine/Content/EditorMaterials",
    "Engine/Content/EditorMeshes", "Engine/Content/EditorResources",
    "Engine/Content/EngineDamageTypes", "Engine/Content/EngineDebugMaterials",
    "Engine/Content/EditorLandscapeResources", "Engine/Content/VREditor", "Engine/Content/Animation",
    "Engine/Content/Functions", "Engine/Content/BasicShapes", "Engine/Content/BufferVisualization",
    "Engine/Content/ArtTools", "Engine/Content/MapTemplates",
)


def _copy_build_inputs(inputs, fixture, previous_bytes, *, report_groups=True, reuse=False):
    """Inventory first, then make regular-file copies under the fixture."""
    groups = []
    total = previous_bytes
    for source, destination in inputs:
        files = []
        group_start = total
        pending = [(godot._local_path(source), destination)]
        while pending:
            original, copy = pending.pop()
            info = original.lstat()
            if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                raise OSError(f"insumo da fixture é link ou junction: {original}")
            if stat.S_ISDIR(info.st_mode):
                pending.extend((child, copy / child.name) for child in original.iterdir())
                continue
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"insumo da fixture não é arquivo regular: {original}")
            if reuse and os.path.lexists(copy):
                if unreal_adapter._binary_digest(original) != unreal_adapter._binary_digest(copy):
                    raise OSError(f"insumo privado mudou entre build e Editor: {copy.relative_to(fixture)}")
                continue
            total += info.st_size
            if total > _MAX_COPY_BYTES:
                raise OSError(f"insumos do build excedem {_MAX_COPY_BYTES} bytes")
            files.append((original, copy))
        groups.append((destination, files, total - group_start))
    if shutil.disk_usage(fixture).free < total - previous_bytes + _OUTPUT_RESERVE:
        raise OSError("espaço livre insuficiente para insumos e artefatos do build")
    for destination, files, size in groups:
        for original, copy in files:
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, copy)
        if report_groups:
            print(f"UBT: {destination.relative_to(fixture)} copiado ({len(files):,} arquivos; {size:,} bytes)",
                  flush=True)
    return total


def _private_environment(home, dotnet, autosdk):
    environment = engine_process.build_env()
    environment.update({name: str(home) for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")})
    environment.update({
        "HOMEDRIVE": home.drive,
        "HOMEPATH": str(home)[len(home.drive):],
        "PATH": os.pathsep.join((str(dotnet.parent), str(Path(os.environ["SystemRoot"]) / "System32"))),
        "DOTNET_ROOT": str(dotnet.parent),
        "DOTNET_CLI_HOME": str(home),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "UE_SDKS_ROOT": str(autosdk),
    })
    return environment


def _fixture_permissions(profile, root, work, *read_only):
    sid = "*" + profile.sid
    _permissions(root, "/grant:r", f"{sid}:(RX)")
    for folder in read_only:
        _permissions(folder, "/grant:r", f"{sid}:(OI)(CI)(RX)")
    _permissions(work, "/grant:r", f"{sid}:(OI)(CI)(M)")
    _permissions(work, "/setintegritylevel", "(OI)(CI)L")


def _log_tail(path, limit=256 * 1024):
    try:
        with godot._local_path(path).open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(max(0, size - limit))
            return stream.read(limit).decode("utf-8", errors="replace")
    except (OSError, StorageError):
        return ""


def _missing_runtime_files(log, source, engine, *, editor=False):
    """A trusted fixture can repair missing inputs inside its private engine copy."""
    inputs = {}
    binaries = Path("Engine/Binaries")
    pattern = _MISSING_EDITOR_DLL if editor else _MISSING_RUNTIME_SOURCE
    for match in pattern.finditer(log):
        value = next(group for group in match.groups() if group).replace("\\", "/")
        if editor:
            if value.startswith("../../../Engine/Binaries/"):
                value = str(engine / value.removeprefix("../../../"))
            elif value == Path(value).name:
                value = str(engine / binaries / "Win64" / value)
        requested = Path(value)
        if not requested.is_relative_to(engine):
            continue
        relative = requested.relative_to(engine)
        if not relative.is_relative_to(binaries) or any(part == ".." or ":" in part for part in relative.parts):
            continue
        try:
            parent = next(parent for parent in requested.parents if os.path.lexists(parent))
            godot._local_path(parent)
            if os.path.lexists(requested):
                continue
            installed = godot._local_path(source / relative)
        except StorageError:
            continue
        if installed.is_file():
            inputs[requested] = installed
    return [(installed, requested) for requested, installed in inputs.items()]


def _missing_editor_packages(log, source, engine):
    """Recover engine-owned package files named by the loader in a disposable fixture."""
    content = engine / "Engine/Content"
    copies = {}
    for value in _MISSING_EDITOR_CONTENT.findall(log):
        package = Path(value)
        if not package.is_relative_to(content):
            continue
        relative = package.relative_to(engine)
        if any(part == ".." or ":" in part for part in relative.parts):
            continue
        try:
            parent = next(parent for parent in package.parents if os.path.lexists(parent))
            godot._local_path(parent)
        except StorageError:
            continue
        for suffix in (".uasset", ".umap", ".uexp", ".ubulk", ".uptnl"):
            requested = package.with_suffix(suffix)
            if os.path.lexists(requested):
                continue
            try:
                installed = godot._local_path((source / relative).with_suffix(suffix))
            except StorageError:
                continue
            if installed.is_file():
                copies[requested] = installed
    return [(installed, requested) for requested, installed in copies.items()]


@dataclass(frozen=True)
class _BuildAction:
    kind: str
    tool: Path
    directory: Path
    arguments: str
    outputs: tuple[Path, ...]


def _exported_actions(path, engine, work, expected_tools):
    """Inspect the fixture's native plan without importing its environment or launching actions."""
    with godot._local_path(path).open("rb") as stream:
        data = stream.read(1024**2 + 1)
    if len(data) > 1024**2:
        raise ValueError("grafo da fixture excede 1 MiB")
    plan = json.loads(data)
    if not isinstance(plan, dict) or not isinstance(plan.get("Environment"), dict):
        raise ValueError("exportação UBT sem Environment")
    actions = plan.get("Actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 32:
        raise ValueError("quantidade de ações fora dos limites da fixture")
    steps = {}
    dependencies = {}
    for action in actions:
        action_id = action.get("Id") if isinstance(action, dict) else None
        if type(action_id) is not int or action_id < 0 or action_id in steps:
            raise ValueError("ID de ação inválido ou duplicado")
        prerequisites = action.get("PrerequisiteActions")
        if not isinstance(prerequisites, list) or any(type(item) is not int for item in prerequisites):
            raise ValueError(f"pré-requisitos inválidos na ação {action_id}")
        root_paths = action.get("RootPaths")
        if not isinstance(root_paths, dict) or root_paths.get("bUseVfs") is not False:
            raise ValueError(f"ação {action_id} exige caminhos virtuais ou omite o modo de caminho")
        kind = action.get("Type")
        if any(type(action.get(key)) is not str for key in ("CommandPath", "WorkingDirectory", "CommandArguments", "Type")):
            raise ValueError(f"comando inválido na ação {action_id}")
        tool = godot._local_path(Path(action["CommandPath"]))
        if not tool.is_file() or (kind, tool) not in expected_tools:
            raise ValueError(f"ferramenta inesperada na ação {action_id}: {tool.name}")
        directory = godot._local_path(Path(action["WorkingDirectory"]))
        if not directory.is_dir() or not any(directory.is_relative_to(root) for root in (engine, work)):
            raise ValueError(f"diretório fora da fixture na ação {action_id}")
        outputs = action.get("ProducedItems")
        deletions = action.get("DeleteItems")
        dependency_list = [action["DependencyListFile"]] if "DependencyListFile" in action else []
        if not isinstance(outputs, list) or not isinstance(deletions, list):
            raise ValueError(f"lista de saídas inválida na ação {action_id}")
        for value in (*outputs, *deletions, *dependency_list):
            if type(value) is not str:
                raise ValueError(f"saída inválida na ação {action_id}")
            output = Path(value)
            if (work not in output.parents
                    or any(part == ".." or ":" in part or part.rstrip(" .") != part for part in output.parts[1:])):
                raise ValueError(f"saída fora da área gravável da fixture na ação {action_id}")
        steps[action_id] = _BuildAction(kind, tool, directory, action["CommandArguments"], tuple(map(Path, outputs)))
        dependencies[action_id] = prerequisites
    if any(item not in steps for prerequisites in dependencies.values() for item in prerequisites):
        raise ValueError("grafo da fixture referencia uma ação ausente")
    try:
        return [steps[action_id] for action_id in TopologicalSorter(dependencies).static_order()]
    except CycleError as error:
        raise ValueError("grafo da fixture tem pré-requisitos cíclicos") from error


def _windows_arguments(text):
    import ctypes as ct
    from ctypes import wintypes as wt

    if "\x00" in text or len(text) > 32_000:
        raise ValueError("argumentos Windows fora do limite da fixture")
    split = ct.WinDLL("shell32", use_last_error=True, winmode=0x800).CommandLineToArgvW
    split.argtypes = wt.LPCWSTR, ct.POINTER(ct.c_int)
    split.restype = ct.POINTER(wt.LPWSTR)
    release = ct.WinDLL("kernel32", winmode=0x800).LocalFree
    release.argtypes = (wt.HLOCAL,)
    release.restype = wt.HLOCAL
    count = ct.c_int()
    argv = split("fixture.exe " + text, ct.byref(count))
    if not argv:
        raise ct.WinError(ct.get_last_error())
    try:
        return argv[1:count.value]
    finally:
        release(argv)


def _private_instructions(value, project, suffix):
    file = Path(value)
    if not file.is_relative_to(project / "Intermediate") or file.suffix.casefold() != suffix:
        raise ValueError("arquivo de instruções fora do Intermediate da fixture")
    file = godot._local_path(file)
    with file.open("rb") as stream:
        data = stream.read(1024**2 + 1)
    if len(data) > 1024**2:
        raise ValueError("arquivo de instruções acima de 1 MiB")
    return file, data


def _replay_argv(action, engine, project, sdk):
    """Use only action forms emitted for this disposable, trusted C++ target."""
    argv = _windows_arguments(action.arguments)
    tool = action.tool.name.casefold()
    if tool in ("cl.exe", "link.exe"):
        response = argv[1:] if tool == "link.exe" and argv[:1] == ["/LIB"] else argv
        if len(response) != 1 or not response[0].startswith("@"):
            raise ValueError("forma de compilação/link não reconhecida")
        pending = [response[0][1:]]
        checked = set()
        while pending:
            file, data = _private_instructions(pending.pop(), project, ".rsp")
            if file in checked or len(checked) >= 16:
                raise ValueError("referência repetida ou limite de arquivos de resposta excedido")
            checked.add(file)
            text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
            pending.extend(arg[1:] for line in text.splitlines() if "@" in line
                           for arg in _windows_arguments(line) if arg.startswith("@"))
    elif tool == "rc.exe":
        resource = engine / "Engine/Build/Windows/Resources/Default.rc2"
        if (len(argv) < 4 or argv[-3] != "/fo" or Path(argv[-2]) not in action.outputs
                or (action.directory / argv[-1]).resolve() != resource):
            raise ValueError("ação de recursos fora do alvo descartável")
        for i, arg in enumerate(argv[:-1]):
            if arg == "/I":
                include = (action.directory / argv[i + 1]).resolve()
                if not any(include.is_relative_to(root) for root in (engine, sdk, project)):
                    raise ValueError("include do compilador de recursos fora da fixture")
    elif action.kind == "WriteMetadata":
        if (len(argv) != 5 or Path(argv[0]) != engine / _UBT / "UnrealBuildTool.dll"
                or not argv[1].startswith("-Session=") or argv[2] != "-Mode=WriteMetadata"
                or not argv[3].startswith("-Input=") or argv[4] != "-Version=4"):
            raise ValueError("ação de metadados fora do contrato da UE 5.9")
        UUID(argv[1].removeprefix("-Session="))
        _, payload = _private_instructions(argv[3].removeprefix("-Input="), project, ".json")
        data = json.loads(payload)
        if version := data.get("VersionFile"):
            version = Path(version)
            if not version.is_relative_to(engine) and not version.is_relative_to(project):
                raise ValueError("versão usada para metadata fora da fixture")
            godot._local_path(version)
        destinations = [value for key in ("ReceiptFile", "VersionFile") if (value := data.get(key))
                        and (key == "ReceiptFile" or data.get("Version") is not None)]
        for key in ("FileToManifest", "FileToLoadOrderManifest", "FileToClassManifestInputs",
                    "FileToExecutableClassManifestInputs"):
            destinations.extend((data.get(key) or {}).keys())
        if set(map(Path, destinations)) != set(action.outputs):
            raise ValueError("destinos de metadata divergem do grafo autorizado")
    else:
        raise ValueError("ferramenta sem contrato de replay para esta fixture")
    return [str(action.tool), *argv]


class BuildPreparationTest(unittest.TestCase):
    def test_reuses_identical_inputs_without_resetting_the_copy_budget(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        installed, fixture = root / "installed", root / "fixture"
        installed.mkdir()
        fixture.mkdir()
        source, staged = installed / "Default.ini", fixture / "Default.ini"
        source.write_bytes(b"first")
        self.assertEqual(_copy_build_inputs([(source, staged)], fixture, 0, report_groups=False), 5)
        self.assertEqual(_copy_build_inputs([(source, staged)], fixture, 5, report_groups=False, reuse=True), 5)
        staged.write_bytes(b"other")
        with self.assertRaisesRegex(OSError, "insumo privado mudou"):
            _copy_build_inputs([(source, staged)], fixture, 5, report_groups=False, reuse=True)
        self.assertEqual(staged.read_bytes(), b"other")

    @unittest.skipUnless(os.name == "nt", "interpretação nativa da linha de comando do Windows")
    def test_replay_checks_response_files_and_preserves_resource_argument_quoting(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        engine, project, sdk = (root / name for name in ("ue", "game", "Private SDK"))
        directory = engine / "Engine/Source"
        directory.mkdir(parents=True)
        include = sdk / "Headers Space"
        include.mkdir(parents=True)
        intermediate = project / "Intermediate"
        intermediate.mkdir(parents=True)
        response = intermediate / "base flags.rsp"
        nested = intermediate / "nested flags.rsp"
        response.write_text(f'@"{nested}"\n', encoding="utf-8")
        nested.write_text("/nologo\n", encoding="utf-16")
        compile_action = _BuildAction("Compile", sdk / "cl.exe", directory, f'@"{response}"', ())
        self.assertEqual(_replay_argv(compile_action, engine, project, sdk), [str(compile_action.tool), f"@{response}"])
        nested.write_text(f'@"{root / "external.rsp"}"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "fora do Intermediate"):
            _replay_argv(compile_action, engine, project, sdk)

        result = intermediate / "Default.rc2.res"
        resource_action = _BuildAction(
            "Compile", sdk / "rc.exe", directory,
            f'/nologo /I "{include}" /DNAME="Lia Fixture" /fo "{result}" "../Build/Windows/Resources/Default.rc2"',
            (result,),
        )
        self.assertEqual(_replay_argv(resource_action, engine, project, sdk), [
            str(resource_action.tool), "/nologo", "/I", str(include), "/DNAME=Lia Fixture",
            "/fo", str(result), "../Build/Windows/Resources/Default.rc2",
        ])

    @unittest.skipUnless(os.name == "nt", "interpretação nativa da linha de comando do Windows")
    def test_replay_requires_declared_metadata_destinations(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        engine, project, sdk = (root / name for name in ("ue", "game", "sdk"))
        directory = engine / "Engine/Source"
        directory.mkdir(parents=True)
        target = project / "Intermediate/TargetMetadata.json"
        target.parent.mkdir(parents=True)
        receipt = project / "Binaries/Win64/LiaPieSmokeEditor.target"
        module = receipt.with_name("UnrealEditor.modules")
        data = {"ReceiptFile": str(receipt), "FileToManifest": {str(module): {}}, "Version": None}
        command = (f'"{engine / _UBT / "UnrealBuildTool.dll"}" '
                   '-Session="{a70cf48f-c2a4-4dfa-bb04-2cc0dce2db89}" '
                   f'-Mode=WriteMetadata -Input="{target}" -Version=4')
        action = _BuildAction("WriteMetadata", sdk / "dotnet.exe", directory, command, (receipt, module))
        target.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("-Version=4", _replay_argv(action, engine, project, sdk))
        data["ReceiptFile"] = str(root / "unexpected.target")
        target.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "divergem"):
            _replay_argv(action, engine, project, sdk)

    def test_inspects_ubt_export_in_dependency_order(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        tool = root / "cl.exe"
        tool.touch()
        plan = root / "Actions.json"
        engine, work = root / "ue", root / "work"
        engine.mkdir()
        work.mkdir()

        def action(action_id, prerequisites, **fields):
            return {
                "Id": action_id, "Type": "Compile", "CommandPath": str(tool), "WorkingDirectory": str(engine),
                "CommandArguments": "/nologo @fixture.rsp", "PrerequisiteActions": prerequisites,
                "RootPaths": {"bUseVfs": False}, "DeleteItems": [],
                "ProducedItems": [str(work / f"{action_id}.obj")], **fields,
            }

        def inspect(actions):
            plan.write_text(json.dumps({"Environment": {"CL": "/invalid"}, "Actions": actions}), encoding="utf-8")
            return _exported_actions(plan, engine, work, {("Compile", tool)})

        steps = inspect([action(0, [1]), action(1, [])])
        self.assertEqual([step.outputs[0].name for step in steps], ["1.obj", "0.obj"])
        for actions, error in (
            ([action(0, [1])], "ausente"),
            ([action(0, [1]), action(1, [0])], "cíclicos"),
            ([action(0, []), action(0, [])], "duplicado"),
            ([action(0, [], RootPaths={"bUseVfs": True})], "virtuais"),
            ([action(0, [], Type="BuildProject")], "ferramenta inesperada"),
            ([action(0, [], ProducedItems=[str(work / "../outside.obj")])], "saída fora"),
            ([action(0, [], DeleteItems=[str(engine / "installed.dll")])], "saída fora"),
            ([action(0, [], DependencyListFile=str(work / "0.obj:data"))], "saída fora"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                inspect(actions)

    def test_runtime_recovery_copies_only_new_inputs_beneath_private_engine_binaries(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, engine = root / "installed", root / "fixture owner's copy"
        relative = Path("Engine/Binaries/DotNET/AgentInterface.dll")
        installed, requested = source / relative, engine / relative
        installed.parent.mkdir(parents=True)
        installed.touch()
        requested.parent.mkdir(parents=True)
        invalid = (root / relative, engine / "work/other.dll", engine / "Engine/Binaries/../../other.dll",
                   engine / "Engine/Binaries/missing.dll")
        log = "\n".join(f"FilePatternSourceFileMissingException: Source file '{file}' does not exist"
                        for file in (requested, *invalid, requested))
        self.assertEqual(_missing_runtime_files(log, source, engine), [(installed, requested)])
        requested.touch()
        self.assertEqual(_missing_runtime_files(log, source, engine), [])

    def test_editor_recovery_maps_only_local_loader_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, engine = root / "installed", root / "private"
        relative = Path("Engine/Binaries/ThirdParty/ShaderConductor/Win64/dxil.dll")
        installed, requested = source / relative, engine / relative
        installed.parent.mkdir(parents=True)
        installed.touch()
        engine.mkdir()
        import_path = Path("Engine/Binaries/Win64/tbb12.dll")
        (source / import_path).parent.mkdir(parents=True)
        (source / import_path).touch()
        log = "\n".join(f"LogWindows: File '{file}' does not exist" for file in (
            "../../../Engine/Binaries/ThirdParty/ShaderConductor/Win64/dxil.dll",
            "../../../Engine/Binaries/../../elsewhere.dll", str(root / "outside.dll"),
        ))
        log += "\nLogWindows:   Missing import: tbb12.dll\r\nLogWindows:   Missing import: ../../outside.dll"
        self.assertEqual(_missing_runtime_files(log, source, engine, editor=True),
                         [(installed, requested), (source / import_path, engine / import_path)])

    def test_editor_package_recovery_uses_only_missing_engine_content(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source, engine = root / "installed", root / "private"
        relative = Path("Engine/Content/Functions/CameraDepthFade")
        engine.mkdir()
        (source / relative).parent.mkdir(parents=True)
        for suffix in (".uasset", ".ubulk"):
            (source / relative).with_suffix(suffix).touch()
        log = "\n".join(f"The uncooked file would be expected on disk at '{path}'. Perhaps it has been deleted?"
                        for path in (engine / relative, engine / "Engine/Content/../outside", root / relative))
        self.assertEqual(_missing_editor_packages(log, source, engine), [
            ((source / relative).with_suffix(suffix), (engine / relative).with_suffix(suffix))
            for suffix in (".uasset", ".ubulk")
        ])


@unittest.skipUnless(
    os.name == "nt" and os.environ.get(_OPT_IN) == "1",
    f"Build UBT local opt-in via {_OPT_IN}=1",
)
class UnrealBuildContainmentTest(unittest.TestCase):
    def job_memory(self, maximum=_MEMORY_LIMIT, minimum=_MIN_MEMORY):
        pressure = resource_admission.status()
        free = pressure["memory_available_bytes"]
        self.assertIsNotNone(free, "não foi possível medir a memória livre antes de iniciar a Unreal")
        budget = min(free - pressure["memory_headroom_bytes"], maximum)
        self.assertGreaterEqual(budget, minimum, "memória livre insuficiente para a execução isolada")
        return free, budget

    def test_uht_requires_delegate_config_in_appcontainer(self):
        from app.lia.windows_appcontainer import Profile

        source = godot._local_path(Path(os.environ[_SOURCE]))
        fixtures = godot._local_path(Path(os.environ[_TEMP]))
        self.assertNotIn(source, (fixtures, *fixtures.parents))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="uht-", dir=fixtures)))
        engine, work = root / "ue", root / "work"
        engine.mkdir()
        work.mkdir()
        _copy_inputs(source, engine)
        project = work / "DelegateSmoke.uproject"
        project.write_text('{"FileVersion":3}', encoding="utf-8")
        header = work / "DelegateSmoke.h"
        # Stop after recognizing the macro, before UHT needs engine reflection types.
        header.write_text('#pragma once\n#include "DelegateSmoke.generated.h"\n'
                          'DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam;\n', encoding="utf-8")
        manifest = work / "DelegateSmoke.uhtmanifest"
        manifest.write_text(json.dumps({
            "RootLocalPath": str(engine), "TargetName": "DelegateSmoke", "IsGameTarget": True,
            "Modules": [{"Name": "DelegateSmoke", "ModuleType": "GameRuntime", "BaseDirectory": str(work),
                         "IncludePaths": [str(work)], "OutputDirectory": str(work), "PublicHeaders": [str(header)],
                         "UHTGeneratedCodeVersion": "V2"}],
        }), encoding="utf-8")
        dotnet = engine / _DOTNET / "dotnet.exe"
        command = [dotnet, engine / _UBT / "UnrealBuildTool.dll", "-Mode=UnrealHeaderTool", project, manifest,
                   "-NoOutput", "-NoDefaultExporters", "-NoGoWide", "-ReportEmptyHeaders", f"-Log={work / 'Uht.log'}"]
        with Profile(least_privileged=False) as profile:
            _fixture_permissions(profile, root, work, engine)
            env = _private_environment(work, dotnet, work)
            negative = _command_output(command, work, env, appcontainer=profile)
            self.assertEqual(negative["exit_code"], 6, negative)
            missing_suffix = ("expected 'DECLARE_DYNAMIC_MULTICAST_DELEGATE' but found "
                              "'DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam'")
            self.assertIn(missing_suffix, negative["stdout"] + negative["stderr"], negative)
            _copy_build_inputs([(source / _UHT_CONFIG, engine / _UHT_CONFIG)], root, 0)
            positive = _command_output(command, work, env, appcontainer=profile)
        self.assertEqual(positive["exit_code"], 6, positive)
        output = positive["stdout"] + positive["stderr"]
        self.assertNotIn(missing_suffix, output, positive)
        self.assertIn("Found ';' when expecting '('", output, positive)

    def test_ubt_builds_project_dll_using_private_toolchain_in_appcontainer(self):
        from app.lia.windows_appcontainer import Profile

        files = {name: godot._local_path(Path(os.environ[name])) for name in (_SOURCE, _TEMP, _MSVC, _WINDOWS_KITS)}
        source, fixtures, msvc, kits = (files[name] for name in (_SOURCE, _TEMP, _MSVC, _WINDOWS_KITS))
        for input_root in (source, msvc, kits):
            self.assertTrue(input_root.is_dir(), input_root)
            self.assertNotEqual(input_root, fixtures)
            self.assertNotIn(input_root, fixtures.parents)
            self.assertNotIn(fixtures, input_root.parents)
        self.assertEqual(msvc.name, _MSVC_PACKAGE, "informe a raiz versionada do pacote MSVC 2022")
        export_actions = os.environ.get(_EXPORT_ACTIONS) == "1"
        replay_actions = os.environ.get(_REPLAY_ACTIONS) == "1"
        automation = os.environ.get(_AUTOMATION_OPT_IN) == "1"
        self.assertFalse(replay_actions and not export_actions, f"{_REPLAY_ACTIONS} requer {_EXPORT_ACTIONS}")
        self.assertFalse(automation and export_actions and not replay_actions,
                         f"{_AUTOMATION_OPT_IN} requer uma DLL compilada na fixture")
        # Export stops before cl.exe, link.exe and the other scheduled actions.
        minimum = _EXPORT_MIN_MEMORY if export_actions else _MIN_MEMORY
        self.job_memory(minimum=minimum)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ubt-", dir=fixtures)))
        print(f"UBT: preparando fixture em {root}", flush=True)
        engine, work, autosdk = (root / name for name in ("ue", "work", "sdk"))
        for folder in (engine, work, autosdk):
            folder.mkdir()
        toolchain = autosdk / "HostWin64/Win64/VS2022" / _MSVC_PACKAGE
        sdk = autosdk / "HostWin64/Win64/Windows Kits/10"
        msvc_paths = ("bin/Hostx64/x64", "include", "lib/x64")
        sdk_paths = tuple(path.format(version=_SDK_VERSION) for path in (
            "Include/{version}", "Lib/{version}/um/x64", "Lib/{version}/ucrt/x64", "bin/{version}/x64",
        ))
        copied = _copy_build_inputs(
            [(source / path, engine / path) for path in _ENGINE_INPUTS]
            + [(msvc / path, toolchain / path) for path in msvc_paths]
            + [(kits / path, sdk / path) for path in sdk_paths],
            root, _copy_inputs(source, engine),
        )
        print(f"UBT: staged {copied:,} bytes", flush=True)
        descriptor = create_fixture(work / "game", "5.9")
        project = json.loads(descriptor.read_bytes())
        project["DisableEnginePluginsByDefault"] = True
        project["Plugins"] = []
        descriptor.write_text(json.dumps(project), encoding="utf-8")
        home = work / "home"
        home.mkdir()
        uba = work / "uba"
        uba.mkdir()
        dotnet = engine / _DOTNET / "dotnet.exe"
        config_cache = work / "XmlConfigCache.bin"
        config_cache.write_bytes(struct.pack("<iii", 2, 0, 0))
        logfile = work / "Build.log"
        command = [
            dotnet, engine / _UBT / "UnrealBuildTool.dll",
            PROJECT + "Editor", "Win64", "Development", f"-Project={descriptor}",
            "-UsePrecompiled", "-SkipPreBuildTargets", "-NoSharedPCH", "-MaxParallelActions=1",
            # UE 5.9 still uses the UBA executor with -NoUBA; that flag disables detouring.
            "-NoUBA", f"-UBARootDir={uba}", "-UBADisableRemote", "-nocache", "-UBAStoreCapacityGb=1",
            "-NoXGE", "-NoFASTBuild", "-NoSNDBS",
            "-Compiler=VisualStudio2022", f"-CompilerVersion={_MSVC_VERSION}", f"-WindowsSDKVersion={_SDK_VERSION}",
            # UBT reserves -Session for nested invocations. Top-level UBA needs its own trace.
            f"-XmlConfigCache={config_cache}", f"-Log={logfile}",
        ]
        actions_file = work / "Actions.json"
        if export_actions:
            command.extend(("-NoVFS", f"-WriteOutdatedActions={actions_file}"))
        with Profile(least_privileged=False) as profile:
            _fixture_permissions(profile, root, work, engine, autosdk)
            _prepare_private_package_temp(home, profile)
            deadline = time.monotonic() + 360
            while True:
                free, budget = self.job_memory(minimum=minimum)
                process = engine_process.start(
                    [str(value) for value in command], work, _private_environment(home, dotnet, autosdk),
                    appcontainer=profile, memory_limit_bytes=budget,
                )
                try:
                    print(f"UBT: PID {process.pid}; free physical memory {free:,} bytes; Job limit {budget:,} bytes", flush=True)
                    result = process.wait(max(0, deadline - time.monotonic()))
                finally:
                    process.close()
                    print(f"UBT: métricas do Job {process.resource_usage()}", flush=True)
                log = _log_tail(logfile)
                if result["exit_code"] != 6 or time.monotonic() >= deadline:
                    break
                output = "\n".join((result["stdout"], result["stderr"], log))
                missing = _missing_runtime_files(output, source, engine)
                if not missing:
                    break
                copied = _copy_build_inputs(missing, root, copied)
                if time.monotonic() >= deadline:
                    break
        diagnostic = result["stdout"][-4000:] + result["stderr"][-4000:] + log[-6000:]
        expected_paths = {
            "Compiler:": toolchain / "bin/Hostx64/x64/cl.exe",
            "Linker:": toolchain / "bin/Hostx64/x64/link.exe",
            "Resource Compiler:": sdk / "bin" / _SDK_VERSION / "x64/rc.exe",
        }
        if not export_actions:
            expected_paths["UBA RootDir"] = uba
        missing = []
        log_lines = log.casefold().splitlines()
        for label, path in expected_paths.items():
            expected = f"{label} {path}".casefold()
            if any(expected in line for line in log_lines):
                print(f"UBT: comprovou {label} {path}", flush=True)
            else:
                missing.append(label)
        self.assertEqual(result["exit_code"], 0, diagnostic)
        self.assertFalse(missing, f"caminhos privados sem evidência no log: {', '.join(missing)}\n{diagnostic}")
        binaries = descriptor.parent / "Binaries/Win64"
        artifact = binaries / f"UnrealEditor-{PROJECT}.dll"
        if export_actions:
            compiler = expected_paths["Compiler:"]
            expected_tools = {
                ("Compile", compiler), ("Compile", expected_paths["Resource Compiler:"]),
                ("Link", expected_paths["Linker:"]), ("WriteMetadata", dotnet),
            }
            steps = _exported_actions(actions_file, engine, work, expected_tools)
            self.assertTrue(any(step.kind == "Link" and artifact in step.outputs for step in steps))
            self.assertFalse(artifact.exists(), "exportar o grafo não deve compilar a DLL")
            print(f"UBT: exportou {len(steps)} ações sem executar compilação: "
                  + ", ".join(f"{step.kind}/{step.tool.name}" for step in steps), flush=True)
            if not replay_actions:
                return

            # Authorize every action before starting the first tool. The export's
            # Environment is intentionally not consumed.
            self.assertEqual(sorted(step.tool.name.casefold() for step in steps),
                             ["cl.exe", "cl.exe", "dotnet.exe", "link.exe", "link.exe", "rc.exe"])
            prepared = [(step, _replay_argv(step, engine, descriptor.parent, autosdk)) for step in steps]
            env = _private_environment(home, dotnet, autosdk)
            env["PATH"] = os.pathsep.join((str(compiler.parent), str(expected_paths["Resource Compiler:"].parent),
                                          env["PATH"]))
            with Profile(least_privileged=False) as profile:
                _fixture_permissions(profile, root, work, engine, autosdk)
                _prepare_private_package_temp(home, profile)
                deadline = time.monotonic() + 180
                for step, argv in prepared:
                    remaining = deadline - time.monotonic()
                    self.assertGreater(remaining, 0, "prazo operacional de replay excedido")
                    _, budget = self.job_memory(minimum=_EXPORT_MIN_MEMORY)
                    print(f"UBT replay: {step.kind}/{step.tool.name} com limite de {budget:,} bytes", flush=True)
                    process = engine_process.start(argv, step.directory, env,
                                                   appcontainer=profile, memory_limit_bytes=budget)
                    try:
                        step_result = process.wait(remaining)
                    finally:
                        process.close()
                        print(f"UBT replay: métricas do Job {process.resource_usage()}", flush=True)
                    self.assertEqual(step_result["exit_code"], 0,
                                     step_result["stdout"][-4000:] + step_result["stderr"][-4000:])
                    if step.kind == "WriteMetadata":
                        self.assertTrue(all(godot._local_path(output).is_file() for output in step.outputs),
                                        "WriteMetadata não produziu todos os metadados declarados")
        engine_evidence = unreal_adapter._editor_engine_evidence(engine)
        self.assertIsNotNone(engine_evidence)
        evidence = unreal_adapter._editor_artifacts(descriptor, PROJECT + "Editor", "Development", engine_evidence)
        self.assertIsNotNone(evidence, "recibo e mapa de módulos não qualificam a DLL da fixture")
        sha256, size = unreal_adapter._binary_digest(artifact, editor_dll=True)
        print(f"UBT: comprovou compilação e link de {artifact.name} ({size:,} bytes), "
              f"SHA-256 {sha256}, MSVC {_MSVC_VERSION}, Windows SDK {_SDK_VERSION}", flush=True)
        if automation:
            self._verify_pie(source, engine, descriptor, engine_evidence, evidence, previous_bytes=copied)

    def _verify_pie(self, source, engine, descriptor, engine_evidence, evidence, *, previous_bytes):
        self._prepare_editor_target_info(engine, descriptor)
        rid = "fa0100000000"
        artifact = descriptor.parent / "Binaries/Win64" / f"UnrealEditor-{PROJECT}.dll"
        sha256, _ = unreal_adapter._binary_digest(artifact, editor_dll=True)
        command = unreal_adapter.build_argv({"root": str(engine)}, descriptor, "test", test_filter=PIE_TEST, rid=rid)
        logfile = engine.parent / "work" / "EditorAutomation.log"
        directory = unreal_adapter.report_dir(descriptor, rid)
        self.assertFalse(directory.exists())
        result, log = self._editor_run(source, engine, command, logfile,
                                       previous_bytes=previous_bytes, report_directory=directory)
        diagnostic = result["stdout"][-3000:] + result["stderr"][-3000:] + log[-8000:]
        self.assertEqual(result["exit_code"], 0, diagnostic)
        report = unreal_adapter.read_automation_report(directory)
        self.assertIsNotNone(report, diagnostic)
        self.assertEqual((report["total"], report["succeeded"], report["failed"]), (1, 1, 0), report)
        raw_report = unreal_adapter._evidence_bytes(directory / "index.json", 8 * 1024**2)
        self.assertIsNotNone(raw_report, diagnostic)
        self.assertEqual(hashlib.sha256(raw_report).hexdigest(), report["sha256"])
        [test] = json.loads(raw_report)["tests"]
        self.assertEqual((test.get("fullTestPath"), test.get("state")), (PIE_TEST, "Success"))
        self.assertIn(b"with a local PlayerController", raw_report)
        with logfile.open("r", encoding="utf-8", errors="replace") as stream:
            load = stream.read(8 * 1024**2).replace("\\", "/").casefold()
        self.assertIn(f"internalloadlibrary: '{PROJECT}' ('{artifact.as_posix()}')".casefold(), load)
        self.assertEqual(unreal_adapter._editor_engine_evidence(engine), engine_evidence)
        self.assertEqual(unreal_adapter._editor_artifacts(
            descriptor, PROJECT + "Editor", "Development", engine_evidence), evidence)
        print(f"PIE: {PIE_TEST} passou com a DLL SHA-256 {sha256}; relatório SHA-256 {report['sha256']}", flush=True)

    def _prepare_editor_target_info(self, engine, descriptor):
        from app.lia.windows_appcontainer import Profile

        root = engine.parent
        work = root / "work"
        home = work / "home"
        home.mkdir(exist_ok=True)
        dotnet = engine / _DOTNET / "dotnet.exe"
        output = descriptor.parent / "Intermediate/TargetInfo.json"
        candidate = output.with_name("LiaQueryTargets.json")
        self.assertFalse(os.path.lexists(candidate))
        config_cache = work / "EditorTargetXmlConfigCache.bin"
        config_cache.write_bytes(struct.pack("<iii", 2, 0, 0))
        command = [dotnet, engine / _UBT / "UnrealBuildTool.dll", "-Quiet", "-UsePrecompiled", "-Mode=QueryTargets",
                   f"-Project={descriptor}", f"-Output={candidate}", "-IncludeAllTargets", "-DontIncludeParentAssembly",
                   "-DontIncludeProgramTargets", f"-XmlConfigCache={config_cache}", f"-Log={work / 'EditorTargets.log'}"]
        with Profile(least_privileged=False) as profile:
            _fixture_permissions(profile, root, work, engine)
            _prepare_private_package_temp(home, profile)
            _, budget = self.job_memory(maximum=768 * 1024**2, minimum=256 * 1024**2)
            process = engine_process.start(list(map(str, command)), work, _private_environment(home, dotnet, work),
                                           appcontainer=profile, memory_limit_bytes=budget)
            try:
                result = process.wait(45)
            finally:
                process.close()
        self.assertEqual(result["exit_code"], 0, result)
        candidate = godot._local_path(candidate)
        targets = json.loads(candidate.read_bytes())["Targets"]
        target, = [item for item in targets if item["Name"] == PROJECT + "Editor" and item["Type"] == "Editor"]
        self.assertEqual((output.parent / target["Path"]).resolve(),
                         descriptor.parent / "Source" / f"{PROJECT}Editor.Target.cs")
        candidate.replace(output)

    def _editor_run(self, source, engine, command, logfile, *, previous_bytes=0, report_directory=None):
        from ctypes import WinDLL
        from app.lia.windows_appcontainer import Profile

        self.job_memory(3 * 1024**3, 2 * 1024**3)
        root, work = engine.parent, engine.parent / "work"
        binaries = Path("Engine/Binaries/Win64")
        modules = godot._local_path(source / binaries / "UnrealEditor.modules")
        module_names = set(json.loads(modules.read_bytes())["Modules"].values())
        self.assertTrue(1 <= len(module_names) <= 1024, "mapa de módulos da engine fora do limite da fixture")
        for name in module_names:
            self.assertTrue(name == Path(name).name and name.lower().endswith(".dll"), name)
        localization = source / "Engine/Content/Localization"
        additional = [binaries / name for name in sorted(module_names)]
        additional.extend(path.relative_to(source) for pattern in ("*/*.locmeta", "*/en/*.locres")
                          for path in localization.glob(pattern))
        copied = _copy_build_inputs(
            [(source / path, engine / path) for path in (*_EDITOR_INPUTS, *additional)],
            root, previous_bytes, report_groups=False, reuse=previous_bytes > 0,
        )
        command = [*command, "-NoCrashDialog", "-nop4", "-culture=en", "-DDC=(Memory=(Type=Memory))",
                   "-DDC-NoDefaultGraph", f"-UserDir={work}", f"-ABSLOG={logfile}"]
        env = {**engine_process.minimal_env(),
               **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(work)),
               "UE_SKIP_UBT_SDK_SETUP": "1"}
        with Profile(least_privileged=False) as profile:
            _fixture_permissions(profile, root, work, engine)
            _prepare_private_package_temp(work, profile)
            kernel = WinDLL("kernel32", winmode=0x00000800)
            deadline = time.monotonic() + 180
            while True:
                free, budget = self.job_memory(3 * 1024**3, 2 * 1024**3)
                # The child inherits this mode. Loader failures should reach the Job as exit codes.
                previous_mode = kernel.SetErrorMode(kernel.GetErrorMode() | 0x0001 | 0x0002)
                try:
                    process = engine_process.start(command, work, env, appcontainer=profile, memory_limit_bytes=budget)
                finally:
                    kernel.SetErrorMode(previous_mode)
                try:
                    print(f"Editor: PID {process.pid}, cópia de {copied:,} bytes, memória livre {free:,} bytes", flush=True)
                    result = process.wait(max(0, deadline - time.monotonic()))
                finally:
                    process.close()
                    print(f"Editor: métricas do Job {process.resource_usage()}", flush=True)
                log = _log_tail(logfile)
                if result["exit_code"] != 3 or time.monotonic() >= deadline:
                    break
                if report_directory is not None and report_directory.exists():
                    break  # Preserve evidence from the first attempt that emitted a report.
                missing = (_missing_runtime_files(log, source, engine, editor=True)
                           + _missing_editor_packages(log, source, engine))
                if not missing:
                    break
                copied = _copy_build_inputs(missing, root, copied)
                if time.monotonic() >= deadline:
                    break
        return result, log

    @unittest.skipUnless(os.environ.get(_EDITOR_OPT_IN) == "1", f"Editor NullRHI opt-in via {_EDITOR_OPT_IN}=1")
    def test_unreal_editor_dispatches_a_commandlet_in_appcontainer(self):
        source = godot._local_path(Path(os.environ[_SOURCE]))
        fixtures = godot._local_path(Path(os.environ[_TEMP]))
        self.assertNotIn(source, (fixtures, *fixtures.parents))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ue-editor-", dir=fixtures)))
        engine, work = root / "ue", root / "work"
        engine.mkdir()
        work.mkdir()
        print(f"Editor: preparando fixture em {root}", flush=True)
        project = work / "EditorProbe.uproject"
        project.write_text('{"FileVersion":3,"EngineAssociation":"5.9","DisableEnginePluginsByDefault":true}',
                           encoding="utf-8")
        logfile = work / "EditorProbe.log"
        # The actual commandlet reports invalid usage without modifying assets.
        command = [str(engine / unreal_adapter.CMD_REL), str(project), "-run=AssetRegistryDump", "-NullRHI",
                   "-Unattended", "-NoSound", "-NoSplash", "-stdout", "-FullStdOutLogOutput"]
        result, log = self._editor_run(source, engine, command, logfile)
        diagnostic = result["stdout"][-3000:] + result["stderr"][-3000:] + log[-8000:]
        self.assertEqual(result["exit_code"], 1, diagnostic)
        self.assertIn("Usage: -input <AssetRegistry.bin Filepath> -outdir", log, diagnostic)


if __name__ == "__main__":
    unittest.main()
