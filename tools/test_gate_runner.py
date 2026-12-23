"""python -B -m unittest tools.test_gate_runner. Sem gates nem arquivos de evidência."""
from contextlib import nullcontext, redirect_stdout
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import gate_runner as gate


BASE = Path(gate.ROOT.anchor) / "qa"
TOOLS = (BASE / "env/Scripts/python.exe", BASE / "bin/node.exe", BASE / "git/git.exe")
HEAD = "a" * 40
CLEAN = {"head": HEAD, "clean": True}
BASE_RECEIPT = {"head": HEAD, "python": "3.11.8", "status": "OK", "ran": 115, "skipped": 3,
                "log_sha256": "b" * 64}
HOST = dict(ram_mib=16384, commit_mib=16384, disk_mib=4096, cores=4, cpu_percent=32)
IDLE = dict(verify_alpha=0, kernel=0, engine=0, ambiguous=0)
JOB = {"args": ["verify_alpha.py", "--part", "1"], "keys": ["locks"]}
OK = "Ran 21 tests in 5s\nOK\nCHECK_RESULT locks PASS\nOK: parte 1/10 concluída.\n"
SKIPPED = OK.replace("OK\n", "OK (skipped=1)\n")
B20 = """== C2 ==
ERROR: test_b20_policy_and_accounts (__main__.BarrierTests)
subprocess.TimeoutExpired: Command 'test_locks.py --worker' timed out after 180 seconds
FAILED (errors=1)
CHECK_RESULT locks FAIL
"""


def result(rc=0, cpu=97):
    return {"rc": rc, "job": {"job_active_processes": 0}, "duration_s": 190, "locks_end_s": 190,
            "samples": [{"s": t, "locks": True, "cpu_percent": cpu} for t in (184, 186, 188)]}


class Rules(unittest.TestCase):
    def test_inventory(self):
        plan = gate.inventory()
        self.assertIn("locks", plan["part1"]["keys"])
        self.assertNotIn("part11", plan)
        self.assertEqual(plan["part8"]["args"], ["verify_alpha.py", "--part", "8"])
        self.assertEqual(plan["kernel"]["args"], ["tests/p05/test_kernel.py", "-v"])
        self.assertNotIn("recovery.py", str(plan))
        self.assertIn("80e9b54 B1", plan["history"]["red"])
        with patch.object(Path, "read_text", return_value="PARTS = ()"):
            with self.assertRaises(gate.Blocked):
                gate.literal("verify_alpha.py", "PARTS")

    def test_window_suite_coverage(self):
        import verify_alpha

        plan = gate.inventory()
        for part, key, file in (
            ("part9", "conversation_tasks", "tests/test_conversation_tasks.py"),
            ("part9", "conversation_flow", "tests/p05/test_conversation_flow.py"),
            ("part9", "project_chat", "tests/test_project_chat.cjs"),
            ("part10", "desktop_flow", "tests/p05/test_desktop_flow.py"),
            ("part10", "homologa_janela", "tests/test_homologa_janela.py"),
            ("part10", "ui_quality", "tests/test_ui_quality.py"),
        ):
            with self.subTest(suite=key):
                self.assertIn(key, plan[part]["keys"])
                self.assertEqual(verify_alpha.CHECKS[key][1][1], file)
        script = "tests/test_homologa_janela.py"
        self.assertEqual(verify_alpha.CHECKS["homologa_janela"][1],
                         [sys.executable, script, "Supervisor", "Mutants"])
        self.assertEqual(plan["homologa_cli"]["args"], [script, "NativeCLI", "-v"])

    def test_external(self):
        for value in ("", "local", gate.ROOT, gate.ROOT / "studio-runner-gates"):
            with self.subTest(value=value), self.assertRaises(gate.Blocked):
                gate.external(value)
        with patch.object(Path, "exists", return_value=True), self.assertRaises(gate.Blocked):
            gate.external(BASE)

    def test_temp_length_and_write(self):
        with patch.object(Path, "mkdir") as mkdir:
            with self.assertRaisesRegex(gate.EnvironmentFault, "limite 40"):
                with gate.scratch(BASE / ("a" * 41)):
                    pass
            mkdir.assert_not_called()
        with (patch.object(Path, "mkdir"), patch.object(gate, "grant_user"),
              patch.object(Path, "stat", return_value=SimpleNamespace(st_ino=2, st_dev=1)),
              patch.object(Path, "resolve", lambda p, **kw: p),
              patch.object(Path, "write_bytes", side_effect=PermissionError) as write,
              patch.object(gate.shutil, "rmtree") as cleanup):
            with self.assertRaises(PermissionError):
                with gate.scratch(BASE):
                    self.fail("TEMP sem permissão foi admitido")
            write.assert_called_once()
            cleanup.assert_called_once()

    def test_scratch_grants_owner_rights(self):
        # Raiz fora do perfil so concede Modificar: sem WRITE_OWNER o icacls /setintegritylevel
        # da bancada falha com codigo 5 (partes 7 e 8). A pasta da tentativa precisa do grant.
        order = []
        with (patch.object(Path, "mkdir", lambda p, **kw: order.append(("mkdir", p.name))),
              patch.object(gate, "grant_user", lambda folder: order.append(("grant", folder.name))),
              patch.object(Path, "stat", return_value=SimpleNamespace(st_ino=2, st_dev=1)),
              patch.object(Path, "resolve", lambda p, **kw: p),
              patch.object(Path, "write_bytes"), patch.object(Path, "unlink"), patch.object(Path, "rmdir"),
              patch.object(gate.bench, "check_workspace_acl", side_effect=lambda p: order.append(("acl", p.name))),
              patch.object(gate.os.path, "samestat", return_value=True), patch.object(gate.shutil, "rmtree")):
            with gate.scratch(BASE) as folder:
                pass
        self.assertEqual([step for step, _ in order[-4:]], ["mkdir", "grant", "mkdir", "acl"])
        self.assertEqual(order[-3][1], folder.name)
        self.assertEqual(order[-1][1], ".acl")

    def test_scratch_has_the_windows_local_folder(self):
        # Sem ela, o Windows PowerShell grava Microsoft/ na pasta atual e suja o worktree.
        with gate.scratch(BASE) as folder:
            profile = Path(gate.environment(folder, *TOOLS)["USERPROFILE"])
            self.assertTrue((profile / "AppData/Local").is_dir())
        self.assertFalse(folder.exists())

    def test_grant_user(self):
        self.enterContext(patch.object(gate.os, "environ", {"SYSTEMROOT": str(BASE), "PRIVATE": "fake"}))
        sid = "S-1-5-21-1-2-3-1001"
        done = lambda rc, out=b"": SimpleNamespace(returncode=rc, stdout=out)
        with patch.object(gate.subprocess, "run", side_effect=[done(0, f'"pc\\u","{sid}"\r\n'.encode()), done(0)]) as run:
            gate.grant_user(BASE / "g1")
        who, icacls = (call.args[0] for call in run.call_args_list)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs.get("env"), {"SYSTEMROOT": str(BASE)})
        self.assertEqual(Path(who[0]).name, "whoami.exe")
        self.assertEqual(Path(icacls[0]).name, "icacls.exe")
        self.assertEqual(icacls[1:], [str(BASE / "g1"), "/grant", f"*{sid}:(OI)(CI)F"])
        for first, second, reason in ((done(1), done(0), "SID"), (done(0, b"sem sid"), done(0), "SID"),
                                      (done(0, f'"u","{sid}"'.encode()), done(5), "recusado")):
            with self.subTest(reason=reason), patch.object(gate.subprocess, "run", side_effect=[first, second]):
                with self.assertRaisesRegex(gate.EnvironmentFault, reason):
                    gate.grant_user(BASE / "g1")

    def test_inherited_acl_refusal_blocks_and_cleans_scratch(self):
        with (patch.object(Path, "mkdir"), patch.object(gate, "grant_user"),
              patch.object(Path, "resolve", lambda p, **kw: p), patch.object(Path, "stat"),
              patch.object(Path, "write_bytes"), patch.object(Path, "unlink"),
              patch.object(gate.os.path, "samestat", return_value=True), patch.object(gate.shutil, "rmtree") as clean,
              patch.object(gate.bench, "check_workspace_acl", side_effect=gate.bench.Violation(
                  "Win32 5 WRITE_OWNER /setintegritylevel")), self.assertRaisesRegex(
                      gate.EnvironmentFault, "Win32 5 WRITE_OWNER /setintegritylevel")):
            with gate.scratch(BASE):
                self.fail("a bancada não herdou WRITE_OWNER")
        clean.assert_called_once()

    def test_imported_main_uses_utf8_on_pipes(self):
        data = io.BytesIO()
        with io.TextIOWrapper(data, encoding="cp1252", errors="strict") as stream, redirect_stdout(stream):
            with patch.object(gate, "inventory", return_value={"v2_ui → ✓": {}}):
                self.assertEqual(gate.main(["--list"]), 0)
            stream.flush()
            self.assertEqual(data.getvalue().decode("utf-8").strip(), "v2_ui → ✓")

    def test_exclusive(self):
        from app.lia import windows_process_launch
        create, close = Mock(return_value=456), Mock()
        with (patch.object(gate.ctypes, "WinDLL", create=True),
              patch.object(gate.ctypes, "set_last_error", create=True),
              patch.object(gate.ctypes, "get_last_error", return_value=183, create=True),
              patch.object(windows_process_launch, "bind", side_effect=[create, close])):
            with self.assertRaisesRegex(gate.Blocked, "outro gate"):
                with gate.exclusive():
                    pass
        close.assert_called_once_with(456)

    def test_environment(self):
        parent = {"SYSTEMROOT": str(BASE), "TEMP": "", "TMP": "x" * 180, "PATH": "errado",
                  "GEMINI_API_KEY": "fake", "GOOGLE_API_KEY": "fake", "NODE_COMPILE_CACHE": "fake"}
        with patch.object(gate.os, "environ", parent):
            env = gate.environment(BASE, *TOOLS)
        self.assertEqual(env["TEMP"], str(BASE))
        self.assertEqual(env["TMP"], str(BASE))
        self.assertEqual(env["PATH"].split(os.pathsep)[:3], [str(p.parent) for p in TOOLS])
        self.assertFalse({"GEMINI_API_KEY", "GOOGLE_API_KEY", "NODE_COMPILE_CACHE"} & env.keys())
        with (patch.object(os, "environ", env), patch.object(sys, "argv", ["-c", "verify_alpha.py"]),
              patch("runpy.run_path") as launch):
            exec(gate.BOOT, {})
            launch.assert_called_once_with("verify_alpha.py", run_name="__main__")
            self.assertEqual(os.environ["NODE_DISABLE_COMPILE_CACHE"], "1")

    def test_alethe_reaches_the_delivered_child(self):
        # Fábrica de ambiente e supervise() reais; só a partida do processo é simulada.
        queue = str(BASE / "alethe/queue.py")
        parent = {"SYSTEMROOT": str(BASE), "ALETHE_QUEUE_PY": queue, "ALETHE_QUEUE_DIR": "x", "HOME": "h"}
        job = {"args": ["verify_alpha.py", "--part", "10"], "keys": ["coord_roles"]}
        def delivered(job, exists=True):
            seen = {}
            def start(argv, cwd, env, **kwargs):
                seen.update(argv=argv, env=dict(env))
                raise gate.Blocked("parar antes da partida")
            with (patch.object(gate.os, "environ", parent), patch.object(Path, "is_file", return_value=exists),
                  patch.object(gate.engine_process, "start", start),
                  patch.object(gate.env_for.__globals__["owner_guard"], "verifiers", return_value=frozenset())):
                argv = [str(BASE / "python.exe"), "-I", "-B", "-X", "utf8", "-c", gate.BOOT,
                        *gate.alethe_option(job), *job["args"]]
                with self.assertRaises(gate.Blocked):
                    gate.supervise(argv, gate.environment(BASE, *TOOLS), 5, {})
            child = dict(seen["env"])
            with (patch.object(os, "environ", child), patch.object(sys, "argv", ["-c", *seen["argv"][7:]]),
                  patch("runpy.run_path")):
                exec(gate.BOOT, {})
                self.assertEqual(sys.argv, job["args"])
            self.assertNotIn("ALETHE_QUEUE_PY", seen["env"])  # o perfil TOOL não foi ampliado
            self.assertFalse({"ALETHE_QUEUE_DIR", "HOME"} & child.keys())
            return child.get("ALETHE_QUEUE_PY")
        self.assertEqual(delivered(job), queue)
        for key in ("coord_b", "coord_review", "coord_copy", "coord_mutants"):
            self.assertEqual(delivered(dict(job, keys=[key])), queue)
        self.assertIsNone(delivered(job, exists=False))
        self.assertIsNone(delivered({"args": ["verify_alpha.py", "--part", "1"], "keys": ["locks"]}))
        parent["ALETHE_QUEUE_PY"] = "queue.py"
        self.assertIsNone(delivered(job))

    def test_phase_b_bootstrap(self):
        import verify_alpha
        # Intercepta antes de criar o Job e mantém a seleção real do script.
        env = {"TEMP": str(BASE)}
        with (patch.object(verify_alpha, "os", SimpleNamespace(name="nt")),
              patch.dict(sys.modules), patch.object(sys, "base_prefix", str(BASE / "base")),
              patch.object(gate.bench, "fresh", return_value=nullcontext((BASE, env))) as fresh,
              patch.object(Path, "exists", return_value=False),
              patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True),
              patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run,
              redirect_stdout(io.StringIO())):
            sys.modules.pop("app", None)
            for key in ("coord_b", "coord_copy", "coord_mutants", "coord_review", "coord_alethe", "coord"):
                self.assertTrue(verify_alpha.run_check(key))
                fresh.assert_called_with(alethe=key != "coord", suite=f"tests/test_{key}.py")
                boot = gate.bench.BOOT.copy()
                if key not in ("coord_alethe", "coord"):
                    boot[0] = str(BASE / "base/python.exe")
                self.assertEqual(run.call_args.args[0], [*boot, "--supervise", *boot, f"tests/test_{key}.py", "-v"])
                self.assertIs(run.call_args.kwargs["env"], env)

    def test_coord_copies_are_explicit_and_scoped(self):
        source, target = BASE / "inputs", BASE / "scratch/alethe"
        cases = {"coord_copy": ["snapshot-v1.json", "higiene.py"], "coord_b": ["despachar.py"],
                 "coord_review": ["despachar.py"], "coord_mutants": ["despachar.py", "higiene.py"],
                 "coord_alethe": [], "core": []}
        with (patch.object(sys, "_xoptions", {}), patch.object(Path, "resolve", lambda p, **kw: p),
              patch.object(Path, "exists", return_value=True), patch.object(Path, "is_file", return_value=True),
              patch.object(Path, "stat", return_value=SimpleNamespace(st_nlink=1)),
              patch.object(gate.shutil, "copyfile") as copy):
            gate.bench.copy_coord_fixtures("tests/test_coord_copy.py", target)
            copy.assert_not_called()
            sys._xoptions["lia_coord_fixtures"] = str(source)
            for key, files in cases.items():
                copy.reset_mock()
                gate.bench.copy_coord_fixtures(f"tests/test_{key}.py", target)
                self.assertEqual([c.args for c in copy.call_args_list], [(source / f, target / f) for f in files])
            with patch.object(Path, "stat", return_value=SimpleNamespace(st_nlink=2)), self.assertRaises(gate.bench.Violation):
                gate.bench.copy_coord_fixtures("tests/test_coord_b.py", target)

    def test_only_pinned_local_coord_patch(self):
        from p05 import git_policy
        policy = SimpleNamespace(suite="test_coord_copy", root=BASE)
        folder = BASE / "tmp/case"
        argv = ["apply", str(gate.ROOT / "docs/propostas/higiene-leases.patch")]
        with (patch.object(Path, "resolve", lambda p, **kw: p),
              patch.object(Path, "exists", return_value=False), patch.object(Path, "is_file", return_value=True),
              patch.object(Path, "stat", return_value=SimpleNamespace(st_nlink=1)),
              patch.object(os.path, "lexists", return_value=False)):
            self.assertTrue(git_policy._coord_patch(policy, argv, folder))
            self.assertFalse(git_policy._coord_patch(policy, argv, gate.ROOT))
            self.assertFalse(git_policy._coord_patch(policy, [*argv, "--unsafe-paths"], folder))
            with patch.object(Path, "read_bytes", return_value=b"outro"):
                self.assertFalse(git_policy._coord_patch(policy, argv, folder))
            with patch.object(Path, "exists", return_value=True):
                self.assertFalse(git_policy._coord_patch(policy, argv, folder))
            with patch.object(os.path, "lexists", return_value=True):
                self.assertFalse(git_policy._coord_patch(policy, argv, folder))
            policy.suite = "test_coord"
            self.assertFalse(git_policy._coord_patch(policy, argv, folder))

    def test_tools(self):
        probe = ["3.11.8", str(BASE / "env"), str(BASE / "base"), *map(str, TOOLS)]
        with patch.object(Path, "is_file", return_value=False), self.assertRaises(gate.EnvironmentFault):
            gate.check_tools({}, *TOOLS)
        with patch.object(Path, "is_file", return_value=True), patch.object(gate, "query") as query:
            query.side_effect = [json.dumps(probe), "v24.0.0", "git version 2"]
            self.assertEqual(gate.check_tools({}, *TOOLS)["node"], "v24.0.0")
            for pos, wrong in [(0, "3.14.3"), (2, probe[1]), (3, None), (4, str(TOOLS[0]))]:
                changed = probe.copy()
                changed[pos] = wrong
                query.side_effect = [json.dumps(changed), "v24.0.0", "git version 2"]
                with self.subTest(pos=pos), self.assertRaises(gate.Blocked):
                    gate.check_tools({}, *TOOLS)

    def test_git_and_processes(self):
        with (patch.object(gate, "env_for"), patch.object(gate.engine_process, "run_command") as run):
            run.side_effect = [subprocess.CompletedProcess([], 0, data.encode()) for data in
                               (HEAD, "?? file", json.dumps(IDLE), "{}")]
            self.assertEqual(gate.revision(TOOLS[-1], {}), dict(CLEAN, clean=False))
            self.assertIn("--untracked-files=all", run.call_args.args[0])
            self.assertEqual(gate.processes({"SYSTEMROOT": str(BASE)}), IDLE)
            self.assertIn("SELECT ProcessId FROM", run.call_args.args[0][-1])
            with self.assertRaises(gate.Blocked):
                gate.processes({"SYSTEMROOT": str(BASE)})
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 9, b"")
            with self.assertRaises(gate.Blocked):
                gate.query(["git"], {})

    def test_capacity(self):
        limits = gate.resources.Limits()
        self.assertEqual(gate.capacity(HOST, limits, 3), 3)
        self.assertEqual(gate.capacity(dict(HOST, ram_mib=4700), limits, 4), 1)
        for key in ("ram_mib", "commit_mib", "disk_mib"):
            for value in (None, 3071):
                with self.subTest(key=key, value=value), self.assertRaises(gate.Blocked):
                    gate.capacity(dict(HOST, **{key: value}), limits, 2)

    def test_supervisor(self):
        process = Mock()
        process.resource_usage.return_value = {"job_active_processes": 0}

        def wait(timeout, on_tick, on_stdout, on_stderr, require_eof):
            self.assertEqual(timeout, 6)
            self.assertTrue(require_eof)
            on_stdout(b"== C2 ==\n")
            on_tick()
            on_tick()
            on_stdout(b"CHECK_RESULT locks FAIL\n")
            on_stderr(b"error")
            raise TimeoutError

        process.wait.side_effect = wait
        record = {"rc": None}
        with (patch.object(gate.engine_process, "start", return_value=process),
              patch.object(gate, "env_for"), patch.object(gate.resources, "sample", return_value=HOST),
              patch.object(gate.time, "monotonic", side_effect=[0, 1, 2, 4, 6])):
            self.assertIn("error", gate.supervise(["fake"], {}, 6, record))
        self.assertEqual(record["timeout"], "externo")
        self.assertEqual(record["duration_s"], 6)
        self.assertEqual(record["locks_end_s"], 4)
        self.assertEqual([s["s"] for s in record["samples"] if s["locks"]], [2])
        process.close.assert_called_once()

    def test_evidence(self):
        for cpu, expected in ((98, gate.ENV), (94, gate.UNKNOWN), (None, gate.UNKNOWN)):
            record = result(1, cpu)
            self.assertEqual(gate.classify(JOB, B20, record, 95), expected)
            self.assertEqual(record["timeout"], "B20")
            self.assertEqual("proof" in record, expected == gate.ENV)
        for change in ({"samples": []}, {"locks_end_s": 290}, {"job": None}):
            self.assertEqual(gate.classify(JOB, B20, dict(result(1), **change), 95), gate.UNKNOWN)
        self.assertEqual(gate.classify(JOB, B20 + "CHECK_RESULT core-1 FAIL\n", result(1), 95), gate.PRODUCT)
        self.assertEqual(gate.classify(JOB, "timeout 180", result(1), 95), gate.UNKNOWN)
        self.assertEqual(gate.classify(JOB, "", dict(result(None), timeout="externo"), 95), gate.ENV)
        self.assertEqual(gate.classify(JOB, "CHECK_RESULT locks FAIL\n", result(), 95), gate.PRODUCT)

    def test_no_false_green(self):
        record = result()
        self.assertIsNone(gate.classify(JOB, "ℹ tests 2\nℹ skipped 0\nCHECK_RESULT locks PASS\n"
                                        "OK: parte 1/10 concluída.\n", result(), 95))
        self.assertEqual(gate.classify(JOB, SKIPPED + "# skipped 3\n", record, 95), "INCOMPLETO")
        self.assertEqual((record["ran"], record["skipped"], record["checks"], record["FAIL"]), (21, 4, 1, 0))
        for log in ("", OK.replace("locks", "x"), OK.split("OK: parte")[0], OK + "NÃO EXECUTADO (Node.js"):
            self.assertEqual(gate.classify(JOB, log, result(), 95), gate.UNKNOWN)
        self.assertEqual(gate.classify({}, "OK", result(), 95), gate.UNKNOWN)
        red = {"red": ["a B1", "b B1"]}
        first = "a B1 RED (recorte histórico)\n"
        self.assertEqual(gate.classify(red, first, result(), 95), gate.UNKNOWN)
        self.assertIsNone(gate.classify(red, first + first.replace("a B1", "b B1"), result(), 95))

    def test_missing_systemroot(self):
        with patch.object(gate.os, "environ", {}):
            try:
                gate.environment(BASE, *TOOLS)
            except gate.EnvironmentFault as exc:
                self.assertIn("SYSTEMROOT", str(exc))
            except KeyError:
                self.fail("KeyError solto")
            else:
                self.fail("deveria falhar")

    def test_alethe_skip_is_omitted_coverage(self):
        keys = ["coord_b", "coord_alethe", "coord_roles", "coord_roles_mutants",
                "coord_copy", "coord_review", "coord_mutants"]
        job = {"args": ["verify_alpha.py", "--part", "10"], "keys": keys}
        good = "Ran 3 tests in 1s\n\nOK\n"
        def log(key=None, body=good):
            return ("".join(f"{body if k == key else good}CHECK_RESULT {k} PASS\n" for k in keys)
                    + "OK: parte 10/10 concluída.\n")
        self.assertIsNone(gate.classify(job, log(), result(), 95))
        skipped = "Ran 3 tests in 1s\n\nOK (skipped=1)\n"
        cases = {"skip": skipped, "sem resumo": "", "zero": "Ran 0 tests in 0s\n\nOK\n",
                 "sem OK": "Ran 3 tests in 1s\n", "truncada": good + gate.TRUNCATED + "\n",
                 "skip antes": "OK (skipped=2)\n" + good}
        for key in keys:
            for name, body in cases.items():
                with self.subTest(key=key, case=name):
                    self.assertFalse(gate.covered(body))
                    record = result()
                    expected = "INCOMPLETO" if name.startswith("skip") else gate.PRODUCT
                    self.assertEqual(gate.classify(job, log(key, body), record, 95), expected)
                    self.assertEqual(record["coverage_omitted"], [key])

    def test_direct_failure_and_skips(self):
        record = result(1)
        log = "Ran 8 tests in 1s\nFAILED (failures=2, errors=1, skipped=2)\n"
        self.assertEqual(gate.classify({}, log, record, 95), gate.PRODUCT)
        self.assertEqual((record["FAIL"], record["skipped"]), (3, 2))
        direct = record["suites"]["direct"]
        self.assertEqual((direct["ran"], direct["skipped"], direct["fully_skipped"]), (8, 2, False))
        self.assertEqual(len(direct["skips"]), 2)
        self.assertEqual(gate.classify({}, "Ran 8 tests in 1s\nOK (skipped=1)\n", result(), 95), "INCOMPLETO")

    def test_individual_skips(self):
        log = ("test_um (__main__.A.test_um) ... skipped 'symlink indisponível'\n"
               "Ran 2 tests in 1s\nOK (skipped=1)\n"
               "ok 1 - componente # SKIP sem GPU\n# tests 2\n# skipped 1\n"
               "﹣ janela (0.10ms) # ausente\nℹ tests 1\nℹ skipped 1\n")
        counts = gate.suite_counts(log, "nova")
        self.assertEqual(counts["skipped"], 3)
        self.assertEqual([s["reason"] for s in counts["skips"]], ["symlink indisponível", "sem GPU", "ausente"])
        self.assertEqual([s["test"] for s in counts["skips"]], ["test_um (__main__.A.test_um)", "componente", "janela"])
        self.assertTrue(all(s["requirement"] == "OBRIGATORIA" for s in counts["skips"]))
        self.assertEqual(gate.suite_counts(log.splitlines()[0])["skipped"], 1)
        doc = "test_um (C.test_um)\nDocumentação ... skipped 'motivo'\n"
        self.assertEqual(gate.suite_counts(doc)["skips"][0]["test"], "test_um (C.test_um)")

    def test_mixed_opt_in(self):
        test = "test_headless_with_real_ubt_and_pie"
        log = f"{test} (__main__.HeadlessTests.{test}) ... skipped 'opt-in'\n" + SKIPPED.replace("locks", "headless")
        record = result()
        job = dict(JOB, keys=["headless"])
        self.assertIsNone(gate.classify(job, log, record, 95))
        counts = record["suites"]["headless"]
        self.assertEqual(counts["requirement"], "OBRIGATORIA")
        self.assertIn("LIA_TEST_UNREAL_ROOT", counts["skips"][0]["enable"])
        for changed in (log.replace(test, "test_novo"), log.replace("skipped=1", "skipped=2")):
            self.assertEqual(gate.classify(job, changed, result(), 95), "INCOMPLETO")
        self.assertEqual(gate.classify(JOB, log.replace("headless PASS", "locks PASS"), result(), 95), "INCOMPLETO")

    def test_skip_boundaries(self):
        node = "ℹ tests 2\nℹ skipped 2\n"
        self.assertTrue(gate.suite_counts(node)["fully_skipped"])
        for segment in ("", "Ran 0 tests in 0s\nOK\n", node + gate.TRUNCATED, "# skipped 3\n"):
            self.assertFalse(gate.suite_counts(segment)["fully_skipped"])

    def test_cli_error(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(gate.main(["--json", "--jobs", "0"]), 2)
        self.assertEqual(json.loads(output.getvalue())["status"], "BLOCKED")


class Workflow(unittest.TestCase):
    """Exercita a CLI e os recibos em memória. Nenhum acesso a gates reais."""

    @classmethod
    def setUpClass(cls):
        cls.official = gate.inventory()

    def setUp(self):
        self.files = {}
        self.started = []
        self.plan = {"part1": JOB}
        self.replies = [(OK, result())]
        self.hash_file = mock_open()
        self.enterContext(patch.object(gate, "os", SimpleNamespace(
            name="nt", environ={"SYSTEMROOT": str(BASE)}, pathsep=os.pathsep)))
        self.enterContext(patch.object(gate, "inventory", return_value=self.plan))
        self.enterContext(patch.object(gate, "owner_guard"))
        self.enterContext(patch.object(gate, "exclusive", return_value=nullcontext()))
        self.enterContext(patch.object(Path, "exists", return_value=False))
        self.enterContext(patch.object(Path, "mkdir"))
        self.enterContext(patch.object(Path, "open", self.hash_file))
        self.enterContext(patch.object(Path, "write_text", autospec=True,
                                       side_effect=lambda p, data, **kw: self.files.update({p.name: data})))
        self.enterContext(patch.object(gate.shutil, "which", return_value=str(TOOLS[-1])))
        self.enterContext(patch.object(gate.shutil, "disk_usage", return_value=SimpleNamespace(free=2**34)))
        self.enterContext(patch.object(gate.resources, "sample", side_effect=lambda _: HOST.copy()))
        self.enterContext(patch.object(gate, "check_tools", return_value={"python": "3.11.8"}))
        self.active = self.enterContext(patch.object(gate, "processes", return_value=IDLE))
        self.git = self.enterContext(patch.object(gate, "revision", return_value=CLEAN))
        folders = iter(range(99))
        self.enterContext(patch.object(gate, "scratch", side_effect=lambda p: nullcontext(p / str(next(folders)))))
        self.enterContext(patch.object(gate, "supervise", side_effect=self.child))

    def child(self, argv, env, timeout, record):
        self.started.append((argv, env, timeout))
        log, values = self.replies.pop(0)
        record.update(values)
        return log

    def cli(self, *args, temp=str(BASE)):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = gate.main(["--evidence", str(BASE / "report"), "--temp-root", temp, "--json",
                            "--venv", str(BASE / "env"), "--node", str(TOOLS[1]), *args])
        report = json.loads(output.getvalue())
        self.assertEqual(rc, {"PASS": 0, "FAIL": 1, "BLOCKED": 2, "INCOMPLETO": 3}[report["status"]])
        self.assertIn("resumo.txt", self.files)
        self.assertIn("preflight.json", self.files)
        self.assertIn("resumo.json", self.files)
        self.assertEqual(report, json.loads(self.files["resumo.json"]))
        return report

    def test_receipt(self):
        report = self.cli()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["before"], report["after"])
        writes = self.hash_file().write.call_args_list
        self.assertEqual([c.args[0] for c in writes], [f"{s} HEAD={HEAD} clean=True\n" for s in ("before", "after")])
        self.assertIn("part1.txt", self.files)
        self.assertEqual(self.files["part1.txt"], OK)
        self.assertIn("ran=21", self.files["resumo.txt"])
        record, = report["parts"]["part1"]["attempts"]
        argv, env, timeout = self.started[0]
        self.assertEqual(record["argv"], argv)
        self.assertEqual(record["environment"]["TEMP"], env["TMP"])
        self.assertEqual(argv[-3:], JOB["args"])
        self.assertEqual(timeout, 1500)
        self.assertEqual(record["head"], HEAD)
        self.assertNotIn("base_receipt", report)

    def test_suite_skips(self):
        counts = {"coord_b": (14, 14), "coord_mutants": (5, 3), "coord_review": (36, 36),
                  "coord_roles": (4, 0)}
        log = ""
        for key, (ran, skipped) in counts.items():
            summary = f"OK (skipped={skipped})" if skipped else "OK"
            log += f"Ran {ran} tests in 1s\n\n{summary}\nCHECK_RESULT {key} PASS\n"
        log += "# tests 3\n# skipped 1\nCHECK_RESULT ui PASS\nOK: parte 10/10 concluída.\n"
        self.plan.clear()
        self.plan["part10"] = {"args": ["verify_alpha.py", "--part", "10"], "keys": [*counts, "ui"]}
        self.replies = [(log, result())]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "INCOMPLETO")
        self.assertEqual(report["skip_totals"], {"OBRIGATORIA": 54, "OPCIONAL": 0})
        item, = report["parts"]["part10"]["attempts"]
        self.assertEqual(item["coverage_omitted"], ["coord_b", "coord_mutants", "coord_review", "ui"])
        self.assertEqual((item["ran"], item["skipped"]), (59, 54))
        counts["ui"] = (3, 1)
        expected = {key: dict(ran=n, skipped=s, fully_skipped=n == s) for key, (n, s) in counts.items()}
        self.assertEqual(item["suites"].keys(), expected.keys())
        for key, values in expected.items():
            self.assertEqual(len(item["suites"][key]["skips"]), values["skipped"])
            self.assertTrue(all(s["reason"] for s in item["suites"][key]["skips"]))
            line = f"    {key} ran={values['ran']} skipped={values['skipped']}"
            if values["fully_skipped"]:
                line += " [INTEIRAMENTE PULADA]"
            self.assertIn(line + " OBRIGATORIA", self.files["resumo.txt"].splitlines())

    def test_optional_receipt(self):
        variables = {"unreal_toolchain_containment": "LIA_TEST_UNREAL_CONTAINMENT_ROOT",
                     "windows_msvc_containment": "LIA_TEST_MSVC_CONTAINMENT_ROOT",
                     "unreal_pie": "LIA_TEST_UNREAL_ROOT", "unreal_package": "LIA_TEST_UNREAL_ROOT",
                     "unreal_mcp_live": "LIA_TEST_UNREAL_MCP_ROOT"}
        self.plan["part1"] = dict(JOB, keys=list(variables))
        body = "test_real (__main__.Motor.test_real) ... skipped 'sem ferramenta'\nRan 1 test in 1s\nOK (skipped=1)\n"
        log = "".join(f"{body}CHECK_RESULT {key} PASS\n" for key in variables) + "OK: parte 1/10 concluída.\n"
        self.replies = [(log, result())]
        report = self.cli()
        self.assertEqual(report["status"], "PASS")
        suites = report["parts"]["part1"]["attempts"][0]["suites"]
        self.assertEqual(report["skip_totals"], {"OBRIGATORIA": 0, "OPCIONAL": 5})
        for key, var in variables.items():
            self.assertEqual(suites[key]["requirement"], "OPCIONAL")
            skip, = suites[key]["skips"]
            self.assertEqual(skip["reason"], "sem ferramenta")
            self.assertIn(var, skip["enable"])
            self.assertIn(f"{key} ran=1 skipped=1 [INTEIRAMENTE PULADA] OPCIONAL", self.files["resumo.txt"])
            self.assertIn("OPCIONAL test_real (__main__.Motor.test_real) | sem ferramenta | " + skip["enable"],
                          self.files["resumo.txt"])
        self.replies = [(log.replace("unreal_pie PASS", "unreal_pie FAIL"), result(1))]
        self.assertEqual(self.cli()["status"], "FAIL")

    def test_new_suite_is_required(self):
        self.plan["part1"] = dict(JOB, keys=["unreal_nova"])
        log = "test_x (C.test_x) ... skipped 'opt-in'\n" + SKIPPED.replace("locks", "unreal_nova")
        self.replies = [(log, result())]
        self.assertEqual(self.cli()["status"], "INCOMPLETO")
        self.assertIn("OBRIGATORIA test_x (C.test_x) | opt-in", self.files["resumo.txt"])

    def test_coord_fixture_option(self):
        self.plan["part1"] = dict(JOB, keys=["coord_copy"])
        self.plan["kernel"] = {"args": ["tests/p05/test_kernel.py", "-v"]}
        self.replies = [(OK.replace("locks", "coord_copy"), result()), ("Ran 1 test in 1s\nOK\n", result())]
        gate.os.environ.update(ALETHE_QUEUE_PY=str(BASE / "queue.py"), COORD_QUEUE_SNAPSHOT="privado",
                               HUB_HIGIENE="privado", DESPACHO_ORIGINAL="privado")
        with patch.object(Path, "is_file", return_value=True), patch.object(Path, "is_dir", return_value=True):
            report = self.cli("--coord-fixtures", str(BASE / "copies"))
        self.assertEqual(report["status"], "PASS")
        opt = f"lia_coord_fixtures={BASE / 'copies'}"
        self.assertIn(opt, self.started[0][0])
        self.assertNotIn(opt, self.started[1][0])
        self.assertNotIn("privado", str(self.started))
        self.assertNotIn("privado", self.files["resumo.json"])

    def test_base_receipt(self):
        with patch.object(Path, "read_bytes", return_value=json.dumps(BASE_RECEIPT).encode()):
            report = self.cli("--base-receipt", str(BASE / "base.json"))
        self.assertEqual(report.get("base_receipt"), BASE_RECEIPT)
        self.assertEqual(report["status"], "PASS")
        self.assertIn(f"Python base 3.11.8 OK HEAD={HEAD} ran=115 skipped=3", self.files["resumo.txt"])
        self.assertIn(BASE_RECEIPT["log_sha256"], self.files["resumo.txt"])

    def test_base_cannot_cover_required(self):
        self.plan["part1"] = dict(JOB, keys=["coord_roles"])
        self.replies = [(SKIPPED.replace("locks", "coord_roles"), result())]
        with patch.object(Path, "read_bytes", return_value=json.dumps(BASE_RECEIPT).encode()):
            report = self.cli("--base-receipt", str(BASE / "base.json"))
        self.assertEqual(report["status"], "INCOMPLETO")
        self.assertEqual(report["parts"]["part1"]["attempts"][0]["coverage_omitted"], ["coord_roles"])

    def test_invalid_base_receipt(self):
        for change in (dict(head="c" * 40), dict(head=HEAD[:8]), dict(head=None),
                       dict(skipped=True), dict(skipped=116), dict(ran=0, skipped=0),
                       dict(log_sha256=""), dict(extra="privado")):
            data = json.dumps(dict(BASE_RECEIPT, **change)).encode()
            with self.subTest(change=change), patch.object(Path, "read_bytes", return_value=data):
                self.replies = [(OK, result())]
                self.started.clear()
                report = self.cli("--base-receipt", str(BASE / "base.json"))
                self.assertEqual(report["status"], "BLOCKED")
                self.assertNotIn("base_receipt", report)
                self.assertFalse(self.started)
                if "head" in change:
                    self.assertIn("SHA", report["reason"])

    def test_ambiguous_base_receipt(self):
        duplicate = '{"head":"' + "c" * 40 + '",' + json.dumps(BASE_RECEIPT)[1:]
        for raw in ("{}", "{", duplicate):
            with self.subTest(raw=raw), patch.object(Path, "read_bytes", return_value=raw.encode()):
                self.assertEqual(self.cli("--base-receipt", str(BASE / "base.json"))["status"], "BLOCKED")
                self.assertFalse(self.started)

    def test_complete_inventory(self):
        self.plan.update(self.official)
        self.replies.clear()
        total = sum("keys" in job for job in self.plan.values())
        for job in self.plan.values():
            if "keys" in job:
                log = "".join(("Ran 1 test in 1s\n\nOK\n" if key in gate.ALETHE_REQUIRED else "")
                              + f"CHECK_RESULT {key} PASS\n" for key in job["keys"])
                log += f"OK: parte {job['args'][-1]}/{total} concluída.\n"
            elif "red" in job:
                log = "".join(f"{pair} RED (recorte histórico)\n" for pair in job["red"])
            else:
                log = "Ran 1 test in 1s\nOK\n"
            self.replies.append((log, result()))
        report = self.cli()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(list(report["parts"]), list(self.official))
        self.assertEqual(len(self.started), len(self.official))
        for (argv, env, _), job in zip(self.started, self.official.values()):
            self.assertEqual(argv[argv.index(gate.BOOT) + 1:], job["args"])
            self.assertEqual(env["TEMP"], env["TMP"])

    def test_invalid_and_partial(self):
        report = self.cli("--part", "11")
        self.assertFalse(self.started)
        self.assertEqual(report["parts"]["part11"]["status"], gate.NOT_RUN)
        self.assertEqual(report["status"], "BLOCKED")
        self.plan["kernel"] = {"args": ["tests/p05/test_kernel.py", "-v"]}
        report = self.cli("--part", "1")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["parts"]["kernel"]["status"], gate.NOT_RUN)
        self.assertEqual(len(self.started), 1)

    def test_empty_temp(self):
        report = self.cli(temp="")
        self.assertEqual(report["classification"], gate.ENV)
        self.assertIn("TEMP", report["reason"])
        self.assertFalse(self.started)

    def test_dirty(self):
        self.git.return_value = dict(CLEAN, clean=False)
        report = self.cli()
        self.assertEqual(report["status"], "BLOCKED")
        self.assertFalse(report["before"]["clean"])
        self.assertFalse(self.started)

    def test_changed(self):
        for final in (dict(CLEAN, head="b" * 40), dict(CLEAN, clean=False)):
            self.replies = [(OK, result())]
            self.git.side_effect = [CLEAN, CLEAN, final]
            report = self.cli()
            self.assertEqual(report["after"], final)
            self.assertEqual(report["status"], "BLOCKED")

    def test_active(self):
        for key in IDLE:
            self.active.return_value = {**IDLE, key: 1}
            report = self.cli()
            self.assertEqual(report["preflight"][0]["active"][key], 1)
            self.assertEqual(report["status"], "BLOCKED")
            self.assertFalse(self.started)

    def test_retry(self):
        self.replies.insert(0, (B20, result(1)))
        report = self.cli("--retry", "--jobs", "4")
        self.assertEqual(report["status"], "PASS")
        row = report["parts"]["part1"]
        self.assertEqual(row["classification"], gate.ENV)
        self.assertEqual([r["rc"] for r in row["attempts"]], [1, 0])
        self.assertEqual([r["suites"]["locks"]["skipped"] for r in row["attempts"]], [0, 0])
        self.assertEqual(self.files["part1.txt"], B20)
        self.assertEqual(self.files["part1.retry.txt"], OK)
        self.assertEqual(self.started[0][0], self.started[1][0])
        self.assertNotEqual(self.started[0][1]["TEMP"], self.started[1][1]["TEMP"])
        self.assertEqual([(p["slots"], p["retry"]) for p in report["preflight"]], [(1, False), (1, True)])

    def test_no_retry_or_no_proof(self):
        self.replies = [(B20, result(1))]
        self.assertEqual(self.cli()["status"], "FAIL")
        self.assertEqual(len(self.started), 1)
        for log, expected in (("erro", gate.UNKNOWN), ("CHECK_RESULT locks FAIL", gate.PRODUCT)):
            self.replies = [(log, result(1)), (OK, result())]
            report = self.cli("--retry")
            self.assertEqual(report["parts"]["part1"]["classification"], expected)
            self.assertEqual(report["status"], "FAIL")

    def test_skips_and_retry(self):
        self.replies = [(B20, result(1)), (SKIPPED, result())]
        self.assertEqual(self.cli("--retry")["status"], "INCOMPLETO")
        self.replies = [(B20.replace("errors=1", "errors=1, skipped=1"), result(1)), (OK, result())]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["skip_totals"]["OBRIGATORIA"], 1)

    def test_repeat_is_product(self):
        self.replies = [(B20, result(1)), (B20, result(1))]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["parts"]["part1"]["classification"], gate.PRODUCT)
        self.assertEqual(len(self.started), 2)

    def test_retry_needs_same_clean_head(self):
        self.replies.insert(0, (B20, result(1)))
        self.git.side_effect = [CLEAN, CLEAN, dict(CLEAN, head="f" * 40), CLEAN]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(len(self.started), 1)

    def test_batches(self):
        self.plan.update({k: {"args": [v]} for k, v in list(gate.DIRECT.items())[:3]})
        self.replies.extend([("Ran 1 test in 1s\nOK\n", result()) for _ in range(3)])
        report = self.cli("--jobs", "2")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual([s["slots"] for s in report["preflight"]], [1, 2, 2])
        self.assertEqual([t for _, _, t in self.started], [1500, 900, 900, 900])
        self.assertEqual(len({env["TEMP"] for _, env, _ in self.started}), 4)

    def test_reduced_parallelism_and_isolated_retry(self):
        self.plan.clear()
        self.plan.update({k: {"args": [v]} for k, v in list(gate.DIRECT.items())[:3]})
        success = "Ran 1 test in 1s\nOK\n"
        self.replies = [("", dict(result(None), timeout="externo"))] + [(success, result()) for _ in range(3)]
        with patch.object(gate.resources, "sample", side_effect=lambda _: dict(HOST, ram_mib=6400)):
            report = self.cli("--jobs", "5", "--retry")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual([(p["slots"], p["retry"]) for p in report["preflight"]],
                         [(2, False), (1, True), (2, False)])
        self.assertEqual(self.started[0][0], self.started[2][0])

    def test_failed_supervision_blocks_without_retry(self):
        self.replies = [(OK, dict(result(), job={"job_active_processes": 1}))]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(len(self.started), 1)
        self.assertEqual(report["parts"]["part1"]["classification"], gate.UNKNOWN)

    def test_busy_on_retry(self):
        self.replies = [(B20, result(1))]
        self.active.side_effect = [IDLE, dict(IDLE, engine=1)]
        report = self.cli("--retry")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(len(self.started), 1)


class Mutants(unittest.TestCase):
    def test_each_function(self):
        # A mudança precisa produzir falha de asserção. Um erro da fixture não conta.
        cases = [
            ("literal", "or not values[0]", "", Rules.test_inventory),
            ("inventory", '"tests/p05/" + file', '"tests/p05/recovery.py"', Rules.test_inventory),
            ("external", "or any(", "or False and any(", Rules.test_external),
            ("base_receipt", 'data.get("head") != head', "False", Workflow.test_invalid_base_receipt),
            ("base_receipt", "object_pairs_hook=policy._unique", "object_pairs_hook=dict", Workflow.test_ambiguous_base_receipt),
            ("base_receipt", 'type(data["skipped"]) is not int', "False", Workflow.test_invalid_base_receipt),
            ("scratch", "probe.write_bytes(b\"ok\")", "raise PermissionError", Rules.test_temp_length_and_write),
            ("scratch", "    grant_user(folder)\n", "    pass\n", Rules.test_scratch_grants_owner_rights),
            ("grant_user", "(OI)(CI)F", "(OI)(CI)M", Rules.test_grant_user),
            ("grant_user", '"WINDIR", "SYSTEMDRIVE"', '"WINDIR", "SYSTEMDRIVE", "PRIVATE"', Rules.test_grant_user),
            ("exclusive", "== 183", "== 0", Rules.test_exclusive),
            ("environment", '"TEMP", "TMP"', '"TEMP", "TMP", "GEMINI_API_KEY"', Rules.test_environment),
            ("alethe_option", 'return ["--alethe-queue=" + queue]', 'return []', Rules.test_alethe_reaches_the_delivered_child),
            ("alethe_option", "and Path(queue).is_absolute() ", "", Rules.test_alethe_reaches_the_delivered_child),
            ("alethe_option", 'set(job.get("keys", ())) & set(ALETHE_REQUIRED) and ', "", Rules.test_alethe_reaches_the_delivered_child),
            ("covered", "int(runs[-1][0]) > 0", "True", Rules.test_alethe_skip_is_omitted_coverage),
            ("covered", "bool(runs) and", "not runs or", Rules.test_alethe_skip_is_omitted_coverage),
            ("covered", 'runs[-1][1].strip() == "OK"', "True", Rules.test_alethe_skip_is_omitted_coverage),
            ("covered", 'and not re.search(r"\\bskipped=\\d+", segment) ', "", Rules.test_alethe_skip_is_omitted_coverage),
            ("covered", "TRUNCATED not in segment", "True", Rules.test_alethe_skip_is_omitted_coverage),
            ("suite_counts", "skipped == ran", "skipped > 0", Workflow.test_suite_skips),
            ("suite_counts", "ran > 0 and ", "", Rules.test_skip_boundaries),
            ("suite_counts", "TRUNCATED not in segment", "True", Rules.test_skip_boundaries),
            ("classify", "start = found.end()", "start = 0", Workflow.test_suite_skips),
            ("environment", 'if not env.get("SYSTEMROOT"):', 'if False:', Rules.test_missing_systemroot),
            ("skip_details", "OPTIONAL_TESTS.get((key, method))", "None", Rules.test_mixed_opt_in),
            ("skip_details", "total + 1", "total", Rules.test_mixed_opt_in),
            ("skip_details", "reason=reason", 'reason="sem motivo"', Rules.test_individual_skips),
            ("classify", "if invalid:", "if False:", Rules.test_alethe_skip_is_omitted_coverage),
            ("classify", "key in ALETHE_REQUIRED and ", "", Rules.test_no_false_green),
            ("classify", "INCOMPLETE if omitted else None", "None", Workflow.test_new_suite_is_required),
            ("classify", 's["requirement"] == REQUIRED', "True", Workflow.test_optional_receipt),
            ("classify", 's["requirement"] == REQUIRED', 'counts["fully_skipped"]', Workflow.test_new_suite_is_required),
            ("query", "if result.returncode:", "if False:", Rules.test_git_and_processes),
            ("revision", "--untracked-files=all", "--untracked-files=no", Rules.test_git_and_processes),
            ("processes", "SELECT ProcessId FROM", "SELECT * FROM", Rules.test_git_and_processes),
            ("check_tools", 'not version.startswith("3.11.")', "False", Rules.test_tools),
            ("capacity", "// limits.ram_mib", "// 100", Rules.test_capacity),
            ("supervise", "require_eof=True", "require_eof=False", Rules.test_supervisor),
            ("supervise", "+ 2:", "+ 4:", Rules.test_supervisor),  # tick
            ("supervise", 'record["locks_end_s"] = round', 'record["locks_end_s"] = 1 + round',
             Rules.test_supervisor),  # stdout
            ("classify", ">= cpu_limit", ">= 90", Rules.test_evidence),
            ("classify", "if not omitted and (b20", "if (b20", Workflow.test_skips_and_retry),
            ("classify", '== job["keys"]', '!= []', Rules.test_no_false_green),
            ("decide", "in (None, ENV)", "in (None, ENV, UNKNOWN)", Workflow.test_no_retry_or_no_proof),
            ("decide", 'classification=PRODUCT', 'classification=ENV', Workflow.test_repeat_is_product),
            ("attempt", "options.part_timeout", "options.direct_timeout", Workflow.test_receipt),
            ("attempt", "if queue and options.coord_fixtures:", "if options.coord_fixtures:", Workflow.test_coord_fixture_option),
            ("checkpoint", 'state["head"] != report["before"]["head"]', 'False', Workflow.test_changed),
            ("preflight", 'info["git"] != report["before"]', 'False', Workflow.test_retry_needs_same_clean_head),
            ("preflight", 'any(info["active"].values())', 'False', Workflow.test_active),
            ("save", '"resumo.txt"', '"incompleto.txt"', Workflow.test_receipt),
            ("save", " [INTEIRAMENTE PULADA]", "", Workflow.test_suite_skips),
            ("save", 'if "enable" in skip', 'if False', Workflow.test_optional_receipt),
            ("save", 'report.get("base_receipt")', "None", Workflow.test_base_receipt),
            ("schedule", "if options.retry and not retry:", "if False:", Workflow.test_retry),
            ("run", 'elif NOT_RUN in states:', 'elif False:', Workflow.test_invalid_and_partial),
            ("run", 'elif INCOMPLETE in states', 'elif False', Workflow.test_new_suite_is_required),
            ("run", "if options.base_receipt is not None:", "if False:", Workflow.test_base_receipt),
            ("main", '"PASS": 0', '"PASS": 1', Workflow.test_receipt),
            ("main", 'INCOMPLETE: 3', 'INCOMPLETE: 0', Workflow.test_new_suite_is_required),
        ]
        actual = {name for name, fn in inspect.getmembers(gate, inspect.isfunction)
                  if fn.__module__ == gate.__name__}
        self.assertEqual({name for name, *_ in cases}, actual)
        for name, old, new, method in cases:
            with self.subTest(function=name, original=old):
                source = inspect.getsource(getattr(gate, name))
                self.assertEqual(source.count(old), 1)
                scope = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), vars(gate), scope)
                suite = Workflow if method.__qualname__.startswith("Workflow.") else Rules
                with patch.object(gate, name, scope[name]):
                    outcome = suite(method.__name__).run()
                self.assertFalse(outcome.errors, outcome.errors)
                self.assertTrue(outcome.failures, "mutante sobreviveu")


if __name__ == "__main__":
    unittest.main()
