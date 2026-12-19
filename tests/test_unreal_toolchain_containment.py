"""Opt-in smoke tests against a private, bounded copy of the installed UBT."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import engine_process, godot, resource_admission, unreal_adapter
from test_unreal_pie import PROJECT, create_fixture


_SOURCE = "LIA_TEST_UNREAL_CONTAINMENT_ROOT"
_TEMP = "LIA_TEST_UNREAL_TEMP"
_LPAC = "LIA_TEST_UNREAL_TOOLCHAIN_LPAC"
_UBT = Path("Engine/Binaries/DotNET/UnrealBuildTool")
_DOTNET = Path("Engine/Binaries/ThirdParty/DotNet/10.0/win-x64")
_MAX_COPY_BYTES = 256 * 1024**2
_JOB_MEMORY_BYTES = 1536 * 1024**2


def _copy_inputs(source, destination):
    planned = (
        _UBT, _DOTNET / "host", _DOTNET / "shared/Microsoft.NETCore.App",
        _DOTNET / "dotnet.exe", _DOTNET / "LICENSE.txt", _DOTNET / "ThirdPartyNotices.txt",
        Path("Engine/Build/Build.version"), Path("Engine/Build/InstalledBuild.txt"),
        Path("Engine/Config"), Path("Engine/Intermediate/Build/BuildRules"),
    )
    files, total = [], 0
    for relative in planned:
        original = godot._local_path(source / relative)
        if not original.exists():
            raise FileNotFoundError(f"insumo da instalação Unreal ausente: {relative}")
        entries = [original]
        while entries:
            entry = entries.pop()
            info = entry.lstat()
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise OSError("a fixture não copia links ou junctions")
            if stat.S_ISDIR(info.st_mode):
                entries.extend(entry.iterdir())
                continue
            if not stat.S_ISREG(info.st_mode):
                raise OSError("a fixture só aceita arquivos regulares")
            total += info.st_size
            if total > _MAX_COPY_BYTES:
                raise OSError("os insumos excedem o tamanho da fixture de diagnóstico")
            files.append(entry)
    if shutil.disk_usage(destination).free < 2 * max(total, _MAX_COPY_BYTES):
        raise OSError("espaço livre insuficiente para a fixture de diagnóstico")
    for entry in files:
        clone = destination / entry.relative_to(source)
        clone.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(entry, clone)
    (destination / "Engine/Source").mkdir()
    return total


def _command_output(argv, cwd, environment, *, appcontainer=None):
    options = {"appcontainer": appcontainer} if appcontainer is not None else {}
    process = engine_process.start([str(value) for value in argv], cwd, environment,
                                   memory_limit_bytes=_JOB_MEMORY_BYTES, **options)
    try:
        return process.wait(45)
    finally:
        process.close()


def _permissions(path, *arguments):
    icacls = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    completed = engine_process.run_command([str(icacls), str(path), *arguments], env=engine_process.build_env(), timeout=30)
    if completed.returncode != 0:
        raise OSError(f"não foi possível preparar a ACL da fixture (icacls {completed.returncode})")


def _prepare_private_package_temp(home, profile):
    """Prepare the redirected TEMP below this fixture's private LOCALAPPDATA."""
    directory = godot._local_path(home)
    for name in ("Packages", profile.name.casefold(), "AC", "Temp"):
        directory /= name
        directory.mkdir(exist_ok=True)
        godot._local_path(directory)
    return directory


@unittest.skipUnless(os.name == "nt" and os.environ.get(_SOURCE) and os.environ.get(_TEMP),
                     f"UBT instalado, opt-in via {_SOURCE} e {_TEMP}")
class UnrealToolchainContainmentTest(unittest.TestCase):
    def setUp(self):
        source = godot._local_path(Path(os.environ[_SOURCE]))
        fixtures = godot._local_path(Path(os.environ[_TEMP]))
        if source == fixtures or source in fixtures.parents or fixtures in source.parents:
            self.fail("instalação e raiz de fixtures precisam ser distintas")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-ubt-appcontainer-", dir=fixtures)))
        self.engine = self.root / "ue"
        self.work = self.root / "work"
        self.engine.mkdir()
        self.work.mkdir()
        _copy_inputs(source, self.engine)
        self.dotnet = self.engine / _DOTNET / "dotnet.exe"
        self.ubt = self.engine / _UBT / "UnrealBuildTool.dll"
        self.home = self.work / "home"
        self.home.mkdir()
        self.overrides = dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(self.home))
        self.overrides.update({
            "HOMEDRIVE": self.home.drive, "HOMEPATH": str(self.home)[len(self.home.drive):],
            "PATH": str(self.dotnet.parent) + os.pathsep + str(Path(os.environ["SystemRoot"]) / "System32"),
            "DOTNET_ROOT": str(self.dotnet.parent), "DOTNET_CLI_HOME": str(self.home),
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        })

    def _run(self, arguments, profile=None):
        env = env_for(EnvProfile.BUILD, os.environ, self.overrides)
        output = _command_output([self.dotnet, *arguments], self.work, env, appcontainer=profile)
        # Report only the bounded console of the disposable copy on an operational failure.
        self.assertEqual(output["exit_code"], 0, output["stdout"][-4000:] + output["stderr"][-4000:])
        return output["stdout"] + output["stderr"]

    def _targets(self, descriptor, profile=None):
        runtimes = self._run(["--list-runtimes"], profile)
        self.assertIn("Microsoft.NETCore.App 10.0.", runtimes)
        self.assertIn(str(self.dotnet.parent), runtimes)
        report = self.work / "targets.json"
        # UE 5.9 XmlConfigData v2: no input paths or setting overrides. Its explicit
        # cache mode skips discovering and writing the host's global configuration.
        config_cache = self.work / "XmlConfigCache.bin"
        config_cache.write_bytes(struct.pack("<iii", 2, 0, 0))
        self._run([self.ubt, "-Mode=QueryTargets", f"-Project={descriptor}", f"-Output={report}",
                   "-DontIncludeParentAssembly", "-DontIncludeProgramTargets", "-UsePrecompiled",
                   f"-XmlConfigCache={config_cache}", f"-Log={self.work / 'QueryTargets.log'}",
                   "-Quiet", "-Session=LiaPrivateFixture"], profile)
        evidence = json.loads(report.read_bytes())
        records = {entry["Name"]: entry for entry in evidence["Targets"]}
        record = records[PROJECT + "Editor"]
        self.assertEqual(record["Type"], "Editor")
        self.assertEqual((report.parent / record["Path"]).resolve(),
                         descriptor.parent / "Source" / f"{PROJECT}Editor.Target.cs")

    def test_private_ubt_project_targets_baseline(self):
        self._targets(create_fixture(self.work / "game", "5.9"))

    def _profile(self, *, least_privileged):
        from app.lia.windows_appcontainer import Profile

        profile = self.enterContext(Profile(least_privileged=least_privileged))
        sid = "*" + profile.sid
        _permissions(self.root, "/grant:r", f"{sid}:(RX)")
        _permissions(self.engine, "/grant:r", f"{sid}:(OI)(CI)(RX)")
        _permissions(self.work, "/grant:r", f"{sid}:(OI)(CI)(M)")
        _permissions(self.work, "/setintegritylevel", "(OI)(CI)L")
        _prepare_private_package_temp(self.home, profile)
        return profile

    def _contained_targets(self, *, least_privileged):
        descriptor = create_fixture(self.work / "game", "5.9")
        self._targets(descriptor, self._profile(least_privileged=least_privileged))

    def test_private_ubt_writes_module_metadata_in_appcontainer(self):
        self._write_metadata()

    def test_compact_home_allows_native_ubt_to_write_trace_and_metadata(self):
        self._write_metadata(compact_home=True)

    def _write_metadata(self, *, compact_home=False):
        binaries = Path("Engine/Binaries/Win64")
        installed = godot._local_path(Path(os.environ[_SOURCE]) / binaries)
        version_data = godot._local_path(installed / "UnrealEditor.version").read_bytes()
        build_id = json.loads(version_data)["BuildId"]
        self.assertTrue(build_id)
        modules = json.loads(godot._local_path(installed / "UnrealEditor.modules").read_bytes())
        self.assertEqual(modules["BuildId"], build_id)
        dll = modules["Modules"]["NullDrv"]
        self.assertEqual(Path(dll).name, dll)

        version = self.engine / binaries / "UnrealEditor.version"
        version.parent.mkdir(parents=True)
        version.write_bytes(version_data)
        manifest = self.work / "FixtureMetadata.modules"
        target_info = self.work / "TargetMetadata.json"
        target_info.write_text(json.dumps({
            "VersionFile": str(version),
            "MergeModules": False,
            "FileToManifest": {str(manifest): {"BuildId": "", "ModuleNameToFileName": {"NullDrv": dll}}},
            "FileToLoadOrderManifest": {},
            "FileToClassManifestInputs": {},
            "FileToExecutableClassManifestInputs": {},
        }), encoding="utf-8")
        profile = self._profile(least_privileged=False)
        if compact_home:
            rid = "b" * 12
            trace = Path("Packages") / profile.name.casefold() / "AC/UnrealBuildTool/Trace.uba"
            normal = self.work / "x" / (".build-home-" + rid) / trace
            padding = 1 + 265 - len(str(normal).encode("utf-16-le")) // 2
            self.assertGreater(padding, 0, "escolha uma raiz curta para reproduzir o caso limítrofe")
            work = self.work / ("w" * padding)
            home = unreal_adapter._prepared_home(work, "build", rid, profile.name)
            self.assertEqual(home, work / rid)
            home.mkdir(parents=True)
            _prepare_private_package_temp(home, profile)
            self.overrides.update(dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "DOTNET_CLI_HOME"),
                                          str(home)))
            self.overrides.update(HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):])
        pressure = resource_admission.status()
        free, reserve = pressure["memory_available_bytes"], pressure["memory_headroom_bytes"]
        if free is None or reserve is None or free - reserve < 128 * 1024**2:
            self.skipTest("memória disponível insuficiente para a ação WriteMetadata")
        budget = min(192 * 1024**2, free - reserve)
        command = [self.dotnet, self.ubt, "-Quiet", "-Mode=WriteMetadata",
                   f"-Input={target_info}", "-Version=4", f"-Log={self.work / 'WriteMetadata.log'}"]
        self.assertFalse(manifest.exists())
        env = env_for(EnvProfile.BUILD, os.environ, self.overrides)
        process = engine_process.start([str(part) for part in command], self.work, env,
                                       memory_limit_bytes=budget, appcontainer=profile)
        try:
            result = process.wait(25)
        finally:
            process.close()
        self.assertEqual(result["exit_code"], 0, result)
        output = manifest.read_bytes()
        evidence = json.loads(output)
        self.assertEqual(evidence["BuildId"], build_id)
        self.assertEqual(evidence["Modules"], {"NullDrv": dll})
        if compact_home:
            self.assertGreater((home / trace).stat().st_size, 0)
        self.assertEqual(version.read_bytes(), version_data)
        print(f"UBT WriteMetadata: BuildId {build_id}, SHA-256 {hashlib.sha256(output).hexdigest()}, "
              f"limite {budget} bytes; {process.resource_usage()}", flush=True)

    def test_private_ubt_project_targets_under_appcontainer(self):
        self._contained_targets(least_privileged=False)

    @unittest.skipUnless(os.environ.get(_LPAC) == "1", f"sondagem LPAC opt-in via {_LPAC}=1")
    def test_private_ubt_project_targets_under_lpac(self):
        self._contained_targets(least_privileged=True)


if __name__ == "__main__":
    unittest.main()
