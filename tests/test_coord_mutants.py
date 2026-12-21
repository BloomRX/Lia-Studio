"""Regressões deliberadas só na memória. Cada uma precisa quebrar a asserção correspondente."""
import inspect
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from app.lia.coord import alethe, history, ledger, planning, policy, resources
from tests import test_coord as unit
from tests import test_coord_alethe as harness


class Mutants(unittest.TestCase):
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
