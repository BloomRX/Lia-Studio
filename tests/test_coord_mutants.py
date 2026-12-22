"""Regressões deliberadas só na memória. Cada uma precisa quebrar a asserção correspondente."""
import inspect
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from app.lia.coord import alethe, dispatcher, history, ledger, legacy, planning, policy, processes, resources, telemetry
from tests import test_coord as unit
from tests import test_coord_alethe as harness
from tests import test_coord_b as phase
from tests import test_coord_copy as snapshot


class Mutants(unittest.TestCase):
    @unittest.skipUnless(harness.SCRIPT and os.name == "nt", "harness Windows opt-in")
    def test_phase_b_mutants(self):
        self.enterContext(patch.object(phase.PhaseB, "api", alethe.load(Path(harness.SCRIPT)), create=True))
        exchange = "shadow_activation_rollback_and_reconciliation"
        guard = "guard_disallows_live_legacy_missing_lease_and_changed_xml"
        cache = "cache_generated_bound_expired_and_manual_rejected"
        idle = "baseline_after_digest_and_idle"
        watch = "legacy_watch_does_not_consume_or_dispatch"
        cases = [
            (telemetry, "official", "if reached or extra:", "if reached:", cache),
            (telemetry, "generate", "starts.get(attempt)", "at", "receipt_uses_dispatch_bound_and_never_renews"),
            (telemetry, "attach", "now < expiry", "False", cache),
            (dispatcher, "inspect_tasks", '"-NoProfile"', '"-Interactive"', exchange),
            (dispatcher, "definition", '"admit"', '"tick"', exchange),
            (dispatcher, "verify", 'or root.findtext("Triggers/*/Repetition/Interval") != "PT5M"',
             'or False', guard),
            (dispatcher, "authority", 'old["instances"] != 0', "False", exchange),
            (dispatcher, "guard", 'raise PermissionError("sem lease de despacho")', "return", guard),
            (dispatcher, "shadow", 'actual != prior["expected"]', "False",
             "shadow_divergence_and_no_fake_empty_proof"),
            (dispatcher, "change", '"/Disable"', '"/Enable"', exchange),
            (dispatcher, "register", '"/XML", str(temp)', '"/XML", str(temp), "/F"', exchange),
            (dispatcher, "switch", 'prior["cycles"] < cycles', "False", exchange),
            (alethe, "execute", 'reconcile_only=command == "tick"', "reconcile_only=False", exchange),
            (alethe, "execute", '("falha", "bloqueio_humano")', '("falha",)',
             "first_baseline_marks_only_old_failures_and_blocks"),
            (planning, "local_gate", 'argv[1] == "-B"', "True",
             "legacy_gate_requires_pinned_digest_and_script"),
            (history, "digest", 'and not projection["dispatch"]', "and False", idle),
            (ledger, "compare", 'final["idle_seconds"] - baseline["idle_seconds"]', "0", idle),
            (legacy, "poll", 'if item.get("id") in ids', "if True", watch),
            (legacy, "watch", 'return 2\n    api =', 'return 0\n    api =', watch),
        ]
        if os.environ.get("DESPACHO_ORIGINAL"):
            cases.append((legacy, "add", "tid, cwd, mode, effort, cost, brief, deps)",
                          "tid, cwd, 'read-only', effort, cost, brief, deps)", "registration_conflict_and_budget"))
            # Corromper só o plano descartável após o cadastro, sem alterar o adaptador fixado.
            cases.append((legacy, "add", "return module.add(tid, cwd, mode, effort, cost, brief, deps)",
                          """module.add(tid, cwd, mode, effort, cost, brief, deps)
    import json
    path = directory / tid / "plan.json"
    plan = json.loads(path.read_text(encoding="utf-8"))
    plan["budget"]["maxCalls"] = 2
    path.write_text(json.dumps(plan), encoding="utf-8")""", "registration_conflict_and_budget"))
        for module, function, original, replacement, name in cases:
            with self.subTest(function=function):
                self.check(module, function, original, replacement, phase.PhaseB("test_" + name))
        collector = phase.collector()
        with patch.object(phase, "collector", return_value=collector):
            self.check(collector, "publicar", 'response.get("result")', 'None',
                       phase.PhaseB("test_collector_projects_rpc_and_discards_extra_fields"))

    @unittest.skipUnless(snapshot.HUB and harness.SCRIPT, "patch Hub em fixture")
    def test_patch_mutants(self):
        # Compilar apenas o arquivo novo da proposta no TEMP. O teste de
        # integração aplica o diff completo contra uma cópia da revisão fixada.
        import importlib.util
        import tempfile
        from types import MethodType
        proposal = snapshot.ROOT / "docs/propostas/higiene-leases.patch"
        part = proposal.read_text(encoding="utf-8").split("@@ -0,0 +1,")[1]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.py"
            path.write_text("\n".join(row[1:] for row in part.splitlines()[1:]), encoding="utf-8")
            spec = importlib.util.spec_from_file_location("protect_fixture", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for name, old in [("em_uso", 'dados.get("plan_lease") is not None'),
                              ("proteger", "if em_uso(fila, dados, candidato):")]:
                case = snapshot.CopyTest("test_patch_against_hub_copy")
                case.test_patch_against_hub_copy = MethodType(lambda t: t.exercise_patch(module), case)
                self.check(module, name, old, "False" if name == "em_uso" else "if False:", case)

    def check(self, module, function, original, replacement, case):
        source = inspect.getsource(getattr(module, function))
        self.assertEqual(source.count(original), 1, original)
        namespace = {}
        exec(compile(source.replace(original, replacement), "<mutante>", "exec"), vars(module), namespace)
        with patch.object(module, function, namespace[function]):
            result = case.run()
        self.assertFalse(result.errors, result.errors)
        self.assertTrue(result.failures, f"mutante sobreviveu em {function}: {original}")

    def test_pure_mutants(self):
        cases = [
            (alethe, "is_worker", "bool(os.environ.get(WORKER_ENV))", "False",
             unit.HostTest("test_worker_environment")),
            (planning, "graph", 'task.get("manual_block") is not False',
             'any(t.get("manual_block") for t in tasks.values())',
             unit.GraphTest("test_block_only_propagates_to_descendants")),
            (planning, "graph", 'tasks[d]["state"] != "succeeded"', 'True',
             unit.GraphTest("test_block_only_propagates_to_descendants")),
            (planning, "graph", 'task.get("authorized") is not True', 'not task.get("authorized")',
             unit.GraphTest("test_no_truthy_authorization_no_blind_restart")),
            (resources, "decision", "margin < 0", "False",
             unit.HostTest("test_limits_and_in_flight_reservations")),
            (history, "digest", "known = set(previous)", "known = set()",
             unit.GraphTest("test_digest_stable_diff_only_and_recurrence")),
            (history, "summarize", "if coverage else None", "if coverage else 0",
             unit.GraphTest("test_history_partial_unknown_zero_and_no_raw_fields")),
            (policy, "quota", "window = profile.get(name)",
             "window = profile.get(name) or profile.get('week') or profile.get('5h')",
             unit.HostTest("test_stale_future_partial_and_reset_samples_unknown")),
        ]
        for args in cases:
            with self.subTest(function=args[1], mutation=args[2]):
                self.check(*args)

    def test_abandonment_mutants(self):
        for old, new, test in [
            ('row["owner"] != "coordenacao"', 'row["owner"] == "sistema"', "never_user_or_system"),
            ('row["owner"] != "coordenacao"', 'row["owner"] == "usuario"', "never_user_or_system"),
            ('if row["leases"]:', "if False:", "combined_evidence"),
            ('row["parent_dead"] or row["completed"]', 'True', "combined_evidence"),
            ('row["parent_dead"] or row["completed"]', 'row["parent_dead"]', "combined_evidence"),
            ('not row["no_progress"]', 'False', "combined_evidence"),
            ('min(row["cpu_samples"])', 'max(row["cpu_samples"])', "combined_evidence"),
            ('sustained or row["age_seconds"]', 'sustained and row["age_seconds"]', "combined_evidence"),
            ('row["age_seconds"] >', 'row["age_seconds"] >=', "combined_evidence")
        ]:
            with self.subTest(mutation=new):
                self.check(processes, "verdict", old, new, unit.ProcessTest("test_" + test))

    @unittest.skipUnless(harness.SCRIPT and os.name == "nt", "harness Windows opt-in")
    def test_queue_mutants(self):
        self.enterContext(patch.object(harness.AletheTest, "api",
                                        alethe.load(Path(harness.SCRIPT)), create=True))

        def test(name):
            return harness.AletheTest("test_" + name)

        cases = [
            (planning, "graph", "elif key(name, rules) in owners:", "elif False:",
             test("restart_after_dispatch_before_ledger_preserves_exit_and_key")),
            (policy, "select", 'profile.get("revoked", False) is not False', "False",
             test("profiles_cache_revocation_reserve_and_billing")),
            (policy, "select", 'label in policy.get("deny", [])', "False",
             test("profiles_cache_revocation_reserve_and_billing")),
            (alethe, "_tick", "current = policy.read_policy(path)", "current = config",
             test("revoke_after_checkout_check_before_launch")),
            (ledger, "record", 'idle != prior.get("idle")', "True",
             test("idle_once_elapsed_then_resource_recovery")),
            (alethe, "_tick", "waiting = dict(projection", "api.detach()\n    waiting = dict(projection",
             test("idle_once_elapsed_then_resource_recovery")),
            (history, "markdown", "def show(value):", "from .. import agent_runtime\n    agent_runtime.run()\n    def show(value):",
             test("restart_after_dispatch_before_ledger_preserves_exit_and_key")),
        ]
        for args in cases:
            with self.subTest(function=args[1], mutation=args[2]):
                self.check(*args)


if __name__ == "__main__":
    unittest.main()
