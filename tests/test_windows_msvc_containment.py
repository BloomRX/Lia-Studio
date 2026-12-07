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
from app.lia import engine_process, godot, windows_appcontainer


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
            env = engine_process.build_env()
            env.update(PATH=os.pathsep.join(map(str, (compiler, system))), VSLANG=language.parent.name)
            for key in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEPATH", "TEMP", "TMP"):
                env[key] = str(output)
            source, artifact = inputs / "Character.cpp", output / "Character.obj"
            bad = ("struct Character { int Controller; int Evaluate() const; };\n"
                   "int Character::Evaluate() const { const int Controller = 1; return Controller; }\n")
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


if __name__ == "__main__":
    unittest.main()
