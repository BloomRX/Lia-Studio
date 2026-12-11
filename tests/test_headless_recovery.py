"""Recovery with real Git worktrees and a controlled Unreal adapter."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import agent_budget, agent_runtime as ar, engine_process, headless, local_server, planning, project_source, resource_admission, unreal_adapter, unreal_preflight, worker_engine
from app.lia.storage import Storage, StorageError
from test_agent_runtime import FakeProcess


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = root / "fixture"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q")
        (self.repo / "Fixture.uproject").write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        (self.repo / "Original.txt").write_text("entrega de teste\n", encoding="utf-8")
        self.base = self.commit(self.repo, "base")
        self.store = Storage(root / "studio")
        self.pid = project_source.link(self.store, {"path": str(self.repo)})["project_id"]
        self.mid = planning.create_module(self.store, self.pid, {"name": "M"})["id"]
        self.tid = planning.create_task(self.store, self.pid, self.mid, {"name": "T"})["id"]
        exe = root / "codex.exe"
        exe.touch()
        args = {"executable": str(exe), "max_budget_usd": 0.5, "timeout_s": 60, "billing": "local_model", "model": ""}
        self.config = ar.save_config(self.store, self.pid, {"enabled": True, "agents": {"codex": args},
                                     "edit_roots": [str(self.repo)], "read_roots": [], "confirm": True})
        local_server.enroll_owner(self.store.projects_dir)
        self.rid = "a" * 12
        self.branch = ar.BRANCH.format(self.rid)
        self.wt = self.store.project_path(self.pid) / "agent_worktrees" / self.rid

    def git(self, cwd, *args):
        cp = ar._git(cwd, *args)
        self.assertEqual(cp.returncode, 0, cp.stderr.decode("utf-8", errors="replace"))
        return cp.stdout.decode("utf-8").strip()

    def commit(self, cwd, message):
        self.git(cwd, "add", "-A")
        self.git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
        return self.git(cwd, "rev-parse", "HEAD")

    def make_run(self, paths=None, authority=None, *, contained_account=None):
        self.wt.parent.mkdir()
        self.git(self.repo, "worktree", "add", "-b", self.branch, str(self.wt), self.base)
        record = {"id": self.rid, "agent": "codex", "mode": "edit", "module_id": self.mid, "task_id": self.tid,
                  "workspace": str(self.repo), "cwd": str(self.wt), "branch": self.branch, "resume_of": "",
                  "prompt_sha256": "7" * 64, "state": "running", "review": None, "started_at": "fixture",
                  "finished_at": None, "result": None}
        if paths:
            policy = {"estimated_prompt_tokens": 1, "tier": "T0", "effort": "", "budget": {},
                      "write_paths": paths, "base_commit": self.base}
            if authority:
                policy.update(authority_id=authority, engine_actions=["build"])
            if contained_account:
                record.update(transport="app_server", account=contained_account, model="", effort="")
                policy.update(unreal_contained=True, engine_actions=["build", "test"],
                              dynamic_tools=[{"name": "lia_unreal_test"}])
            record["execution_policy"] = policy
        ar.validate_entries([record])
        self.store.write_history(self.pid, ar.NAME, [record])

    def finish(self, state, result):
        ar._finish_run(self.store, self.pid, self.rid, state, result, worktree=self.wt)

    def approve(self, action, **details):
        request, status = headless.request_approval(self.store, self.pid, {"action": action, "run_id": self.rid, **details})
        self.assertEqual(status, 201)
        return headless.decide_approval(self.store, self.pid, request["id"], {"decision": "approve"})["id"]

    def grant(self, paths, *, actions=("build",), accounts=()):
        authority, _ = headless.grant_development(self.store, self.pid, {"action": "development_scope",
            "revision": self.config["revision"], "scope": {"agents": ["codex"], "account_ids": list(accounts),
            "write_roots": paths, "engine_actions": list(actions)}})
        return authority["id"]

    def prepare_contained_partial(self):
        account = {"id": "1" * 32, "profile": "2" * 32, "identity": "3" * 64, "name": "fixture"}
        grant = self.grant(["Edit.txt"], actions=("build", "test"), accounts=[account["id"]])
        self.make_run(["Edit.txt"], grant, contained_account=account)
        (self.wt / "Edit.txt").write_text("partial", encoding="utf-8")
        self.finish("failed", {"code": "interrupted", "verified_result": False})
        self.store = Storage(self.store.projects_dir)
        return grant

    def test_partial_contained_delivery_uses_preserved_build_and_rechecks_revocation(self):
        grant = self.prepare_contained_partial()
        before = ar.get_run(self.store, self.pid, self.rid)
        base = self.store.project_path(self.pid) / "unreal_worker" / "generation"
        tree = self.git(self.wt, "write-tree")
        snapshot = unreal_adapter.worker_snapshot(base, self.rid, tree)
        snapshot.mkdir(parents=True)
        descriptor = snapshot / "Fixture.uproject"
        descriptor.write_bytes((self.repo / "Fixture.uproject").read_bytes())
        build_id = "b"*12
        proof = {"git_tree": tree, "evidence": {"build": build_id}, "missing": ["test"]}
        build = {"uproject": str(descriptor), "result": {"source_provenance": {
            "engine_root": str(base / "ue"), "start": {"git": {"commit": self.base}}}}}
        data = {"action": "test", "confirm": True, "test_filter": "Fixture.Play"}
        plugins = {Path("Engine/Plugins/Runtime/Fixture/Fixture.uplugin"): "a" * 64}
        with (patch.object(worker_engine, "final_evidence", return_value=proof),
              patch.object(unreal_adapter, "get_run", return_value=build),
              patch.object(worker_engine, "discover_prepared_inputs") as inputs,
              patch.object(worker_engine.unreal_worker_inputs, "resolve_plugins", return_value=plugins),
              patch.object(worker_engine, "_clean_snapshot") as clean,
              patch.object(unreal_adapter, "run") as adapter):
            def start(*args, **options):
                options["authorize_launch"]()
                return {"id": "c"*12}
            adapter.side_effect = start
            with self.assertRaisesRegex(StorageError, "build Editor"):
                headless.validate_edit(self.store, self.pid, self.rid, {**data, "build_run_id": "d"*12})
            adapter.assert_not_called()
            inputs.assert_not_called()
            checked = headless.validate_edit(self.store, self.pid, self.rid, data)
            self.assertEqual((checked["agent_run_id"], checked["build_run_id"], checked["reused"]), (self.rid, build_id, False))
            call = adapter.call_args
            self.assertEqual(call.args[2]["uproject"], str(descriptor))
            self.assertEqual(call.kwargs["prepared_root"], base)
            self.assertEqual(call.kwargs["technical_approval"], grant)
            self.assertEqual(inputs.return_value.verified_existing_installation.call_args.kwargs["plugins"], plugins)
            clean.assert_called_once_with(snapshot, self.base)
            adapter.reset_mock()
            def revoke(project_dir, generation, is_cancelled, *, plugins):
                self.assertEqual((project_dir, generation), (self.store.project_path(self.pid), base))
                headless.decide_approval(self.store, self.pid, grant, {"decision": "revoke"})
                self.assertTrue(is_cancelled())
                raise StorageError("autorização revogada")
            inputs.return_value.verified_existing_installation.side_effect = revoke
            with self.assertRaisesRegex(StorageError, "revogada"):
                headless.validate_edit(self.store, self.pid, self.rid, data)
            adapter.assert_not_called()
        after = ar.get_run(self.store, self.pid, self.rid)
        self.assertEqual((after["state"], after["result"], after["review"]), ("failed", before["result"], "pending"))

    def test_reviewed_build_uses_committed_snapshot_and_refuses_unregistered_existing_worktree(self):
        (self.repo / "Fixture.uproject").write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.9",
                                                             "DisableEnginePluginsByDefault": True}))
        self.base = self.commit(self.repo, "fixture contida")
        grant = self.prepare_contained_partial()
        body = {"action": "build", "target": "FixtureEditor", "confirm": True}
        root = self.store.project_path(self.pid) / "unreal_worker" / "generation"
        (root / "work").mkdir(parents=True)
        with (patch.object(worker_engine, "discover_prepared_inputs") as discover,
              patch.object(resource_admission, "check"),
              patch.object(unreal_adapter, "run") as adapter):
            inputs = discover.return_value
            def prepare(*args, **kwargs):
                kwargs["confirm_ready"]()
                return root
            inputs.prepare.side_effect = prepare
            inputs.installation.return_value = {"verified": True, "version": "5.9.0", "label": "5.9",
                                                "changelist": 123, "root": str(root / "ue")}
            def start(*args, **kwargs):
                kwargs["authorize_launch"]()
                return {"id": "b" * 12}
            adapter.side_effect = start
            with self.assertRaisesRegex(StorageError, "AppContainer"):
                ar.verify_with_unreal(self.store, self.pid, self.rid, body, technical_approval=grant)
            adapter.assert_not_called()
            outcome = headless.validate_edit(self.store, self.pid, self.rid, body)
            self.assertFalse(outcome["reused"])
            self.assertEqual(outcome["unreal_run_id"], "b" * 12)
            tree = self.git(self.wt, "write-tree")
            snapshot = unreal_adapter.worker_snapshot(root, self.rid, tree)
            self.assertEqual((snapshot / "Edit.txt").read_text(), "partial")
            self.assertEqual(adapter.call_args.kwargs["approved_worktree"], snapshot)
            self.assertEqual(adapter.call_args.kwargs["prepared_root"], root)
            self.assertEqual(adapter.call_args.kwargs["technical_approval"], grant)
            self.assertIs(adapter.call_args.kwargs["prepared_build"], inputs.build.return_value)
            adapter.reset_mock()
            with self.assertRaisesRegex(StorageError, "registrada"):
                headless.validate_edit(self.store, self.pid, self.rid, body)
            adapter.assert_not_called()

    def test_legacy_interrupted_rename_reconciles_only_with_exact_approval_after_restart(self):
        self.make_run()
        (self.wt / "Original.txt").rename(self.wt / "Renamed.txt")
        self.store = Storage(self.store.projects_dir)
        self.assertEqual(ar.reconcile(self.store, self.pid), [self.rid])
        original = ar.get_run(self.store, self.pid, self.rid)
        self.assertEqual((original["state"], original["result"]["code"]), ("failed", "interrupted"))
        self.assertEqual(original["delivery_status"], "partial")
        self.assertNotIn("execution_policy", original)

        # Renames in old records may display only the destination. The original
        # path must also have disappeared before the delivery is integrated.
        (self.repo / "Renamed.txt").write_bytes((self.wt / "Renamed.txt").read_bytes())
        incomplete = self.commit(self.repo, "destino sem remover a origem")
        with self.assertRaisesRegex(StorageError, "conteúdo .* diverge"):
            self.approve("reconcile_delivery", commit=incomplete)
        (self.repo / "Original.txt").unlink()
        integrated = self.commit(self.repo, "integração completa")
        with self.assertRaises(headless.Blocked):
            headless.reconcile_edit(self.store, self.pid, self.rid, {"commit": integrated})
        approval = self.approve("reconcile_delivery", commit=integrated)
        with self.assertRaisesRegex(StorageError, "outro commit"):
            headless.reconcile_edit(self.store, self.pid, self.rid, {"commit": incomplete, "approval_id": approval})
        with self.assertRaises(headless.Blocked):
            headless.validate_edit(self.store, self.pid, self.rid, {"approval_id": approval, "action": "build", "confirm": True})

        result = headless.reconcile_edit(self.store, self.pid, self.rid, {"commit": integrated, "approval_id": approval})
        after = ar.get_run(Storage(self.store.projects_dir), self.pid, self.rid)
        self.assertEqual(after["integration"], result)
        self.assertEqual(result["commit"], integrated)
        self.assertEqual(after["state"], original["state"])
        self.assertEqual(after["review"], original["review"])
        self.assertEqual(after["result"], original["result"])
        self.assertEqual(after["delivery_status"], "integrated")
        self.assertNotIn("delivery_status", self.store.read_structured(self.pid, ar.NAME)[0])
        self.assertNotIn("execution_policy", after)
        self.assertNotIn("technical_review", after)
        self.assertEqual(self.git(self.wt, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), integrated)

    def test_scoped_failure_validates_under_standing_authority_but_accepts_only_with_individual_approval(self):
        authority = self.grant(["Edit.txt"])
        self.make_run(paths=["Edit.txt"], authority=authority)
        (self.wt / "Edit.txt").write_text("checkpoint aproveitável\n", encoding="utf-8")
        self.finish("failed", {"code": "exit_error", "verified_result": False})
        build = {"action": "build", "target": "FixtureEditor", "confirm": True}
        with (patch.object(unreal_preflight, "check"),
              patch.object(unreal_adapter, "run", return_value={"id": "b" * 12}) as adapter):
            result = headless.validate_edit(self.store, self.pid, self.rid, build)
            self.assertEqual(result["unreal_run_id"], "b" * 12)
            self.assertEqual(adapter.call_args.kwargs["technical_approval"], authority)
            with self.assertRaises(headless.Blocked):
                headless.validate_edit(self.store, self.pid, self.rid, {"action": "test", "confirm": True})
        before = ar.get_run(self.store, self.pid, self.rid)
        self.assertEqual(before["state"], "failed")
        self.assertNotIn("technical_review", before)
        acceptance = {"decision": "accept", "confirm": True}
        with self.assertRaisesRegex(StorageError, "edição finalizada"):
            headless.review_edit(self.store, self.pid, self.rid, acceptance)
        approval = self.approve("technical_review")
        review = headless.review_edit(self.store, self.pid, self.rid, {**acceptance, "approval_id": approval})
        self.assertEqual(review["technical_review"]["state"], "accepted")
        after = ar.get_run(self.store, self.pid, self.rid)
        self.assertEqual((after["state"], after["delivery_status"]), ("failed", "technical_accepted"))
        self.assertFalse((self.repo / "Edit.txt").exists())

    def test_legacy_accepted_commit_reconciles_without_current_edit_permission(self):
        self.make_run()
        (self.wt / "Edit.txt").write_text("edição do operador\n", encoding="utf-8")
        self.finish("completed", {"code": "ok"})
        ar.review(self.store, self.pid, self.rid, {"decision": "accept", "confirm": True})
        worktree_head = self.git(self.wt, "rev-parse", "HEAD")
        (self.repo / "Edit.txt").write_bytes((self.wt / "Edit.txt").read_bytes())
        commit = self.commit(self.repo, "integração")
        ar.save_config(self.store, self.pid, {"enabled": False, "agents": {}, "edit_roots": [], "read_roots": [],
                                            "confirm": True})

        approval = self.approve("reconcile_delivery", commit=commit)
        headless.reconcile_edit(self.store, self.pid, self.rid, {"commit": commit, "approval_id": approval})
        run = ar.get_run(self.store, self.pid, self.rid)
        self.assertEqual(run["review"], "accepted")
        self.assertEqual(run["integration"]["commit"], commit)
        self.assertNotIn("execution_policy", run)
        self.assertNotIn("technical_review", run)
        self.assertEqual(self.git(self.wt, "rev-parse", "HEAD"), worktree_head)
        self.assertFalse(ar._load_config(self.store, self.pid)["enabled"])

    def test_individual_approval_validates_cancelled_checkpoint_and_rejects_changed_index(self):
        self.make_run(paths=["Edit.txt"])
        edited = self.wt / "Edit.txt"
        edited.write_text("edição preservada\n", encoding="utf-8")
        self.finish("cancelled", {"code": "cancelled"})
        build = {"action": "build", "confirm": True}
        with self.assertRaises(headless.Blocked):
            headless.validate_edit(self.store, self.pid, self.rid, build)
        approval = self.approve("technical_review")
        with (patch.object(unreal_preflight, "check"),
              patch.object(unreal_adapter, "run", return_value={"id": "b" * 12}) as adapter):
            headless.validate_edit(self.store, self.pid, self.rid, {**build, "approval_id": approval})
            self.assertEqual(adapter.call_args.kwargs["approved_worktree"], self.wt)
            edited.write_text("conteúdo alterado após a autorização\n", encoding="utf-8")
            self.git(self.wt, "add", "-A")
            with self.assertRaisesRegex(StorageError, "mudou"):
                headless.validate_edit(self.store, self.pid, self.rid, {**build, "approval_id": approval})
            self.assertEqual(adapter.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime requires Windows")
    def test_scope_extension_resumes_checkpoint_under_the_same_grant(self):
        authority = self.grant(["Edit.txt", "Dependency.txt"])
        self.make_run(paths=["Edit.txt"], authority=authority)
        (self.wt / "Edit.txt").write_text("edição pronta\n", encoding="utf-8")
        self.finish("failed", {"code": "exit_error", "session_id": "fixture-session"})
        original = ar.get_run(self.store, self.pid, self.rid)
        with self.assertRaises(headless.Blocked):
            headless.resume(self.store, self.pid, self.rid,
                            {"instruction": "Corrigir dependência", "add_write_paths": ["Outside.txt"]})
        raw = {"agent": "codex", "mode": "edit", "prompt": "Correção", "module_id": self.mid, "task_id": self.tid,
               "workspace": str(self.repo), "revision": self.config["revision"], "resume_of": self.rid,
               "write_paths": ["Edit.txt", "Dependency.txt"], "confirm": True}
        with self.assertRaisesRegex(StorageError, "escopo de edição original"):
            ar.run(self.store, self.pid, raw)

        def launch(argv, cwd, env):
            self.assertEqual(cwd, self.wt)
            self.assertIn("fixture-session", argv)
            self.assertIn("Dependency.txt", argv[-1])
            return FakeProcess(stdout="", on_run=lambda: (cwd / "Dependency.txt").write_text("dependência\n", encoding="utf-8"))

        with (patch.object(ar, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 8 * 1024**3, 5)),
              patch.object(engine_process, "start", side_effect=launch) as start):
            new = headless.resume(self.store, self.pid, self.rid,
                                  {"instruction": "Corrigir dependência", "add_write_paths": ["Dependency.txt"]})
            for _ in range(100):
                successor = ar.get_run(self.store, self.pid, new["run_id"])
                if successor["finished_at"]:
                    break
                time.sleep(0.05)
            start.assert_called_once()
        self.assertEqual(successor["state"], "completed", successor["result"])
        self.assertEqual(successor["resume_of"], self.rid)
        self.assertEqual(successor["execution_policy"]["write_paths"], ["Edit.txt", "Dependency.txt"])
        self.assertEqual(successor["execution_policy"]["authority_id"], authority)
        self.assertEqual(successor["execution_policy"]["base_commit"], self.base)
        self.assertEqual(set(successor["result"]["diff"]["files"]), {"Edit.txt", "Dependency.txt"})
        self.assertEqual(ar.get_run(self.store, self.pid, self.rid), original)
        self.assertEqual(len(self.store.read_structured(self.pid, headless.APPROVALS)), 1)

    def test_scope_extension_cannot_retroactively_cover_an_old_violation(self):
        authority = self.grant(["Edit.txt", "Dependency.txt"])
        self.make_run(paths=["Edit.txt"], authority=authority)
        (self.wt / "Dependency.txt").write_text("edição fora dos caminhos da execução anterior", encoding="utf-8")
        self.finish("failed", {"code": "exit_error", "session_id": "fixture-session"})
        with self.assertRaisesRegex(StorageError, "saiu do escopo"):
            headless.resume(self.store, self.pid, self.rid,
                            {"instruction": "Corrigir dependência", "add_write_paths": ["Dependency.txt"]})
        self.assertEqual(len(ar.list_runs(self.store, self.pid)), 1)

    @unittest.skipUnless(os.name == "nt", "Agent Runtime requires Windows")
    def test_interrupted_checkpoint_reopens_in_new_provider_session_with_same_task_budget(self):
        request = {"id": "fixture-checkpoint", "sha256": "8" * 64, "budget": {"maxCalls": 2}}
        self.tid = planning.create_task(self.store, self.pid, self.mid, {"name": "Checkpoint"}, request=request)["id"]
        authority = self.grant(["Edit.txt"])
        self.make_run(paths=["Edit.txt"], authority=authority)
        (self.wt / "Edit.txt").write_text("edição anterior\n", encoding="utf-8")
        self.store = Storage(self.store.projects_dir)
        self.assertEqual(ar.reconcile(self.store, self.pid), [self.rid])
        original = ar.get_run(self.store, self.pid, self.rid)
        with self.assertRaises(headless.Blocked) as ordinary:
            headless.resume(self.store, self.pid, self.rid, {"instruction": "Concluir edição"})
        self.assertEqual(ordinary.exception.code, "session_unavailable")

        stream = "\n".join(json.dumps(event) for event in [
            {"type": "thread.started", "thread_id": "fixture-new-session"},
            {"type": "turn.started"},
            {"type": "turn.completed", "usage": {"input_tokens": 20, "cached_input_tokens": 5, "output_tokens": 7}},
        ])

        def launch(argv, cwd, env):
            self.assertEqual(cwd, self.wt)
            self.assertNotIn("resume", argv)
            self.assertIn("checkpoint preservado", argv[-1])
            return FakeProcess(stdout=stream,
                               on_run=lambda: (cwd / "Edit.txt").write_text("edição concluída\n", encoding="utf-8"))

        body = {"instruction": "Concluir edição", "new_session": True}
        with (patch.object(ar, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(16 * 1024**3, 8 * 1024**3, 5)),
              patch.object(engine_process, "start", side_effect=launch) as start):
            new = headless.resume(self.store, self.pid, self.rid, body)
            for _ in range(100):
                successor = ar.get_run(self.store, self.pid, new["run_id"])
                if successor["finished_at"]:
                    break
                time.sleep(.05)
            with self.assertRaises(headless.Blocked) as out_of_budget:
                headless.resume(self.store, self.pid, successor["id"], body)
            self.assertEqual(out_of_budget.exception.code, "agent_budget_calls")
            start.assert_called_once()
        self.assertEqual(successor["state"], "completed", successor["result"])
        self.assertEqual(successor["branch"], self.branch)
        self.assertEqual(successor["resume_of"], self.rid)
        self.assertEqual(successor["task_id"], self.tid)
        self.assertEqual(successor["result"]["session_id"], "fixture-new-session")
        self.assertEqual(successor["execution_policy"]["session_strategy"], "checkpoint_new_session")
        self.assertEqual(successor["execution_policy"]["budget"], {"maxCalls": 2})
        self.assertEqual(ar.get_run(self.store, self.pid, self.rid), original)
        spent = agent_budget.totals(ar._load(self.store, self.pid))
        self.assertEqual((spent["calls"], spent["reported_tokens"], spent["reported_complete"]), (2, 22, False))


if __name__ == "__main__":
    unittest.main()
