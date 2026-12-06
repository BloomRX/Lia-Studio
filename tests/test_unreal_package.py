"""Opt-in package smoke: UAT build/cook/stage and a Win64 artifact in history."""
import os
import tempfile
import unittest
from pathlib import Path

from test_unreal_pie import PROJECT, create_fixture
from app.lia import planning, run_history, unreal_adapter
from app.lia.storage import Storage

GAME_TARGET = r"""
using UnrealBuildTool;

public class LiaPieSmokeTarget : TargetRules
{
    public LiaPieSmokeTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Game;
        DefaultBuildSettings = BuildSettingsVersion.Latest;
        IncludeOrderVersion = EngineIncludeOrderVersion.Latest;
        ExtraModuleNames.Add("LiaPieSmoke");
    }
}
"""


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_ROOT"),
                     "UAT real opt-in via LIA_TEST_UNREAL_ROOT")
class UnrealPackageTest(unittest.TestCase):
    def test_package_win64_through_the_supervised_adapter(self):
        engine = unreal_adapter.read_install(os.environ["LIA_TEST_UNREAL_ROOT"], label="LiaPackageFixture")
        self.assertTrue(engine["verified"] and engine["package_available"], engine)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-package-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
        descriptor = create_fixture(folder / "game", engine["label"])
        (descriptor.parent / "Source" / (PROJECT + ".Target.cs")).write_text(GAME_TARGET, encoding="utf-8")
        store = Storage(folder / "studio")
        pid = store.create_project("UAT Win64")["id"]
        mid = planning.create_module(store, pid, {"name": "Release da fixture"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Empacotar e verificar"})["id"]

        started = unreal_adapter.run(store, pid, {
            "action": "package", "uproject": str(descriptor), "target": PROJECT,
            "module_id": mid, "task_id": tid, "confirm": True,
        }, installs=[engine])
        rid = started["id"]
        print(f"UAT {rid}: {descriptor.parent.name}", flush=True)
        try:
            completed = unreal_adapter.wait_for(store, pid, rid, 900)
        finally:
            if unreal_adapter.get_run(store, pid, rid)["status"] in ("running", "cancellation_pending"):
                unreal_adapter.cancel(store, pid, rid, {"confirm": True})
                unreal_adapter.wait_for(store, pid, rid, 30)
        result = completed["result"]
        errors = [line for line in (result["stdout"] + "\n" + result["stderr"]).splitlines()
                  if any(marker in line.lower() for marker in ("error", "failed", "exitcode", "exception"))][-12:]
        self.assertEqual(completed["status"], "completed",
                         f"{result['code']} ({result['exit_code']})\n" + "\n".join(errors))
        detail = run_history.run_detail(Storage(store.projects_dir), pid, rid)
        artifact = detail["run"]["result"]["package"]
        self.assertEqual(artifact["platform"], "Win64")
        self.assertGreater(artifact["bytes"], 1024)
        self.assertTrue(artifact["cooked_containers"])
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        self.assertEqual(detail["evidence"][0]["sha256"], artifact["sha256"])
        print(f"Win64: {artifact['bytes']} bytes, {len(artifact['cooked_containers'])} containers; "
              f"SHA-256 {artifact['sha256']}", flush=True)


if __name__ == "__main__":
    unittest.main()
