"""Opt-in compilation with a private copy of the installed MSVC compiler."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import engine_process, godot, unreal_adapter, windows_appcontainer, windows_unattended
from test_unreal_toolchain_containment import _command_output, _permissions, _prepare_private_package_temp


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_MSVC_CONTAINMENT_ROOT"),
                     "MSVC real opt-in via LIA_TEST_MSVC_CONTAINMENT_ROOT")
class WindowsMsvcContainmentTest(unittest.TestCase):
    def test_c4458_is_diagnosed_and_corrected_with_the_real_contained_compiler(self):
        version_root = godot._local_path(Path(os.environ["LIA_TEST_MSVC_CONTAINMENT_ROOT"]))
        source_bin = godot._local_path(version_root / "bin" / "Hostx64" / "x64")
        entries = sorted(source_bin.iterdir())
        files = [godot._local_path(path) for path in entries if path.is_file()]
        languages = [path / "clui.dll" for path in entries if path.name.isdecimal() and (path / "clui.dll").is_file()]
        self.assertTrue(languages, "os recursos de idioma do compilador precisam estar presentes")
        language = next((path for path in languages if path.parent.name == "1033"), languages[0])
        files.append(godot._local_path(language))
        self.assertIn(source_bin / "cl.exe", files)
        self.assertLessEqual(sum(path.stat().st_size for path in files), 128 * 1024**2)
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="lia-msvc-contained-",
                                    dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))
        root = Path(folder).resolve()
        compiler = root / "msvc"
        for path in files:
            target = compiler / path.relative_to(source_bin)
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(path, target)
        inputs, output, outside = (root / name for name in ("inputs", "output", "outside"))
        inputs.mkdir()
        output.mkdir()
        outside.mkdir()
        canary = outside / "private_fixture.h"
        canary.write_bytes(b"#define FIXTURE_PRIVATE 19\n")
        system = Path(os.environ["SystemRoot"]) / "System32"

        def acl(path, *args):
            self.assertTrue(path.is_relative_to(root))
            subprocess.run([str(system / "icacls.exe"), str(path), *args], check=True, capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)

        mode = os.environ.get("LIA_TEST_MSVC_CONTAINMENT_MODE", "appcontainer")
        self.assertIn(mode, ("appcontainer", "lpac"))
        with windows_appcontainer.Profile(least_privileged=mode == "lpac") as profile:
            acl(root, "/grant", f"*{profile.sid}:(RX)")
            for directory in (compiler, inputs):
                acl(directory, "/grant", f"*{profile.sid}:(OI)(CI)RX")
            acl(output, "/grant", f"*{profile.sid}:(OI)(CI)M")
            acl(output, "/setintegritylevel", "(OI)(CI)L")
            acl(outside, "/deny", f"*{profile.sid}:(OI)(CI)F")
            keys = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEPATH", "TEMP", "TMP")
            overrides = dict.fromkeys(keys, str(output))
            overrides["PATH"] = os.pathsep.join(map(str, (compiler, system)))
            env = env_for(EnvProfile.BUILD, os.environ, overrides)
            check_missing_temp = mode == "appcontainer" and version_root.name == "14.44.35207"
            if not check_missing_temp:
                _prepare_private_package_temp(output, profile)
            source, artifact = inputs / "Character.cpp", output / "Character.obj"
            bad = ("struct Character { int Controller; int Evaluate() const; };\n"
                   "int Character::Evaluate() const { const int Controller = 1; return Controller; }\n"
                   'extern "C" __declspec(dllexport) int EvaluateFixture() { return Character{}.Evaluate(); }\n')
            source.write_text(bad, encoding="ascii")
            argv = [str(compiler / "cl.exe"), "/nologo", "/c", "/W4", "/WX", str(source), f"/Fo{artifact}"]

            def compile_source(destination=artifact):
                process = engine_process.start([*argv[:-1], f"/Fo{destination}"], output, env, appcontainer=profile)
                try:
                    return process.wait(15)
                finally:
                    process.close()

            first = compile_source()
            self.assertNotEqual(first["exit_code"], 0)
            self.assertIn("C4458", first["stdout"] + first["stderr"], first)
            self.assertFalse(artifact.exists())
            source.write_text(bad.replace("const int Controller = 1; return Controller", "const int LocalController = 1; return LocalController"),
                              encoding="ascii")
            second = compile_source()
            self.assertEqual(second["exit_code"], 0, second)
            self.assertNotIn("C4458", second["stdout"] + second["stderr"])
            binary = artifact.read_bytes()
            self.assertGreater(len(binary), 20)
            self.assertEqual(binary[:2], b"\x64\x86")  # COFF, machine AMD64
            if check_missing_temp:
                debug_artifact = output / "debug-missing-temp.obj"
                debug = _command_output([*argv[:-1], f"/Fo{debug_artifact}", "/Z7"], output, env,
                                        appcontainer=profile)
                self.assertNotEqual(debug["exit_code"], 0, debug)
                self.assertIn("D8050", debug["stdout"] + debug["stderr"], debug)
                self.assertFalse(debug_artifact.exists())
                package_temp = _prepare_private_package_temp(output, profile)
                shell = [system / "cmd.exe", "/d", "/c", "set", "TEMP"]
                observed = _command_output(shell, output, env, appcontainer=profile)
                self.assertEqual(observed["exit_code"], 0, observed)
                self.assertIn(f"TEMP={package_temp}".casefold(), observed["stdout"].casefold().splitlines())
                for option in ("/Z7", "/Zi"):
                    with self.subTest(debug=option):
                        debug_artifact = output / f"debug-{option[1:]}.obj"
                        debug_argv = [*argv[:-1], f"/Fo{debug_artifact}", option, f"/Fd{output / 'debug.pdb'}"]
                        debug = _command_output(debug_argv, output, env, appcontainer=profile)
                        self.assertEqual(debug["exit_code"], 0, debug)
                        self.assertEqual(debug_artifact.read_bytes()[:2], b"\x64\x86")
                self.assertTrue((output / "debug.pdb").is_file())
            library = output / "Character.dll"
            symbols = output / "Character.pdb"
            link = [compiler / "link.exe", "/NOLOGO", "/DLL", "/NOENTRY", "/NODEFAULTLIB",
                    "/MACHINE:X64", "/BREPRO", "/DEBUG:FULL", f"/PDB:{symbols}", f"/OUT:{library}", artifact]
            linked = _command_output(link, output, env, appcontainer=profile)
            self.assertEqual(linked["exit_code"], 0, linked)
            digest, size = unreal_adapter._binary_digest(library, limit=64 * 1024, editor_dll=True)
            with symbols.open("rb") as stream:
                self.assertEqual(stream.read(19), b"Microsoft C/C++ MSF")
            print(f"LINK {mode}: DLL PE32+ AMD64 de {size:,} bytes, SHA-256 {digest}", flush=True)
            denied_artifact = outside / "outside.obj"
            self.assertNotEqual(compile_source(denied_artifact)["exit_code"], 0)
            self.assertFalse(denied_artifact.exists())
            source.write_text(f'#include "{canary.as_posix()}"\nint GetValue() {{ return FIXTURE_PRIVATE; }}\n', encoding="utf-8")
            read_denied = compile_source(output / "with-private-header.obj")
            self.assertNotEqual(read_denied["exit_code"], 0)
            self.assertIn("C1083", read_denied["stdout"] + read_denied["stderr"])
            self.assertFalse((output / "with-private-header.obj").exists())
            self.assertEqual(canary.read_bytes(), b"#define FIXTURE_PRIVATE 19\n")
            print(f"MSVC {version_root.name} {mode} C4458 -> COFF AMD64 SHA-256 {hashlib.sha256(binary).hexdigest()}")


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_WINDOWS_KITS"),
                     "rc.exe real opt-in via LIA_TEST_UNREAL_WINDOWS_KITS")
class WindowsResourceCompilerContainmentTest(unittest.TestCase):
    def setUp(self):
        kits = godot._local_path(Path(os.environ["LIA_TEST_UNREAL_WINDOWS_KITS"]))
        sdk = godot._local_path(kits / "bin/10.0.22621.0/x64")
        self.sdk_headers = kits / "Include/10.0.22621.0"
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lia-rc-", dir=os.environ.get(
            "LIA_TEST_UNREAL_TEMP")))).resolve()
        self.tools, self.inputs, self.output = (self.root / name for name in ("tools", "Source", "work"))
        for path in (self.tools, self.inputs, self.output):
            path.mkdir()
        for filename in ("rc.exe", "rcdll.dll"):
            shutil.copyfile(godot._local_path(sdk / filename), self.tools / filename)
        self.source = self.inputs / "fixture.rc"
        self.source.write_text('1 RCDATA\nBEGIN\n    "LIA_FIXTURE_RCDATA"\nEND\n', encoding="ascii")
        overrides = dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(self.output))
        overrides["PATH"] = os.pathsep.join((str(self.tools), str(Path(os.environ["SystemRoot"]) / "System32")))
        self.env = env_for(EnvProfile.BUILD, os.environ, overrides)

    def _appcontainer(self):
        profile = self.enterContext(windows_appcontainer.Profile(least_privileged=False))
        sid = "*" + profile.sid
        _permissions(self.root, "/grant:r", f"{sid}:(RX)")
        for folder in (self.tools, self.inputs):
            _permissions(folder, "/grant:r", f"{sid}:(OI)(CI)(RX)")
        _permissions(self.output, "/grant:r", f"{sid}:(OI)(CI)(M)")
        _permissions(self.output, "/setintegritylevel", "(OI)(CI)L")
        return profile

    def _assert_resource(self, result, artifact, mode):
        self.assertEqual(result["exit_code"], 0, result)
        binary = artifact.read_bytes()
        self.assertIn(b"LIA_FIXTURE_RCDATA", binary)
        print(f"RC {mode}: {len(binary):,} bytes, SHA-256 {hashlib.sha256(binary).hexdigest()}", flush=True)

    def test_private_sdk_rc_writes_resource_with_and_without_appcontainer(self):
        profile = self._appcontainer()
        for mode, container in (("control", None), ("appcontainer", profile)):
            with self.subTest(mode=mode):
                artifact = self.output / f"{mode}.res"
                command = [self.tools / "rc.exe", "/nologo", "/fo", artifact, self.source]
                result = _command_output(command, self.inputs, self.env, appcontainer=container)
                self._assert_resource(result, artifact, mode)

    @unittest.skipUnless(os.environ.get("LIA_TEST_UNREAL_CONTAINMENT_ROOT"), "Default.rc2 requer a Unreal instalada")
    def test_private_sdk_compiles_real_unreal_default_resource_directly(self):
        from test_unreal_build_containment import _copy_build_inputs

        engine = godot._local_path(Path(os.environ["LIA_TEST_UNREAL_CONTAINMENT_ROOT"]))
        resource = "Engine/Build/Windows/Resources/Default.rc2"
        headers = (
            "Engine/Source/Runtime/Launch/Resources/Windows/resource.h",
            "Engine/Source/Runtime/Launch/Resources/Version.h",
            "Engine/Source/Runtime/Core/Public/HAL/PreprocessorHelpers.h",
        )
        sdk_includes = ("ucrt", "shared", "um", "winrt")
        _copy_build_inputs(
            [(engine / relative, self.inputs / relative) for relative in (resource, *headers)]
            + [(self.sdk_headers / name, self.inputs / "SDK Headers" / name) for name in sdk_includes],
            self.root, 0, report_groups=False,
        )
        profile = self._appcontainer()
        artifact = self.output / "Default.rc2.res"
        command = [self.tools / "rc.exe", "/nologo", "/D_WIN64", "/DUE_APP_NAME=LiaFixtureApp",
                   "/DPROJECT_PRODUCT_IDENTIFIER=LiaFixtureResource", "/l", "0x409", "/I", "."]
        for name in sdk_includes:
            command.extend(("/I", self.inputs / "SDK Headers" / name))
        command.extend(("/fo", artifact, "../Build/Windows/Resources/Default.rc2"))
        result = _command_output(command, self.inputs / "Engine/Source", self.env, appcontainer=profile)
        self.assertEqual(result["exit_code"], 0, result)
        output = artifact.read_bytes()
        self.assertIn("LiaFixtureResource".encode("utf-16le"), output)
        self.assertIn("LiaFixtureApp".encode("utf-16le"), output)
        print(f"Default.rc2 appcontainer: {len(output):,} bytes, SHA-256 {hashlib.sha256(output).hexdigest()}",
              flush=True)

    @unittest.skipUnless(os.environ.get("LIA_TEST_UNREAL_CONTAINMENT_ROOT"), "replay UBA requer a instalação Unreal local")
    def test_uba_local_scheduler_reports_missing_standard_pipes_in_appcontainer(self):
        engine = godot._local_path(Path(os.environ["LIA_TEST_UNREAL_CONTAINMENT_ROOT"]))
        uba = engine / "Engine/Binaries/Win64/UnrealBuildAccelerator/x64"
        for filename in windows_unattended.UBA_FILES:
            shutil.copyfile(godot._local_path(uba / filename), self.tools / filename)
        profile = self._appcontainer()
        for mode, container in (("uba-control", None), ("uba-appcontainer", profile)):
            with self.subTest(mode=mode):
                artifact = self.output / f"{mode}.res"
                actions = self.output / f"{mode}.yaml"
                arguments = subprocess.list2cmdline(["/nologo", "/fo", str(artifact), str(self.source)])
                actions.write_text(f"environment: {self.env['PATH']}\nprocesses:\n  - id: 0\n"
                                   f"    app: {self.tools / 'rc.exe'}\n    arg: {arguments}\n"
                                   f"    dir: {self.inputs}\n    desc: Compile resource fixture\n"
                                   "    detour: false\n    remote: false\n", encoding="utf-8")
                program = self.tools / "UbaCli.exe"
                if container is None:
                    program = windows_unattended.diagnostic_uba(engine, prepare=True)
                    if windows_unattended.firewall_state(program) != "prepared":
                        self.skipTest(f"controle UBA aguarda bloqueio de entrada para a cópia privada {program}")
                command = [program, f"-dir={self.output / mode}", "-maxcpu=1", "-capacity=1",
                           "-port=127.0.0.1:0",
                           f"-config={self.tools / 'UbaHost.toml'}", "-summary", "local", actions]
                result = _command_output(command, self.inputs, self.env, appcontainer=container)
                for line in result["stdout"].splitlines():
                    if "Listening on " in line:
                        self.assertIn("Listening on 127.0.0.1:", line)
                if container is None:
                    self._assert_resource(result, artifact, mode)
                else:
                    diagnostic = result["stdout"] + result["stderr"]
                    self.assertNotEqual(result["exit_code"], 0, result)
                    self.assertIn("Failed to create standard pipes", diagnostic)
                    self.assertIn("Error exit code: 9018", diagnostic)
                    self.assertFalse(artifact.exists())
                    print("UBA appcontainer: standard pipes refused (9018); no resource produced", flush=True)


if __name__ == "__main__":
    unittest.main()
