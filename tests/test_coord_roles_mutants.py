"""Cada função nova recebe uma regressão pontual em memória, com asserção observável."""
import inspect
from textwrap import dedent
import unittest
from unittest.mock import patch

from app.lia import coordination_profiles as profiles
from app.lia.coord import __main__ as cli, accounts, planning, telemetry
from tests import test_coord_roles as cases


class Mutants(unittest.TestCase):
    def check(self, fixture, module, name, old, new, test):
        function = getattr(module, name)
        original = dedent(inspect.getsource(function))
        self.assertEqual(original.count(old), 1, name)
        namespace = {}
        exec(compile(original.replace(old, new), "<mutante>", "exec"), function.__globals__, namespace)
        with patch.object(module, name, namespace[name]):
            result = fixture("test_" + test).run()
        self.assertFalse(result.errors, result.errors)
        self.assertTrue(result.failures, "sobreviveu: " + name)

    def test_roles(self):
        mutations = [
            (profiles, "digest", "sort_keys=True", "sort_keys=False", "contract"),
            (profiles, "validate", "or aid in seen", "", "capability_and_revision"),
            (profiles, "binding", "stamp, models])", "None, models])", "extra_expiration_and_stamp"),
            (profiles, "remember_catalog", 'status.get("extra_credits_reported") is not False', "False",
             "extra_expiration_and_stamp"),
            (profiles, "observation", '10080: "week"', '1440: "week"', "observation"),
            (profiles, "account", 'not row["enabled"]', "False", "revoke_and_identity"),
            (profiles, "account", "CLAUDE.items()", "CLAUDE.items() if m in CLAUDE_ALIASES", "claude_catalog"),
            (profiles, "defaults", '"coordinator": external', '"coordinator": choices[0]', "defaults"),
            (profiles, "export", "now, ttl, clis", "now, 9999, clis", "extra_expiration_and_stamp"),
            (profiles, "_snapshot", 'data = {"version": 1', 'data = {"version": 2', "contract"),
            (profiles, "_claude_observations", 'scopes.get(owner["id"]) != (owner["profile"], owner["identity"])',
             "False", "claude_receipts"),
            (profiles, "_claude_observations", 'run["state"] != "completed"', "False", "claude_receipts"),
            (profiles, "_claude_observations", "usage[k] > 0", "usage[k] >= 0", "claude_receipts"),
            (cases.Storage, "iter_optional_structured", "self._read_structured_file(self._project_folder(entry) / name)",
             'self.read_structured(entry["id"], name)', "history_index"),
            (cases.Storage, "iter_optional_structured", 'entry["id"] in seen', "False", "history_index"),
            (cases.Storage, "iter_optional_structured", "self._project_folder(entry)",
             '(self.projects_dir / entry["folder"])', "history_index"),
            (cases.Storage, "iter_optional_structured", "name not in STRUCTURED_FILES", "False", "history_storage"),
            (cases.Storage, "_read_structured_file", "self._backup_path(path).exists()", "False", "history_storage"),
            (cases.agent_runtime, "validate_entries", 'type(r["agent"]) is not str or ', "", "malformed_history"),
            (profiles, "_claude_observations", "agent_runtime.validate_entries(runs)", "pass", "malformed_history"),
            (profiles, "resolve", 'choice["model"] not in row["models"]', "False", "claude_unknown"),
            (profiles, "resolve", 'choice["effort"] not in row["models"][choice["model"]]', "False",
             "capability_and_revision"),
            (profiles, "roles", "pressure=pressure))", "pressure=False))", "extra_expiration_and_stamp"),
            (profiles, "preferences", 'update["revision"] != digest(saved)', "False", "capability_and_revision"),
            (cli, "studio_command", "or alethe.is_worker()", "or False", "cli"),
        ]
        for mutation in mutations:
            with self.subTest(function=mutation[1]):
                self.check(cases.Roles, *mutation)

    @unittest.skipUnless(cases.SCRIPT, "distribuição conferida por SHA")
    def test_projection(self):
        mutations = [
            (accounts, "read", "object_pairs_hook=policy._unique", "object_pairs_hook=dict", "bad_inputs"),
            (accounts, "adopted", "(directory / BACKUP).exists()", "False", "divergence"),
            (accounts, "derive", "len(set(bindings.values())) != len(bindings)", "False", "bad_inputs"),
            (accounts, "verify", 'studio.digest(actual) != link["sha256"]', "False", "divergence"),
            (accounts, "migrate", "if apply:", "if True:", "migration"),
            (accounts, "attach", 'item["selection"]["account_id"] == aid', "True", "consumers"),
            (planning, "budget_reason", 'rule.get("estimated_prompt_tokens", 0)', "0", "budget_and_usage"),
            (planning, "role_status", "if not reason and label:", "if False:", "consumers"),
            (telemetry, "_after_usage", "at > stamps[key]", "False", "budget_and_usage"),
        ]
        for mutation in mutations:
            with self.subTest(function=mutation[1]):
                self.check(cases.Projection, *mutation)
        self.check(cases.Roles, accounts, "homes", 'studio.digest(payload) != contract.get("sha256")', "False", "contract")


if __name__ == "__main__":
    unittest.main()
