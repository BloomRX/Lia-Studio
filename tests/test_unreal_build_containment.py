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
from pathlib import Path

from test_unreal_toolchain_containment import (
    _DOTNET, _SOURCE, _TEMP, _UBT, _command_output, _copy_inputs,
)
from test_unreal_pie import PIE_TEST, PROJECT, create_fixture

from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import engine_process, godot, planning, resource_admission, unreal_adapter
from app.lia.storage import Storage, StorageError
from app.lia.unreal_build_plan import _BuildAction, _BuildPlanScope, _exported_actions, _replay_argv
from app.lia.windows_appcontainer import Profile, create_work_directory, prepare_workspace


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
    "Engine/Binaries/Win64/UnrealEditor-Cmd.exe",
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
    "Engine/Binaries/Win64/UnrealEditor.exe",
    "Engine/Binaries/Win64/UnrealEditor.version", "Engine/Binaries/Win64/UnrealEditor.uclasses",
    # Native imports of UnrealEditor-UnrealEd and UnrealEditor-Core, outside the module map.
    "Engine/Binaries/Win64/libfbxsdk.dll", "Engine/Binaries/Win64/tbbmalloc.dll",
    "Engine/Binaries/Win64/tbb12.dll", "Engine/Binaries/Win64/embree4.dll",
    "Engine/Binaries/Win64/astcenc_thunk_win64_5.0.1.dll",
    "Engine/Binaries/Win64/oo2tex_win64_2.9.16.dll",
    "Engine/Binaries/Win64/metalirconverter.dll",
    "Engine/Binaries/ThirdParty/Ogg/Win64/VS2015", "Engine/Binaries/ThirdParty/Vorbis/Win64/VS2015",
    "Engine/Binaries/ThirdParty/ShaderConductor/Win64",
    "Engine/Binaries/ThirdParty/Windows/WinPixEventRuntime/x64/WinPixEventRuntime.dll",
    "Engine/Binaries/ThirdParty/libsndfile/Win64/libsndfile-1.dll",
    "Engine/Binaries/ThirdParty/DbgHelp/dbghelp.dll",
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
    return env_for(EnvProfile.BUILD, os.environ, {
        **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(home)),
        "HOMEDRIVE": home.drive,
        "HOMEPATH": str(home)[len(home.drive):],
        "PATH": os.pathsep.join((str(dotnet.parent), str(Path(os.environ["SystemRoot"]) / "System32"))),
        "DOTNET_ROOT": str(dotnet.parent),
        "DOTNET_CLI_HOME": str(home),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "UE_SDKS_ROOT": str(autosdk),
    })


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


class BuildPreparationTest(unittest.TestCase):
    def build_plan_scope(self, *, sdk_name="sdk"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        engine, work, sdk = root / "ue", root / "work", root / sdk_name
        scope = _BuildPlanScope(
            engine, work, work / "game", sdk, sdk / "cl.exe", sdk / "link.exe", sdk / "rc.exe",
            engine / _DOTNET / "dotnet.exe", engine / _UBT / "UnrealBuildTool.dll",
            engine / "Engine/Build/Windows/Resources/Default.rc2",
        )
        (scope.project / "Intermediate").mkdir(parents=True)
        (engine / "Engine/Source").mkdir(parents=True)
        for path in (scope.compiler, scope.linker, scope.resource_compiler, scope.dotnet, scope.ubt,
                     scope.resource_source):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return scope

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
        scope = self.build_plan_scope(sdk_name="Private SDK")
        directory = scope.engine / "Engine/Source"
        include = scope.sdk / "Headers Space"
        include.mkdir(parents=True)
        intermediate = scope.project / "Intermediate"
        response = intermediate / "base flags.rsp"
        nested = intermediate / "nested flags.rsp"
        response.write_text(f'@"{nested}"\n', encoding="utf-8")
        nested.write_text("/nologo\n", encoding="utf-16")
        compile_action = _BuildAction("Compile", scope.compiler, directory, f'@"{response}"', ())
        self.assertEqual(_replay_argv(compile_action, scope), [str(compile_action.tool), f"@{response}"])
        nested.write_text(f'@"{scope.work / "external.rsp"}"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "fora do diretório autorizado"):
            _replay_argv(compile_action, scope)

        result = intermediate / "Default.rc2.res"
        resource_action = _BuildAction(
            "Compile", scope.resource_compiler, directory,
            f'/nologo /I "{include}" /DNAME="Lia Fixture" /fo "{result}" "../Build/Windows/Resources/Default.rc2"',
            (result,),
        )
        self.assertEqual(_replay_argv(resource_action, scope), [
            str(resource_action.tool), "/nologo", "/I", str(include), "/DNAME=Lia Fixture",
            "/fo", str(result), "../Build/Windows/Resources/Default.rc2",
        ])

    @unittest.skipUnless(os.name == "nt", "interpretação nativa da linha de comando do Windows")
    def test_replay_requires_declared_metadata_destinations(self):
        scope = self.build_plan_scope()
        directory = scope.engine / "Engine/Source"
        target = scope.project / "Intermediate/TargetMetadata.json"
        receipt = scope.project / "Binaries/Win64/LiaPieSmokeEditor.target"
        module = receipt.with_name("UnrealEditor.modules")
        data = {"ReceiptFile": str(receipt), "FileToManifest": {str(module): {}}, "Version": None}
        command = (f'"{scope.ubt}" '
                   '-Session="{a70cf48f-c2a4-4dfa-bb04-2cc0dce2db89}" '
                   f'-Mode=WriteMetadata -Input="{target}" -Version=4')
        action = _BuildAction("WriteMetadata", scope.dotnet, directory, command, (receipt, module))
        target.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("-Version=4", _replay_argv(action, scope))
        data["ReceiptFile"] = str(scope.work / "unexpected.target")
        target.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "divergem"):
            _replay_argv(action, scope)

    def test_inspects_ubt_export_in_dependency_order(self):
        scope = self.build_plan_scope()
        plan = scope.work / "Actions.json"

        def action(action_id, prerequisites, **fields):
            return {
                "Id": action_id, "Type": "Compile", "CommandPath": str(scope.compiler),
                "WorkingDirectory": str(scope.engine),
                "CommandArguments": "/nologo @fixture.rsp", "PrerequisiteActions": prerequisites,
                "RootPaths": {"bUseVfs": False}, "DeleteItems": [],
                "ProducedItems": [str(scope.project / f"{action_id}.obj")], **fields,
            }

        def inspect(actions):
            plan.write_text(json.dumps({"Environment": {"CL": "/invalid"}, "Actions": actions}), encoding="utf-8")
            return _exported_actions(plan, scope)

        steps = inspect([action(0, [1]), action(1, [])])
        self.assertEqual([step.outputs[0].name for step in steps], ["1.obj", "0.obj"])
        for actions, error in (
            ([action(0, [1])], "ausente"),
            ([action(0, [1]), action(1, [0])], "cíclicos"),
            ([action(0, []), action(0, [])], "duplicado"),
            ([action(0, [], RootPaths={"bUseVfs": True})], "virtuais"),
            ([action(0, [], Type="BuildProject")], "ferramenta inesperada"),
            ([action(0, [], ProducedItems=[str(scope.project / "../outside.obj")])], "saída fora"),
            ([action(0, [], DeleteItems=[str(scope.engine / "installed.dll")])], "saída fora"),
            ([action(0, [], DependencyListFile=str(scope.project / "0.obj:data"))], "saída fora"),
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
        source = godot._local_path(Path(os.environ[_SOURCE]))
        fixtures = godot._local_path(Path(os.environ[_TEMP]))
        self.assertNotIn(source, (fixtures, *fixtures.parents))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="uht-", dir=fixtures)))
        engine, work = root / "ue", root / "work"
        engine.mkdir()
        create_work_directory(work)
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
            prepare_workspace(profile, root, work, work, engine)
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
        create_work_directory(work)
        for folder in (engine, autosdk):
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
        expected_paths = {
            "Compiler:": toolchain / "bin/Hostx64/x64/cl.exe",
            "Linker:": toolchain / "bin/Hostx64/x64/link.exe",
            "Resource Compiler:": sdk / "bin" / _SDK_VERSION / "x64/rc.exe",
        }
        scope = _BuildPlanScope(
            engine, work, descriptor.parent, autosdk, expected_paths["Compiler:"], expected_paths["Linker:"],
            expected_paths["Resource Compiler:"], dotnet, engine / _UBT / "UnrealBuildTool.dll",
            engine / "Engine/Build/Windows/Resources/Default.rc2",
        )
        binaries = descriptor.parent / "Binaries/Win64"
        artifact = binaries / f"UnrealEditor-{PROJECT}.dll"
        self.assertFalse(artifact.exists())
        env = _private_environment(home, dotnet, autosdk)
        command = [str(value) for value in command]
        stored_build = None
        if replay_actions:
            stored_build = self._build_in_adapter(root, descriptor, scope)
            _, _, record = stored_build
            result = record["result"]
            home = work / f".build-home-{record['id']}"
            actions_file = home / "Actions.json"
            log = _log_tail(home / "Build.log")
            self.assertEqual(record["status"], "completed", result["code"] + "\n" + result["stderr"][-4000:] + log[-6000:])
            self.assertEqual(result["containment"], "appcontainer")
            self.assertGreaterEqual(result["resource_usage"]["job_process_count"], 7)
            print(f"UBT: adapter {record['id']}, métricas da execução composta {result['resource_usage']}", flush=True)
        else:
            with Profile(least_privileged=False) as profile:
                prepare_workspace(profile, root, work, home, engine, autosdk)
                deadline = time.monotonic() + 360
                while True:
                    free, budget = self.job_memory(minimum=minimum)
                    process = engine_process.start(command, work, env, appcontainer=profile, memory_limit_bytes=budget)
                    try:
                        print(f"UBT: PID {process.pid}; free physical memory {free:,} bytes; Job limit {budget:,} bytes",
                              flush=True)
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
        if export_actions:
            steps = _exported_actions(actions_file, scope)
            self.assertTrue(any(step.kind == "Link" and artifact in step.outputs for step in steps))
            print(f"UBT: exportou {len(steps)} ações: "
                  + ", ".join(f"{step.kind}/{step.tool.name}" for step in steps), flush=True)
            if not replay_actions:
                self.assertFalse(artifact.exists(), "exportar o grafo não deve compilar a DLL")
                return
            self.assertEqual(sorted(step.tool.name.casefold() for step in steps),
                             ["cl.exe", "cl.exe", "dotnet.exe", "link.exe", "link.exe", "rc.exe"])
            for step in steps:
                if step.kind == "WriteMetadata":
                    self.assertTrue(all(godot._local_path(output).is_file() for output in step.outputs),
                                    "WriteMetadata não produziu todos os metadados declarados")
        engine_evidence = unreal_adapter._editor_engine_evidence(engine)
        self.assertIsNotNone(engine_evidence)
        evidence = unreal_adapter._editor_artifacts(descriptor, PROJECT + "Editor", "Development", engine_evidence)
        self.assertIsNotNone(evidence, "recibo e mapa de módulos não qualificam a DLL da fixture")
        if stored_build is not None:
            self.assertEqual(stored_build[2]["result"]["editor_artifacts"], evidence)
        sha256, size = unreal_adapter._binary_digest(artifact, editor_dll=True)
        print(f"UBT: comprovou compilação e link de {artifact.name} ({size:,} bytes), "
              f"SHA-256 {sha256}, MSVC {_MSVC_VERSION}, Windows SDK {_SDK_VERSION}", flush=True)
        if automation:
            self._verify_pie(source, engine, descriptor, engine_evidence, evidence, previous_bytes=copied,
                             stored_build=stored_build)

    def _build_in_adapter(self, root, descriptor, scope):
        (descriptor.parent / ".gitignore").write_text("/Binaries/\n/Intermediate/\n/Saved/\n/DerivedDataCache/\n",
                                                       encoding="utf-8")
        for args in (("init", "-q"), ("add", "--", "."),
                     ("-c", "user.name=Lia Fixture", "-c", "user.email=fixture@example.invalid",
                      "commit", "-qm", "Fonte descartável")):
            step = engine_process.run_command(["git", "-c", "core.fsmonitor=false", *args], cwd=descriptor.parent,
                                              env=env_for(EnvProfile.GIT, os.environ), timeout=30)
            self.assertEqual(step.returncode, 0, step.stderr)
        store = Storage(root / "state")
        pid = store.create_project(PROJECT)["id"]
        mid = planning.create_module(store, pid, {"name": "Runtime"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "PIE da fixture"})["id"]
        inputs = unreal_adapter._PreparedBuildInputs(scope, _MSVC_VERSION, _SDK_VERSION)
        started = unreal_adapter.run(
            store, pid, {"action": "build", "uproject": str(descriptor), "target": PROJECT + "Editor",
                         "module_id": mid, "task_id": tid, "confirm": True},
            installs=[unreal_adapter.read_install(scope.engine)], prepared_root=root, prepared_build=inputs,
        )
        try:
            done = unreal_adapter.wait_for(store, pid, started["id"], timeout=540)
        except TimeoutError:
            unreal_adapter.cancel(store, pid, started["id"], {"confirm": True})
            unreal_adapter.wait_for(store, pid, started["id"], timeout=15)
            raise
        return store, pid, done

    def _verify_pie(self, source, engine, descriptor, engine_evidence, evidence, *, previous_bytes, stored_build=None):
        self._prepare_editor_target_info(engine, descriptor)
        copied = self._stage_editor(source, engine, previous_bytes)
        root = engine.parent
        artifact = descriptor.parent / "Binaries/Win64" / f"UnrealEditor-{PROJECT}.dll"
        sha256, _ = unreal_adapter._binary_digest(artifact, editor_dll=True)
        payload = {"action": "test", "uproject": str(descriptor), "test_filter": PIE_TEST, "confirm": True}
        if stored_build is None:
            store = Storage(root / "state")
            pid = store.create_project(PROJECT)["id"]
        else:
            store, pid, build = stored_build
            payload.update(build_run_id=build["id"], module_id=build["module_id"], task_id=build["task_id"])
        installs = [unreal_adapter.read_install(engine)]
        self.assertTrue(installs[0]["verified"], installs)
        started = unreal_adapter.run(store, pid, payload, installs=installs, prepared_root=root)
        rid = started["id"]
        logfile = root / "work" / f".editor-home-{rid}" / "Editor.log"
        try:
            done = unreal_adapter.wait_for(store, pid, rid, timeout=180)
        except TimeoutError:
            unreal_adapter.cancel(store, pid, rid, {"confirm": True})
            unreal_adapter.wait_for(store, pid, rid, timeout=15)
            raise
        reopened = Storage(root / "state")
        self.assertEqual(done, unreal_adapter.get_run(reopened, pid, rid))
        result, log = done["result"], _log_tail(logfile)
        diagnostic = result["stdout"][-3000:] + result["stderr"][-3000:] + log[-8000:]
        self.assertEqual(result["exit_code"], 0, diagnostic)
        self.assertEqual(done["status"], "completed", diagnostic)
        self.assertEqual(result["validation_status"], "passed")
        self.assertEqual(result["containment"], "appcontainer")
        if stored_build is not None:
            self.assertEqual(build, unreal_adapter.get_run(reopened, pid, build["id"]))
            self.assertEqual(result["build_prerequisite"]["id"], build["id"])
            self.assertEqual(result["build_prerequisite"]["editor_artifacts_sha256"], evidence["sha256"])
        self.assertGreaterEqual(result["resource_usage"]["job_process_count"], 1)
        directory = unreal_adapter.report_dir(descriptor, rid)
        report = result["automation"]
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
        print(f"PIE: adapter {rid}, {copied:,} bytes preparados, Job {result['resource_usage']}", flush=True)
        print(f"PIE: {PIE_TEST} passou com a DLL SHA-256 {sha256}; relatório SHA-256 {report['sha256']}", flush=True)

    def _prepare_editor_target_info(self, engine, descriptor):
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
            prepare_workspace(profile, root, work, home, engine)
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

    def _stage_editor(self, source, engine, previous_bytes=0):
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
        return _copy_build_inputs(
            [(source / path, engine / path) for path in (*_EDITOR_INPUTS, *additional)],
            engine.parent, previous_bytes, report_groups=False, reuse=previous_bytes > 0,
        )

    def _editor_run(self, source, engine, command, logfile):
        from ctypes import WinDLL

        self.job_memory(3 * 1024**3, 2 * 1024**3)
        root, work = engine.parent, engine.parent / "work"
        copied = self._stage_editor(source, engine)
        command = [*command, "-NoCrashDialog", "-nop4", "-culture=en", "-DDC=(Memory=(Type=Memory))",
                   "-DDC-NoDefaultGraph", f"-UserDir={work}", f"-ABSLOG={logfile}"]
        env = env_for(EnvProfile.OS_MIN, os.environ, {
            **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(work)),
            "UE_SKIP_UBT_SDK_SETUP": "1",
        })
        with Profile(least_privileged=False) as profile:
            prepare_workspace(profile, root, work, work, engine)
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
        create_work_directory(work)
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
