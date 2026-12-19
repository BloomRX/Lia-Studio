"""Exercise the composite using actual UBT graph validation and fake children."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import engine_process, unreal_build_execution as build
from app.lia.unreal_build_plan import _BuildPlanScope


class _Child:
    def __init__(self, line=b"", *, stderr=b"", code=0, on_wait=None, on_close=None, failure=None, blocking=False,
                 usage=None):
        self.line, self.stderr = line, stderr
        self.code, self.failure = code, failure
        self.on_wait, self.on_close, self.blocking = on_wait, on_close, blocking
        self.usage = usage
        self.waiting, self.released = Event(), Event()
        self.closed = False
        self.timeouts = []

    def wait(self, timeout, *, on_stdout, on_stderr, require_eof):
        assert require_eof
        self.timeouts.append(timeout)
        on_stdout(self.line)
        on_stderr(self.stderr)
        if self.on_wait is not None:
            self.on_wait()
        self.waiting.set()
        if self.blocking and not self.released.wait(3):
            raise AssertionError("a fixture bloqueada não foi cancelada")
        if self.failure is not None:
            raise self.failure
        return {"exit_code": self.code}

    def close(self):
        self.closed = True
        if self.blocking and not self.released.is_set():
            self.cancel()
        if self.on_close is not None:
            self.on_close()

    def cancel(self):
        if self.released.is_set():
            return False
        self.code = engine_process.CANCEL_EXIT_CODE
        self.released.set()
        return True

    def resource_usage(self):
        assert self.closed
        return self.usage


@unittest.skipUnless(os.name == "nt", "requires native Windows UBT argument parsing")
class UnrealBuildExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        engine, work, sdk = (self.root / name for name in ("ue", "work", "sdk"))
        project = work / "Project"
        self.intermediate = project / "Intermediate"
        for folder in (engine, sdk, self.intermediate):
            folder.mkdir(parents=True)
        compiler, linker, rc = (sdk / name for name in ("cl.exe", "link.exe", "rc.exe"))
        dotnet, ubt, source = (engine / name for name in ("dotnet.exe", "UnrealBuildTool.dll", "Default.rc2"))
        for file in (compiler, linker, rc, dotnet, ubt, source):
            file.touch()
        self.scope = _BuildPlanScope(engine, work, project, sdk, compiler, linker, rc, dotnet, ubt, source)
        self.plan_path = work / "Actions.json"
        self.export_argv = [str(dotnet), str(ubt), "FixtureEditor", f"-WriteOutdatedActions={self.plan_path}"]
        self.profile = object()
        self.overrides = {"PATH": str(sdk), "TEMP": str(work)}
        self.env = env_for(EnvProfile.BUILD, os.environ, self.overrides)
        self.memory = 64 * 1024 * 1024
        self.execution = self._execution()

    def _execution(self, *, query=None):
        return build.UnrealBuildExecution(self.export_argv, self.plan_path, self.scope, profile=self.profile,
                                          env=self.env, memory_limit_bytes=self.memory, target_query=query)

    def _query(self):
        project = self.scope.project / "Fixture.uproject"
        project.touch()
        source = self.scope.project / "Source"
        source.mkdir()
        for name in ("Fixture", "FixtureEditor"):
            (source / f"{name}.Target.cs").touch()
        candidate = self.intermediate / "LiaQueryTargets-fixture.json"
        argv = (str(self.scope.dotnet), str(self.scope.ubt), "-Mode=QueryTargets", f"-Project={project}",
                f"-Output={candidate}")
        return build.TargetQuery(argv, candidate, "FixtureEditor"), self.intermediate / "TargetInfo.json"

    def _emit_targets(self, query, *, editor_path="../Source/FixtureEditor.Target.cs", editor_type="Editor"):
        query.candidate.write_text(json.dumps({"Targets": [
            {"Name": "Fixture", "Path": "../Source/Fixture.Target.cs", "Type": "Game"},
            {"Name": query.target, "Path": editor_path, "Type": editor_type},
        ]}), encoding="utf-8")

    def _write_plan(self, *, invalid_link=False):
        nodes = []
        for action_id, tool, kind, requires in ((2, self.scope.linker, "Link", [1]),
                                                 (1, self.scope.compiler, "Compile", [])):
            rsp = self.intermediate / f"action-{action_id}.rsp"
            rsp.write_text("/nologo", encoding="utf-8")
            args = [f"@{rsp}"] if action_id == 1 or not invalid_link else ["/unrecognized"]
            nodes.append({"Id": action_id, "CommandPath": str(tool), "Type": kind,
                          "WorkingDirectory": str(self.scope.project), "CommandArguments": subprocess.list2cmdline(args),
                          "ProducedItems": [str(self.intermediate / f"action-{action_id}.out")], "DeleteItems": [],
                          "RootPaths": {"bUseVfs": False}, "PrerequisiteActions": requires})
        self.plan_path.write_text(json.dumps({"Environment": {"PATH": "ignore-me", "UNTRUSTED": "data"}, "Actions": nodes}),
                                  encoding="utf-8")

    def _children(self, *children):
        queued = list(children)
        launched = []

        def launch(*_, **__):
            self.assertTrue(all(child.closed for child in launched), "each Job must be reaped before its successor")
            child = queued.pop(0)
            launched.append(child)
            return child

        return self.enterContext(patch.object(engine_process, "start", side_effect=launch))

    def test_validates_export_then_runs_graph_in_order_in_same_profile(self):
        expected_env = dict(self.env)
        self.overrides["PATH"] = "late mutation"
        self.export_argv[2] = "late mutation"
        children = [_Child(line, usage={"job_cpu_ms": cpu, "job_process_count": count, "job_peak_memory_bytes": peak},
                           on_wait=self._write_plan if cpu == 5 else None)
                    for line, cpu, count, peak in ((b"export", 5, 1, 20), (b"compile", 7, 2, 60), (b"link", 3, 1, 40))]
        start = self._children(*children)
        result = self.execution.wait(10)
        self.assertEqual(result["exit_code"], 0)
        self.assertLess(result["stdout"].index("UBT export"), result["stdout"].index("Compile/cl.exe"))
        self.assertLess(result["stdout"].index("Compile/cl.exe"), result["stdout"].index("Link/link.exe"))
        self.assertEqual([call.args[0][0] for call in start.call_args_list],
                         list(map(str, (self.scope.dotnet, self.scope.compiler, self.scope.linker))))
        self.assertEqual(start.call_args_list[0].args[0][2], "FixtureEditor")
        self.assertEqual([call.args[1] for call in start.call_args_list], [self.scope.work, self.scope.project, self.scope.project])
        for call in start.call_args_list:
            self.assertEqual(call.args[2], expected_env)
            self.assertEqual(call.kwargs, {"appcontainer": self.profile, "memory_limit_bytes": self.memory})
        timeouts = [child.timeouts[0] for child in children]
        self.assertTrue(0 < timeouts[2] <= timeouts[1] <= timeouts[0] <= 10)
        usage = self.execution.resource_usage()
        self.assertEqual((usage["job_cpu_ms"], usage["job_process_count"], usage["job_peak_memory_bytes"]), (15, 4, 60))
        self.assertGreaterEqual(usage["elapsed_ms"], 0)
        self.assertEqual(result, self.execution.wait(1))
        self.assertEqual(start.call_count, 3)

    def test_check_of_later_invalid_action_prevents_all_replay(self):
        start = self._children(_Child(b"export retained", on_wait=lambda: self._write_plan(invalid_link=True)))
        with self.assertRaisesRegex(ValueError, "forma de compilação/link"):
            self.execution.wait(10)
        start.assert_called_once()
        self.assertIn("export retained", self.execution.snapshot()["stdout"])
        self.assertIn("Plano UBT recusado", self.execution.snapshot()["stderr"])

    def test_stage_failure_keeps_logs_and_skips_successor(self):
        start = self._children(_Child(b"export retained", on_wait=self._write_plan),
                               _Child(b"compiling", stderr=b"compile failed", code=6))
        result = self.execution.wait(10)
        self.assertEqual(result["exit_code"], 6)
        self.assertIn("export retained", result["stdout"])
        self.assertIn("compiling", result["stdout"])
        self.assertIn("compile failed", result["stderr"])
        self.assertEqual(start.call_count, 2)
        self.assertNotIn("job_cpu_ms", self.execution.resource_usage())

    def test_silent_compiler_exit_identifies_failed_stage_and_preserves_native_code(self):
        start = self._children(_Child(on_wait=self._write_plan), _Child(b"Probe.cpp", code=0xC0000409))
        result = self.execution.wait(10)
        self.assertEqual(result["exit_code"], 0xC0000409)
        self.assertIn("Erro em Compile/cl.exe", result["stdout"])
        self.assertIn("3221226505 (0xC0000409)", result["stdout"])
        self.assertEqual(result["stderr"], "")
        self.assertEqual(start.call_count, 2)

    def test_timeout_reaps_child_without_running_remaining_actions(self):
        child = _Child(b"timed out", failure=TimeoutError("fixture deadline"))
        start = self._children(_Child(b"export", on_wait=self._write_plan), child)
        with self.assertRaises(TimeoutError):
            self.execution.wait(2)
        self.assertTrue(child.closed)
        self.execution.close()
        self.assertIn("timed out", self.execution.snapshot()["stdout"])
        with self.assertRaises(TimeoutError):
            self.execution.wait(10)
        self.assertEqual(start.call_count, 2)

    def test_cancel_before_wait_never_starts_export(self):
        start = self._children()
        self.assertTrue(self.execution.cancel())
        self.assertEqual(self.execution.wait(2)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        start.assert_not_called()
        self.assertIsNone(self.execution.resource_usage())

    def test_active_cancellation_notifies_job_and_preserves_logs(self):
        child = _Child(b"export progress", blocking=True)
        start = self._children(child)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.execution.wait, 5)
            self.assertTrue(child.waiting.wait(2))
            self.assertIn("export progress", self.execution.snapshot()["stdout"])
            self.assertTrue(self.execution.cancel())
            self.assertTrue(child.released.is_set())
            self.assertEqual(future.result(timeout=2)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        start.assert_called_once()
        self.assertTrue(child.closed)

    def test_cancel_between_replay_actions_skips_next_launch(self):
        start = self._children(_Child(on_wait=self._write_plan), _Child(b"compiler ended", on_close=self.execution.cancel))
        result = self.execution.wait(5)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertIn("compiler ended", result["stdout"])
        self.assertEqual(start.call_count, 2)

    def test_close_cancels_active_child_and_waits_for_its_cleanup(self):
        child = _Child(b"export progress", blocking=True)
        start = self._children(child)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.execution.wait, 5)
            self.assertTrue(child.waiting.wait(2))
            self.execution.close()
            self.assertTrue(child.closed)
            self.assertEqual(future.result(timeout=2)["exit_code"], engine_process.CANCEL_EXIT_CODE)
        start.assert_called_once()

    def test_cleanup_failure_is_visible_to_close_and_prevents_next_stage(self):
        def unconfirmed():
            raise OSError("encerramento não confirmado")

        start = self._children(_Child(b"export retained", on_wait=self._write_plan, on_close=unconfirmed))
        with self.assertRaisesRegex(OSError, "encerramento não confirmado"):
            self.execution.wait(5)
        with self.assertRaisesRegex(OSError, "encerramento não confirmado"):
            self.execution.close()
        self.assertIn("export retained", self.execution.snapshot()["stdout"])
        start.assert_called_once()

    def test_logs_are_bounded_across_stages_and_keep_the_final_diagnostic(self):
        self._children(_Child(b"first" + b"x" * 200, stderr=b"y" * 200, on_wait=self._write_plan),
                       _Child(b"z" * 200, stderr=b"final diagnostic", code=6))
        with patch.object(build, "_LOG_LIMIT", 150):
            result = self.execution.wait(5)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["stdout"].encode()), 150)
        self.assertLessEqual(len(result["stderr"].encode()), 150)
        self.assertIn("first", result["stdout"])
        self.assertTrue(result["stderr"].endswith("final diagnostic"))

    def test_existing_plan_is_rejected_before_export(self):
        self._write_plan()
        start = self._children()
        with self.assertRaisesRegex(ValueError, "arquivo novo"):
            self.execution.wait(5)
        start.assert_not_called()

    def test_query_targets_runs_after_replay_and_atomically_publishes_cache(self):
        query, destination = self._query()
        execution = self._execution(query=query)
        destination.write_bytes(b"previous cache")

        def emit_candidate():
            self.assertEqual(destination.read_bytes(), b"previous cache")
            self._emit_targets(query)

        child = _Child(b"targets listed", on_wait=emit_candidate)
        start = self._children(_Child(on_wait=self._write_plan), _Child(), _Child(), child)
        result = execution.wait(10)
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("UBT QueryTargets", result["stdout"])
        self.assertIn("targets listed", result["stdout"])
        self.assertFalse(query.candidate.exists())
        self.assertEqual(json.loads(destination.read_bytes())["Targets"][-1]["Name"], query.target)
        self.assertEqual(start.call_count, 4)
        self.assertEqual(start.call_args.args, (list(query.argv), self.scope.work, self.env))
        self.assertEqual(start.call_args.kwargs, {"appcontainer": self.profile, "memory_limit_bytes": self.memory})
        self.assertTrue(child.closed)

    def test_wrong_editor_type_keeps_previous_cache_and_preserves_diagnostic(self):
        query, destination = self._query()
        execution = self._execution(query=query)
        destination.write_bytes(b"previous cache")
        query_child = _Child(on_wait=lambda: self._emit_targets(query, editor_type="Game"))
        self._children(_Child(on_wait=self._write_plan), _Child(), _Child(), query_child)
        with self.assertRaisesRegex(ValueError, "target Editor autorizado"):
            execution.wait(10)
        self.assertEqual(destination.read_bytes(), b"previous cache")
        self.assertIn("TargetInfo recusado", execution.snapshot()["stderr"])
        self.assertTrue(query_child.closed)

    def test_query_targets_refuses_outside_target_path_and_oversized_output(self):
        query, destination = self._query()
        self._emit_targets(query, editor_path="../../outer.Target.cs")
        with self.assertRaisesRegex(ValueError, "fora do snapshot"):
            self.execution._validate_target_cache(query)
        query.candidate.write_bytes(b" " * (1024**2 + 1))
        with self.assertRaisesRegex(ValueError, "acima de 1 MiB"):
            self.execution._validate_target_cache(query)
        self.assertFalse(destination.exists())

    def test_query_targets_rejects_preexisting_candidate_before_that_launch(self):
        query, destination = self._query()
        self._emit_targets(query)
        execution = self._execution(query=query)
        start = self._children(_Child(on_wait=self._write_plan), _Child(), _Child())
        with self.assertRaisesRegex(ValueError, "candidato JSON novo"):
            execution.wait(10)
        self.assertEqual(start.call_count, 3)
        self.assertFalse(destination.exists())

    def test_query_targets_refuses_output_linked_to_another_file(self):
        query, destination = self._query()
        execution = self._execution(query=query)
        outside = self.root / "outside.json"
        outside.write_bytes(b"outside")
        self._children(_Child(on_wait=self._write_plan), _Child(), _Child(),
                       _Child(on_wait=lambda: os.link(outside, query.candidate)))
        with self.assertRaisesRegex(ValueError, "regular e independente"):
            execution.wait(10)
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertFalse(destination.exists())

    def test_query_targets_cancellation_after_job_reap_leaves_previous_cache(self):
        query, destination = self._query()
        execution = self._execution(query=query)
        destination.write_bytes(b"previous cache")
        self._children(_Child(on_wait=self._write_plan), _Child(), _Child(),
                       _Child(on_close=execution.cancel))
        result = execution.wait(10)
        self.assertEqual(result["exit_code"], engine_process.CANCEL_EXIT_CODE)
        self.assertEqual(destination.read_bytes(), b"previous cache")

    def test_nonzero_query_targets_exit_skips_publication(self):
        query, destination = self._query()
        execution = self._execution(query=query)
        self._children(_Child(on_wait=self._write_plan), _Child(), _Child(),
                       _Child(code=6, stderr=b"target rule error", on_wait=lambda: self._emit_targets(query)))
        result = execution.wait(10)
        self.assertEqual(result["exit_code"], 6)
        self.assertIn("target rule error", result["stderr"])
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
