"""Exercise reviewed knowledge from headless delegation through isolated fixture edits."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import agent_runtime, engine_process, headless, project_source, resource_admission, unreal_adapter
from app.lia.storage import Storage


MAPPING_FILE = "Config/InputMappingContext.fixture.json"
INSTALL = {"label": "5.9", "root": "Fixture UE", "version": "5.9.0", "verified": True}
AVAILABLE_RESOURCES = resource_admission.Sample(16 * 1024**3, 8 * 1024**3, 8)
REFERENCE = "ue59-enhanced-input-default-keys v1"
SOURCE = "BloomRX/Relatos@31924815a6c9"

# The same deterministic worker applies a legacy recipe unless the startup brief
# contains the verified field. It emits the public CLI JSONL protocol in both arms.
WORKER = '''
import json
from pathlib import Path
import sys

prompt, session, mapping_file = sys.argv[1:]
field = "default_key_mappings" if "default_key_mappings" in prompt else "mappings"
Path(mapping_file).write_text(json.dumps({field: {"W": "Move", "Escape": "Pause"}}), encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": session}))
print(json.dumps({"type": "turn.completed"}))
'''


def verify_saved_mapping(path):
    """Model only the R1 observation that this UE version reads the new field."""
    saved = json.loads(path.read_text(encoding="utf-8"))
    effective = saved.get("default_key_mappings", {})
    return {key: effective.get(key) for key in ("W", "Escape")}


@unittest.skipUnless(os.name == "nt", "Agent Runtime supervision requires Windows")
class KnowledgeRegressionTests(unittest.TestCase):
    def test_fresh_headless_session_avoids_legacy_input_mapping_in_controlled_worker(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lia-knowledge-"))).resolve()
        workspace = root / "game"
        workspace.mkdir()
        descriptor = workspace / "Fixture.uproject"
        descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        mapping = workspace / MAPPING_FILE
        mapping.parent.mkdir()
        mapping.write_text("{}", encoding="utf-8")
        git = ["git", "-C", str(workspace)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "same base for both arms"], check=True)
        base = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()

        store = Storage(root / "storage")
        pid = project_source.link(store, {"path": str(descriptor)})["project_id"]
        executable = root / "codex.exe"
        executable.touch()
        agent_runtime.save_config(store, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(executable), "timeout_s": 25, "billing": "local_model",
            "max_budget_usd": 0.05, "model": ""}}, "edit_roots": [str(workspace)],
            "read_roots": [], "confirm": True})

        launch = engine_process.start
        launches = []

        def controlled_cli(argv, cwd, env):
            self.assertEqual(Path(argv[0]), executable)
            self.assertIn("exec", argv)
            self.assertNotIn("resume", argv)
            session = f"knowledge-fixture-{len(launches) + 1}"
            prompt = argv[-1]
            launches.append((cwd, prompt, session))
            return launch([sys.executable, "-I", "-S", "-B", "-c", WORKER, prompt, session, MAPPING_FILE], cwd, env)

        request = {"title": "Enhanced Input", "instruction": "Mapeie W para mover e Esc para pausar.",
                   "agent": "codex", "mode": "edit", "write_paths": [MAPPING_FILE]}
        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(unreal_adapter, "discover_installs", return_value=[INSTALL]),
              patch.object(resource_admission, "_sample", return_value=AVAILABLE_RESOURCES),
              patch.object(engine_process, "start", side_effect=controlled_cli)):
            with patch.object(project_source, "knowledge_for_task", return_value=[]):
                control = headless.delegate(store, pid, {**request, "request_id": "knowledge-control"})
                control_run = self.wait_until_finished(store, pid, control["run_id"])
            reopened = Storage(store.projects_dir)
            treatment = headless.delegate(reopened, pid, {**request, "request_id": "knowledge-treatment"})
            treatment_run = self.wait_until_finished(reopened, pid, treatment["run_id"])

        self.assertNotEqual(control["task_id"], treatment["task_id"])
        self.assertEqual(len(launches), 2)
        (old_tree, old_prompt, old_session), (new_tree, new_prompt, new_session) = launches
        self.assertNotEqual(old_tree, new_tree)
        self.assertNotEqual(old_session, new_session)
        self.assertNotIn("default_key_mappings", old_prompt)
        self.assertIn("default_key_mappings", new_prompt)
        self.assertIn(REFERENCE, new_prompt)
        self.assertIn(SOURCE, new_prompt)
        for record, session in ((control_run, old_session), (treatment_run, new_session)):
            with self.subTest(session=session):
                self.assertEqual(record["resume_of"], "")
                self.assertEqual(record["execution_policy"]["base_commit"], base)
                self.assertEqual(record["status"], "completed", record["result"])
                self.assertEqual(record["result"]["exit_code"], 0)
                self.assertEqual(record["result"]["session_id"], session)
                self.assertEqual(record["result"]["diff"]["files"], [MAPPING_FILE])
                self.assertEqual(record["review"], "pending")
        self.assertEqual(verify_saved_mapping(old_tree / MAPPING_FILE), {"W": None, "Escape": None})
        self.assertEqual(verify_saved_mapping(new_tree / MAPPING_FILE), {"W": "Move", "Escape": "Pause"})
        self.assertEqual(mapping.read_text(encoding="utf-8"), "{}")

    def wait_until_finished(self, store, pid, run_id):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            record = agent_runtime.get_run(store, pid, run_id)
            if record["finished_at"] is not None:
                return record
            time.sleep(0.05)
        self.fail(f"fixture run did not finish: {run_id}")


if __name__ == "__main__":
    unittest.main()
