"""Controles de isolamento e instrumentação, diretos ou pela parte 1."""
import sys
from pathlib import Path

if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    # A entrada direta usa a mesma raiz, bootstrap e supervisão do verificador.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha

    label, command = verify_alpha.CHECKS["sandbox"]
    raise SystemExit(0 if verify_alpha.check(label, [*command, *sys.argv[1:]]) else 1)

from p05 import sandbox

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection, RemoteDisconnected
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.lia import engine_process, hygiene_report, local_model_chat, storage
from p05 import bench, fakes, launch, lockdep


class Isolation(unittest.TestCase):
    def probe(self, case):
        with bench.fresh() as (root, env):
            argv = [*bench.BOOT, "--negative", case]
            if case == "N-1":
                argv.append(str(sandbox.ROOT / ".p05"))
            if case == "N-1-listdir":
                argv.append(str(sandbox.ROOT))
            if case.startswith("N-1-meta-"):
                argv.append(str(root.parent if case == "N-1-meta-parent_lstat" else sandbox.ROOT / "projects"))
            if case == "N-5":
                del env["LIA_TEST_SANDBOX"]
            if case in ("N-6", "N-6-cli"):
                installed = sandbox.ROOT / case
                installed.mkdir()
                if case == "N-6":
                    (installed / "lia_agenthub.py").write_text("raise AssertionError('não importar')")
                else:
                    cli = installed / ("lia-agenthub" + bench.SUFFIX)
                    cli.touch()
                    cli.chmod(0o700)
                argv.append(str(installed))
            if os.name == "nt":
                process = engine_process.start(argv, root, env)
                if case == "N-4":
                    process._expect_descendant = True
                try:
                    outcome = process.wait(15)
                finally:
                    process.close()
                if case == "N-4":
                    self.assertEqual(outcome["exit_code"], 0, outcome["stderr"])
                    self.assertTrue(outcome["stdout"].strip().isdigit())
                    accounting = process.resource_usage()
                    self.assertGreater(accounting["active_before_terminate"], 0)
                    self.assertEqual(accounting["job_active_processes"], 0)
                    with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                        bench.check_job(process)
                    return
                bench.check_job(process)
                status, errors = outcome["exit_code"], outcome["stderr"]
            else:
                process = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=15)
                status, errors = process.returncode, process.stderr
            if case == "crash":
                self.assertEqual(status, 83, errors)
                self.assertTrue((root / "checkpoint").is_file())
                return
            self.assertNotEqual(status, 0, case)
            if case in ("N-5", "N-6", "N-6-cli"):
                self.assertEqual(status, 78, errors)
                self.assertNotIn("P05_EARLY_APP", errors)
                self.assertTrue(errors.startswith("P05_REFUSED:"), errors)
                self.assertIn("LIA_TEST_SANDBOX" if case == "N-5" else "Hub instalado", errors)
            else:
                self.assertIn("Isolamento violado", errors)
                self.assertTrue((root / ".violation").is_file())

    def test_N1_external_file(self):
        self.probe("N-1")
        self.probe("N-1-listdir")

    def test_N1_metadata(self):
        for op in ("stat", "lstat", "path_lstat", "parent_lstat", "exists", "is_file", "is_dir",
                   "scandir", "path_exists"):
            with self.subTest(op=op):
                self.probe("N-1-meta-" + op)

    def test_N1_external_hub_under_python(self):
        self.probe("N-1-site")

    def test_metadata_rejected_before_first_filesystem_query(self):
        from p05 import metadata

        def refuse(event):
            raise bench.Violation(event)

        paths = metadata.Paths(sandbox.ROOT, sandbox.policy, refuse)
        module = Path(sys.base_prefix) / "Lib/site-packages/lia_agenthub/__init__.py"
        paths.read = (*paths.read, module.parents[2])
        with patch.object(metadata, "_lstat", side_effect=AssertionError) as query:
            for forbidden in (sandbox.ROOT.parent, sandbox.ROOT.parent / ".p5-other" / "tmp",
                              sandbox.ROOT.parent / "owner" / "lia_index.json", module):
                for operation in ({}, {"metadata": True}, {"writing": True}):
                    with self.assertRaises(bench.Violation):
                        paths.check(forbidden, **operation)
            query.assert_not_called()

    def test_fixture_metadata_and_relative_descriptor(self):
        from app.lia import godot

        with tempfile.TemporaryDirectory(prefix="lia-cli-request-") as folder:
            store = storage.Storage(Path(folder) / "studio")
            pid = store.create_project("Jogo de fixture")["id"]
            base = store.project_path(pid)
            game = base / "nested"
            game.mkdir()
            descriptor = game / "project.godot"
            descriptor.write_bytes(b"config_version=5\n")
            visited = []
            original = Path.lstat

            def observe(path):
                visited.append(path)
                return original(path)

            with patch.object(Path, "lstat", observe):
                self.assertEqual(godot._local_path(descriptor), descriptor)
            self.assertEqual(visited, [*reversed(descriptor.parents), descriptor])
            result = godot.inspect_descriptor(store, pid, "nested/project.godot")
            self.assertEqual(result["project_dir"], str(game))
            previous = Path.cwd()
            os.chdir(base)
            try:
                for directory in (game, Path("nested")):
                    self.assertTrue(directory.exists() and directory.is_dir())
                    self.assertTrue(stat.S_ISDIR(directory.lstat().st_mode))
                    self.assertTrue(stat.S_ISREG((directory / descriptor.name).stat().st_mode))
            finally:
                os.chdir(previous)

    def test_godot_discovery_keeps_fixture_after_tool_directories(self):
        from app.lia import godot, godot_runs

        with tempfile.TemporaryDirectory() as folder:
            store = storage.Storage(Path(folder) / "studio")
            pid = store.create_project("Studio fixture")["id"]
            exe = Path(folder) / ("godot4" + bench.SUFFIX)
            exe.touch()
            exe.chmod(0o700)
            with patch.dict(os.environ, PATH=os.environ["PATH"] + os.pathsep + folder):
                inspection = godot_runs.get_config(store, pid)["inspection"]
                self.assertEqual(inspection["status"], "invalid_project")
                self.assertIn({"path": str(exe), "source": "PATH"}, inspection["candidates"])
                for candidate in inspection["candidates"]:
                    self.assertTrue(Path(candidate["path"]).is_relative_to(sandbox.ROOT))
                exe.unlink()
                self.assertNotIn(str(exe), [item["path"] for item in godot.discover()])

    def test_fixture_junction_preserves_reparse_metadata(self):
        from app.lia import godot
        from p05 import metadata

        with tempfile.TemporaryDirectory() as folder, bench.fresh() as (nested, _):
            target = Path(folder) / "real"
            target.mkdir()
            descriptor = target / "project.godot"
            descriptor.touch()
            link = nested / "linked"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
            try:
                info = link.lstat()
                self.assertTrue(stat.S_ISLNK(info.st_mode) or
                                info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                with self.assertRaisesRegex(storage.StorageError, "junctions"):
                    godot._local_path(link / descriptor.name)
                # O destino é nosso, mas está fora da raiz da checagem filha.
                child = metadata.Paths(nested, sandbox.policy, Mock(side_effect=bench.Violation))
                with self.assertRaises(bench.Violation):
                    child.check(link / descriptor.name, metadata=True)
            finally:
                if os.name == "nt":
                    link.rmdir()
                else:
                    link.unlink()
            self.assertTrue(descriptor.exists())

    def test_separate_temp_and_venv_with_relative_cwd(self):
        from p05 import metadata

        def refuse(event):
            raise bench.Violation(event)

        which = bench.shutil.which

        def legacy_which(command, *args, **kwargs):
            # O 3.11 no Windows sonda o cwd antes do primeiro item do PATH.
            if command == "lia-agenthub":
                os.path.exists(os.path.join(".", "lia-agenthub.cmd"))
            return which(command, *args, **kwargs)

        temp = sandbox.ROOT / "outro-temp"
        temp.mkdir()
        alias = bench.REPO.parent / "outra-worktree/.venv/Scripts/python.exe"
        target = bench.REPO.parent / "compartilhada/.venv/Scripts/python.exe"
        with (patch.dict(os.environ, TEMP=str(temp), TMP=str(temp)),
              patch.object(bench.shutil, "which", legacy_which),
              bench.fresh() as (root, env)):
            self.assertEqual(root.parent, temp)
            self.assertEqual(Path(".").resolve(), bench.REPO)
            self.assertFalse(any(parent.is_symlink() for parent in sandbox.ROOT.parents))
            with (patch.object(sys, "executable", str(alias)),
                  patch.object(os.path, "realpath", return_value=str(target)),
                  patch.object(metadata, "_python", metadata._python_paths())):
                paths = metadata.Paths(root, sandbox.policy, refuse)
            paths.check(".", metadata=True)
            paths.check(env["TEMP"], writing=True)
            with (patch.object(metadata, "_lstat", side_effect=AssertionError),
                  patch.object(os.path, "realpath", side_effect=AssertionError)):
                for exe in (alias, target):
                    paths.check(exe, metadata=True)
                    for operation in ({}, {"writing": True}):
                        with self.assertRaises(bench.Violation):
                            paths.check(exe, **operation)
                for other in ("..", temp, temp / "vizinho", sandbox.ROOT / "projects",
                              alias.parent, target.with_name("outro.exe"), alias.parents[1] / "Lib"):
                    with self.assertRaises(bench.Violation):
                        paths.check(other, metadata=True)

    def test_N2_unlisted_process(self):
        self.probe("N-2")
        self.probe("N-2-audit")
        if os.name == "nt":
            self.probe("N-2-native")

    def test_git_rejects_outside_destinations_and_unknown_options_before_spawn(self):
        def refuse(event):
            raise bench.Violation(event)

        policy = launch.LaunchPolicy(sandbox.ROOT, "test_sandbox", refuse, set())
        target = sandbox.ROOT / "tmp"
        outside = str(bench.REPO / "forbidden")
        tree = ["--literal-pathspecs", "ls-tree", "-z", "--full-tree"]
        valid = [*tree, "HEAD", "--", "LiaPieSmoke.uproject"]
        self.assertEqual(policy._git(valid, target, {})[0][1:], valid)
        for args in (["diff", "--output", outside], ["diff", "--output=" + outside],
                     valid[1:], [*valid, "Other.uproject"], [*tree, "HEAD", "--", "file"],
                     [*tree, "HEAD", "--", "../outside.uproject"], [*tree, "HEAD", "--", outside + ".uproject"],
                     [*tree, "HEAD~1", "--", valid[-1]], [*tree, "HEAD", valid[-1]],
                     ["config", "--file", outside, "user.name", "test"],
                     ["config", "-f", outside, "user.name"], ["init", outside],
                     ["-c", "core.hooksPath=" + outside, "status"],
                     ["-C", outside, "status"], ["-C", str(target), "-C", outside, "status"],
                     ["worktree", "add", "--detach", outside, "HEAD"],
                     ["add", "--", "../outside"], ["fetch", "origin"], ["help"]):
            with self.subTest(args=args[:1]), self.assertRaises(bench.Violation):
                policy._git(args, target, dict(os.environ))
        for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT",
                    "GIT_TRACE", "git_work_tree"):
            with self.subTest(key=key), self.assertRaises(bench.Violation):
                policy._git(["status", "--porcelain"], target, {key: outside})
        command, folder, env = policy._git(["status", "--porcelain"], target, {})
        self.assertEqual((command[1:], folder), (["status", "--porcelain"], target))
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        repo = target / "linked"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: " + outside, encoding="utf-8")
        with self.assertRaises(bench.Violation):
            policy._git(["status", "--porcelain"], repo, {})

    def test_N3_unregistered_loopback(self):
        self.probe("N-3")
        self.probe("N-3-revoke")

    def test_port_leases_are_independent(self):
        with sandbox.port(12345):
            with sandbox.port(12345):
                self.assertIn(12345, sandbox.PORTS)
            self.assertIn(12345, sandbox.PORTS)
        self.assertNotIn(12345, sandbox.PORTS)

    def test_N4_live_descendant(self):
        import verify_alpha
        if os.name == "nt":
            self.probe("N-4")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            self.assertFalse(verify_alpha.check("N-4", [sys.executable, "--negative", "N-4"]))
        self.assertIn("descendente vivo", errors.getvalue())

    def test_N5_missing_guard(self):
        self.probe("N-5")
        self.probe("N-5-child")

    def test_supervisor_refuses_without_policy(self):
        if os.name == "nt":
            import verify_alpha
            with patch.object(sandbox, "READY", False), patch.object(engine_process, "start") as start:
                with self.assertRaises(bench.Violation):
                    verify_alpha._supervise(bench.BOOT, os.environ)
                start.assert_not_called()

    def test_run_command_checks_even_a_substituted_job(self):
        if os.name != "nt":
            return
        from p05 import jobs
        child = Mock()
        child.wait.return_value = {"exit_code": 0}
        child.resource_usage.return_value = {"active_before_terminate": 1, "job_active_processes": 0}
        with patch.object(engine_process, "_start", return_value=child), \
             patch.object(jobs, "_deny", side_effect=bench.Violation):
            with self.assertRaises(bench.Violation):
                engine_process.run_command([sys.executable, "--version"], cwd=sandbox.ROOT, timeout=1)
        child.close.assert_called_once()

    def test_skip_totals_count_tests_and_reject_incomplete_logs(self):
        from p05.skips import totals
        output = "Ran 10 tests in 1s\nOK (skipped=6)\nRan 5 tests in 1s\nOK (skipped=4)\nℹ skipped 0\n"
        self.assertEqual(totals(output), (15, 10))
        with self.assertRaises(ValueError):
            totals(output + "Ran 2 tests in 1s\n")

    def test_internal_job_one_then_zero_only_waits_in_the_sandbox(self):
        if os.name != "nt":
            return
        from p05 import jobs

        for observer in (None, jobs):
            counts = iter((1, 0))

            def query(job, kind, buffer, *_):
                if kind == engine_process._JOB_BASIC_ACCOUNTING_INFORMATION:
                    buffer._obj.active_processes = next(counts)
                return True

            with (patch.object(engine_process, "_job_observer", observer),
                  patch.object(engine_process, "_kernel") as kernel,
                  patch.object(engine_process, "_winapi") as win,
                  patch.object(jobs, "_winapi", win),
                  patch.object(engine_process.time, "sleep", side_effect=AssertionError)):
                kernel.QueryInformationJobObject.side_effect = query
                win.WAIT_TIMEOUT, win.WAIT_OBJECT_0 = 258, 0
                win.WaitForSingleObject.return_value = win.GetExitCodeProcess.return_value = 0
                process = engine_process.EngineProcess(10, 11, 12, None, None)
                self.assertEqual(process.wait()["exit_code"], 0)
                if observer is None:
                    kernel.TerminateJobObject.assert_called_once_with(12, engine_process.CANCEL_EXIT_CODE)
                    self.assertEqual(set(process.resource_usage()), {
                        "elapsed_ms", "job_cpu_ms", "job_process_count", "job_active_processes"})
                else:
                    kernel.TerminateJobObject.assert_not_called()
                    bench.check_job(process)
                self.assertEqual(process.resource_usage()["job_active_processes"], 0)

    def _observe_child_after_parent_exit(self, release):
        from p05 import jobs
        measure = jobs.measure
        counts = []

        def refuse(reason):
            raise bench.Violation(reason)

        def observe(process, active):
            def sample():
                counts.append(active())
                if release and len(counts) == 1:
                    (sandbox.ROOT / "job-release").touch()
                return counts[-1]
            return measure(process, sample)

        for name in ("job-ready", "job-release", "job-done"):
            self.addCleanup((sandbox.ROOT / name).unlink, missing_ok=True)
        process = engine_process.start([*bench.BOOT, "tests/p05/test_sandbox.py", "--job-parent"],
                                       sandbox.ROOT, engine_process.minimal_env())
        self.addCleanup(process.close)
        with patch.object(jobs, "measure", observe), patch.object(jobs, "_deny", refuse):
            if release:
                self.assertEqual(process.wait(15)["exit_code"], 0)
                self.assertTrue((sandbox.ROOT / "job-done").exists())
                self.assertEqual(counts[-1], 0)
                bench.check_job(process)
            else:
                with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                    process.wait(15)
                self.assertGreater(process.resource_usage()["active_before_terminate"], 0)
                self.assertTrue((sandbox.ROOT / "job-ready").exists())
                self.assertFalse((sandbox.ROOT / "job-done").exists())
        self.assertGreater(counts[0], 0)
        self.assertGreater(len(counts), 1)
        self.assertEqual(process.resource_usage()["job_active_processes"], 0)

    def test_job_child_exits_just_after_parent(self):
        if os.name == "nt":
            self._observe_child_after_parent_exit(release=True)

    def test_job_child_still_alive_at_deadline_fails_even_after_cleanup(self):
        if os.name == "nt":
            self._observe_child_after_parent_exit(release=False)

    def test_job_deadline_does_not_restart_when_the_count_changes(self):
        if os.name != "nt":
            return
        from p05 import jobs

        with patch.object(jobs, "time") as clock:
            now = 0.

            def advance(delay):
                nonlocal now
                self.assertGreater(delay, 0)
                now += delay

            def active():
                if now >= jobs._QUIESCENCE_TIMEOUT:
                    self.fail("nova consulta após o prazo do Job")
                return 2 if now < jobs._QUIESCENCE_TIMEOUT / 2 else 1

            clock.monotonic.side_effect = lambda: now
            clock.sleep.side_effect = advance
            self.assertEqual(jobs.measure(Mock(_cancel_requested=True), active), 1)
            self.assertAlmostEqual(now, jobs._QUIESCENCE_TIMEOUT)

    def test_job_final_count_must_be_zero(self):
        for before in (0, 1):
            with self.assertRaisesRegex(bench.Violation, "encerramento do Job"):
                bench.check_usage({"active_before_terminate": before, "job_active_processes": 1})

    def test_N6_installed_hub(self):
        self.probe("N-6")
        self.probe("N-6-cli")
        with (patch.dict(os.environ, PATH=str(sandbox.ROOT / "N-6-cli") + os.pathsep + os.environ["PATH"]),
              self.assertRaisesRegex(bench.Violation, "Hub instalado")):
            bench.reject_installed_hub(sandbox.ROOT)

    def test_marker_alone_or_copied_is_not_a_live_lease(self):
        other = sandbox.ROOT / ".p5-stale"
        other.mkdir()
        for name in bench.DIRECTORIES.values():
            (other / name).mkdir(exist_ok=True)
        forged = dict(os.environ, LIA_TEST_ROOT=str(other))
        forged.update({k: str(other / v) for k, v in bench.DIRECTORIES.items()})
        (other / ".p05").touch()
        with self.assertRaises(bench.Violation):
            bench.validate(forged)
        (other / ".p05").unlink()
        with bench._lease(other) as ticket:
            forged["LIA_TEST_LEASE"] = ticket
            self.assertEqual(bench.validate(forged), other)
        with self.assertRaises(bench.Violation):
            bench.validate(forged)

    def test_named_crash_in_child(self):
        self.probe("crash")

    def test_every_directory_is_required_before_app(self):
        for key in bench.DIRECTORIES:
            with self.subTest(key=key), self.assertRaisesRegex(bench.Violation, key):
                bench.validate({**os.environ, key: str(bench.REPO.parent / "invalid")})

    def test_fresh_roots_are_outside_checkout_and_nested_probes_are_private(self):
        self.assertFalse(sandbox.ROOT.is_relative_to(bench.REPO))
        with patch.dict(os.environ, LIA_TEST_UNREAL_ROOT="removed", LIA_TEST_EXTRA="removed"), \
             bench.fresh() as (root, env):
            self.assertEqual(root.parent, Path(os.environ["TEMP"]))
            self.assertEqual(bench.validate(env), root)
            self.assertEqual(Path(env["TEMP"]), root / "tmp")
            self.assertEqual(env["TEMP"], env["TMP"])
            self.assertEqual({key for key in env if key.startswith("LIA_")},
                             {"LIA_TEST_SANDBOX", "LIA_TEST_ROOT", "LIA_TEST_LEASE",
                              "LIA_PROJECTS_DIR", "LIA_AGENTHUB_ROOT"})
        self.assertFalse(root.exists())

    def test_cli_fixture_bootstraps_resolved_python_without_inheriting_parent(self):
        explicit = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        with patch.dict(os.environ, PARENT_ONLY="removed"):
            policy = launch.LaunchPolicy(sandbox.ROOT, "test_agent_cli", sandbox.deny, set())
            command, _, child = policy.prepare(
                [str(Path(sys.executable).resolve()), "-c", "pass"], sandbox.ROOT, explicit)
        self.assertEqual(command, [*bench.BOOT, "--fixture", "pass"])
        self.assertEqual(bench.validate(child), sandbox.ROOT)
        self.assertNotIn("PARENT_ONLY", child)
        self.assertNotIn("LIA_TEST_SANDBOX", explicit)

    def test_engine_fixtures_keep_their_arguments_and_sandbox(self):
        policy = launch.LaunchPolicy(sandbox.ROOT, "test_engine_process", sandbox.deny, set())
        command, _, child = policy.prepare(
            [sys.executable, "-I", "-S", "-B", "-c", "pass"], sandbox.ROOT, engine_process.minimal_env())
        self.assertEqual(command, [*bench.BOOT, "--fixture", "pass"])
        self.assertEqual(bench.validate(child), sandbox.ROOT)
        if os.name == "nt":
            shell = policy.system / "WindowsPowerShell/v1.0/powershell.exe"
            script = bench.TESTS / "fixtures/firewall_policy.ps1"
            args = [str(shell), "-NoProfile", "-NonInteractive", "-File",
                    str(script), str(bench.REPO / "tools/Prepare-Unattended.ps1")]
            self.assertEqual(policy.prepare(args, bench.REPO, engine_process.build_env())[0], args)

            # O worker só chega a started.set() depois da preparação do ACL
            # e do lançamento de findstr com o perfil contido da fixture.
            worker = launch.LaunchPolicy(sandbox.ROOT, "test_unreal_adapter", sandbox.deny, set())
            work = Path(os.environ["TEMP"]) / "work"
            home = work / "home"
            home.mkdir(parents=True)
            acl = [str(worker.system / "icacls.exe"), str(work), "/setintegritylevel", "(OI)(CI)L", "/L"]
            self.assertEqual(worker.prepare(acl, worker.system, engine_process.build_env())[0], acl)
            env = engine_process.minimal_env()
            env.update(dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(home)))
            args = [str(worker.system / "findstr.exe"), "fixture"]
            command, _, child = worker.prepare(args, work, env, contained=True)
            self.assertEqual(command, args)
            self.assertEqual(bench.validate(child), sandbox.ROOT)
            self.assertEqual(child["TEMP"], str(home))
            self.assertFalse(worker._system_fixture(Path(args[0]), args[1:], work, env, False))

    def test_fixture_discovery_stops_at_the_boundary(self):
        from app.lia import codex_transport
        target = sandbox.ROOT / "tmp" / "without-repository"
        target.mkdir()
        self.assertEqual(codex_transport._project_config_roots(target), (target,))
        if os.name == "nt":
            self.assertEqual(sandbox.policy.system.resolve(), sandbox.policy.system)
            self.assertEqual(engine_process.path_executable("git", engine_process.build_env()),
                             Path(sandbox.policy.git))

    def test_native_launch_is_centralized(self):
        sources = [*(bench.REPO / "app").rglob("*.py"), *bench.REPO.glob("*.py")]
        for path in sources:
            if "CreateProcess" in path.read_text(encoding="utf-8"):
                self.assertIn(path.name, {"windows_process_launch.py", "windows_appcontainer.py"})
        source = (bench.REPO / "app/lia/windows_appcontainer.py").read_text(encoding="utf-8")
        self.assertIn("windows_process_launch.create_suspended(", source)

    def test_child_env_and_fakes(self):
        self.assertTrue(bench.inside(sandbox.policy.env["PATH"].split(os.pathsep)[0], sandbox.ROOT))
        for make_env in (engine_process.minimal_env, engine_process.build_env):
            with patch.dict(os.environ, {"LIA_TEST_UNREAL_ROOT": "removed", "LIA_TEST_SECRET": "removed"}):
                env = make_env()
            self.assertEqual(bench.validate(env), sandbox.ROOT)
            self.assertNotIn("LIA_TEST_UNREAL_ROOT", env)
            self.assertNotIn("LIA_TEST_SECRET", env)
            self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertTrue(bench.inside(env["GIT_CONFIG_GLOBAL"], sandbox.ROOT))
            self.assertEqual(Path(hygiene_report._hub_command(env)[0]).parent, sandbox.ROOT / "bin")
        self.assertEqual(hygiene_report.get_report()["status"], "ok")
        with patch.object(hygiene_report, "_hub_source", side_effect=AssertionError):
            self.assertEqual(hygiene_report._read(None)["host_ok"], True)
        for name in ("claude", "codex", "godot"):
            exe = sandbox.ROOT / "bin" / (name + bench.SUFFIX)
            result = engine_process.run_command([str(exe), "--version"], cwd=sandbox.ROOT, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"fixture" if name == "godot" else name.encode(), result.stdout)

    def test_injected_clock_and_lock_observation(self):
        with fakes.Clock(100).inject() as clock:
            first = storage._now()
            clock.advance(1)
            self.assertGreater(storage._now(), first)
        from app.lia import agent_accounts
        store = storage.Storage()
        lockdep.reset()
        with store.stage_lock, store.stage_lock, agent_accounts._LOCK:
            pass
        self.assertEqual(lockdep.edges(), {("storage.stage_lock", "agent_accounts._LOCK")})

    def test_real_local_http_and_barriers(self):
        with fakes.Model().serve() as model, ThreadPoolExecutor(1) as pool:
            arrived, resume = model.hooks.pause("received")
            future = pool.submit(local_model_chat.chat, "teste", "fixture", True)
            try:
                self.assertTrue(arrived.wait(5))
                self.assertFalse(future.done())
                number, data = model.received[0]
                self.assertEqual(json.loads(data)["model"], "fixture")
                self.assertLess(number, model.hooks("commit"))
            finally:
                resume.set()
            self.assertEqual(future.result(5)["answer"], model.answer)
        self.assertNotIn(model.port, sandbox.PORTS)

    def test_child_inherits_only_the_fixture_port_and_directories(self):
        with fakes.Model().serve() as model:
            command = [*bench.BOOT, "tests/p05/test_sandbox.py", "--child", str(model.port)]
            env = engine_process.minimal_env()
            if os.name == "nt":
                child = engine_process.start(command, sandbox.ROOT, env)
                try:
                    result = child.wait(10)
                finally:
                    child.close()
                bench.check_job(child)
                self.assertEqual(result["exit_code"], 0, result["stderr"])
            else:
                subprocess.run(command, cwd=sandbox.ROOT, env=env, check=True, timeout=10)
            self.assertEqual([label for _, label in model.hooks.events], ["probe"])

    def test_proxy_faults_and_both_waits(self):
        with fakes.Model().serve() as model, ThreadPoolExecutor(1) as pool:
            proxy = fakes.FaultProxy(model.port)
            with proxy.serve() as number:
                def get():
                    conn = HTTPConnection("127.0.0.1", number, timeout=5)
                    try:
                        conn.request("GET", "/api/tags")
                        return conn.getresponse().status
                    finally:
                        conn.close()

                for code in (400, 403, 409, 500):
                    proxy.fault = code
                    self.assertEqual(get(), code)
                for fault in ("reset", "reset_response"):
                    proxy.fault = fault
                    with self.assertRaises((ConnectionError, RemoteDisconnected)):
                        get()
                proxy.fault = None
                for stage in ("request", "response"):
                    arrived, resume = proxy.hooks.pause(stage)
                    future = pool.submit(get)
                    try:
                        self.assertTrue(arrived.wait(5))
                        self.assertFalse(future.done())
                    finally:
                        resume.set()
                    self.assertEqual(future.result(5), 200)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--job-parent"]:
        from p05.negative import _wait
        child = subprocess.Popen([*bench.BOOT, "tests/p05/test_sandbox.py", "--job-child"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait("job-ready")
        os._exit(0)
    elif sys.argv[1:2] == ["--job-child"]:
        from p05.negative import _wait
        (sandbox.ROOT / "job-ready").touch()
        _wait("job-release")
        (sandbox.ROOT / "job-done").touch()
        os._exit(0)
    elif sys.argv[1:2] == ["--watch-port"]:
        from p05.negative import watch_port
        watch_port(int(sys.argv[2]), int(sys.argv[3]))
    elif sys.argv[1:2] == ["--child"]:
        number = int(sys.argv[2])
        if sandbox.PORTS != {number} or storage.default_projects_dir().parent != Path.cwd():
            raise AssertionError("herança incorreta no filho")
        connection = HTTPConnection("127.0.0.1", number, timeout=5)
        try:
            connection.request("GET", "/api/tags")
            if connection.getresponse().status != 200:
                raise AssertionError("modelo falso indisponível")
        finally:
            connection.close()
    else:
        unittest.main()
