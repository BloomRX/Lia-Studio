"""A divisão curta deve preservar todos os testes da suíte anterior."""
import ast
import hashlib
import io
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import verify_alpha  # noqa: E402
from app.lia import engine_process  # noqa: E402


class TestPublicPaths(unittest.TestCase):
    # Inclui caminhos em JSON, logs com barras duplicadas e texto UTF-16.
    personal = re.compile(
        rb"(?i)(?:[/\\]+users[/\\]+|[/\\]+appdata[/\\]+|"
        rb"/home" rb"/(?!(?:user|fixture-owner)/))[^\s/\\]+"
    )

    def test_profile_formats(self):
        for sample in (b"D:" + rb"\Users" + rb"\example", b"/Users" + b"/example",
                       b"C:" + rb"\\Users" + rb"\\example", b"/home" + b"/example/project",
                       rb"folder\AppData" + rb"\Local"):
            self.assertRegex(sample, self.personal)
        self.assertNotRegex(rb"%LOCALAPPDATA%\Lia", self.personal)

    # Desde 0e83874, a linha 6 das duas cópias de capture-character.mjs
    # contém um caminho do autor terceiro, sem relação com o proprietário.
    # A exceção vale somente para os bytes originais desse ZIP público.
    third_party_zip = "docs/Mr-Mak-Skills-Free.zip"
    third_party_sha256 = "9e4ad7fea76ffd982190a7a4eb7d4875e54138c4b7fc326d2259deab8bf08ee2"
    third_party_members = {
        f"{host}/skills/img2threejs/integrations/glb_character_pipeline/node/capture-character.mjs"
        for host in (".agents", ".claude")
    }

    def _zip_violations(self, name, data):
        known = name == self.third_party_zip and hashlib.sha256(data).hexdigest() == self.third_party_sha256
        with ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                content = archive.read(member).replace(b"\0", b"")
                if known and member.filename in self.third_party_members:
                    lines = content.split(b"\n")
                    self.assertRegex(lines[5], self.personal)
                    del lines[5]
                    content = b"\n".join(lines)
                if self.personal.search(content):
                    yield f"{name}!{member.filename}"

    def test_third_party_exception_requires_exact_zip_and_path(self):
        data = (ROOT / self.third_party_zip).read_bytes()
        self.assertEqual(list(self._zip_violations(self.third_party_zip, data)), [])
        for name, copy in (("outro.zip", data), (self.third_party_zip, data + b"changed")):
            with self.subTest(name=name):
                self.assertCountEqual(self._zip_violations(name, copy),
                                      [f"{name}!{member}" for member in self.third_party_members])

    def test_tracked_files_have_no_personal_paths(self):
        files = engine_process.run_command(
            ["git", "ls-files", "-z"], env=engine_process.build_env(), cwd=ROOT, timeout=30
        )
        files.check_returncode()
        self.assertTrue(files.stdout)
        violations = []
        for name in files.stdout.rstrip(b"\0").split(b"\0"):
            path = ROOT / os.fsdecode(name)
            self.assertFalse(path.is_symlink())
            relative = path.relative_to(ROOT).as_posix()
            data = path.read_bytes()
            if self.personal.search(data.replace(b"\0", b"")):
                violations.append(relative)
            if path.suffix.casefold() == ".zip":
                violations.extend(self._zip_violations(relative, data))
        self.assertEqual(violations, [], "substitua caminhos pessoais por marcadores neutros")


class TestParts(unittest.TestCase):
    def test_imported_check_writes_unicode_on_legacy_pipes(self):
        out, err = io.BytesIO(), io.BytesIO()
        with (io.TextIOWrapper(out, encoding="cp1252") as output, io.TextIOWrapper(err, encoding="cp1252") as errors,
              redirect_stdout(output), redirect_stderr(errors),
              patch.object(verify_alpha.bench, "fresh", side_effect=verify_alpha.bench.Violation("✓"))):
            self.assertFalse(verify_alpha.check("v2_ui → ✓", ["node", "tests/test_v2_ui.cjs"]))
            print("Erro da fixture → ✓", file=sys.stderr)
            output.flush()
            errors.flush()
            self.assertIn("v2_ui → ✓", out.getvalue().decode("utf-8"))
            self.assertIn("Falha de isolamento", err.getvalue().decode("utf-8"))
            self.assertIn("Erro da fixture → ✓", err.getvalue().decode("utf-8"))

    def test_core_selectors_cover_every_test_once(self):
        tree = ast.parse((ROOT / "tests" / "test_core.py").read_text(encoding="utf-8"))
        by_class = {
            cls.name: {f"{cls.name}.{method.name}" for method in cls.body
                       if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")}
            for cls in tree.body if isinstance(cls, ast.ClassDef) and cls.name.startswith("Test")
        }
        selected = []
        for selectors in verify_alpha.CORE_PARTS:
            for name in selectors:
                if "." in name:
                    selected.append(name)
                else:
                    self.assertIn(name, by_class)
                    selected.extend(sorted(by_class[name]))
        all_tests = set().union(*by_class.values())
        self.assertEqual(len(selected), len(set(selected)), "teste duplicado em mais de uma parte")
        self.assertEqual(set(selected), all_tests, "classe ou método do core não incluído")

    def test_remaining_suites_appear_once_and_core_has_six_parts(self):
        self.assertEqual(len(verify_alpha.CORE_PARTS), 6)
        self.assertEqual(tuple(key for _, keys in verify_alpha.PARTS for key in keys
                               if key.startswith("core-")),
                         tuple(f"core-{n}" for n in range(1, 7)))
        keys = [key for _, group in verify_alpha.PARTS for key in group if not key.startswith("core-")]
        self.assertEqual(len(keys), len(set(keys)), "suíte repetida em várias partes")
        self.assertEqual(set(keys), set(verify_alpha.CHECKS), "suíte omitida das partes")
        files = {f"tests/{path.name}" for path in (ROOT / "tests").glob("test_*.py")}
        files.update(path.relative_to(ROOT).as_posix() for path in (ROOT / "tests/p05").rglob("test_*.py"))
        files.add("tests/p05/c3a/mutants.py")
        covered = {"tests/test_core.py"} | {command[1] for _, command in verify_alpha.CHECKS.values()
                                            if len(command) > 1 and command[1].startswith("tests/")
                                            and command[1].endswith(".py")}
        self.assertEqual(files, covered, "arquivo de teste omitido do verificador")

    def test_part_runs_only_its_group_and_invalid_part_is_rejected(self):
        with patch.object(verify_alpha, "run_check", return_value=True) as run, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(verify_alpha.main(["--part", "7"]), 0)
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             list(verify_alpha.PARTS[6][1]))
            run.reset_mock()
            self.assertEqual(verify_alpha.main(["--part", "11"]), 2)
            run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "supervisão do verificador no Windows")
    def test_supervisor_start_failure_is_a_failed_check_without_fallback(self):
        with (patch("app.lia.engine_process.start", side_effect=OSError("fixture")) as start,
              patch.object(verify_alpha.subprocess, "run") as fallback,
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr):
            self.assertFalse(verify_alpha.check("Fixture", [sys.executable, "-c", "pass"]))
        start.assert_called_once()
        fallback.assert_not_called()
        self.assertIn("Falha na supervisão", stderr.getvalue())

    @unittest.skipUnless(os.name == "nt" and shutil.which("node"), "regressão de Node no Windows")
    def test_node_gate_reaps_descendant_after_nonzero_exit(self):
        import _winapi

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pid_file = root / "child.txt"
        stop_file = root / "exit.txt"
        with (ThreadPoolExecutor(max_workers=1) as executor, redirect_stdout(io.StringIO()),
              redirect_stderr(io.StringIO()) as errors):
            result = executor.submit(verify_alpha.check, "Node controlado",
                                     [shutil.which("node"), "tests/p05/node_orphan.cjs", str(root)])
            deadline = time.monotonic() + 5
            pid = ""
            while time.monotonic() < deadline and not pid.isdecimal():
                if pid_file.exists():
                    pid = pid_file.read_text(encoding="ascii")
                time.sleep(.02)
            self.assertTrue(pid.isdecimal(), "o Node da fixture deve registrar o PID do descendente")
            # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
            handle = _winapi.OpenProcess(0x00101000, False, int(pid))
            try:
                self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_TIMEOUT)
                stop_file.touch()
                self.assertFalse(result.result(7))
                self.assertIn("descendente vivo", errors.getvalue())
                self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), _winapi.WAIT_OBJECT_0)
                self.assertEqual(_winapi.GetExitCodeProcess(handle), engine_process.CANCEL_EXIT_CODE)
            finally:
                _winapi.CloseHandle(handle)


if __name__ == "__main__":
    unittest.main()
