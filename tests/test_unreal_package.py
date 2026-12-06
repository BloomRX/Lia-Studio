"""Opt-in Win64 smoke: build, cook, stage and start a packaged game."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from test_unreal_pie import PROJECT, create_fixture
from app.lia import engine_process, planning, run_history, unreal_adapter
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
BEGIN_PLAY = "LIA_PACKAGED_BEGINPLAY"
GAME_MODE_HEADER = r"""
#pragma once

#include "GameFramework/GameModeBase.h"
#include "LiaPackagedProbe.generated.h"

UCLASS()
class ALiaPackagedProbe : public AGameModeBase
{
    GENERATED_BODY()

public:
    virtual void StartPlay() override;
};
"""
GAME_MODE_SOURCE = r"""
#include "LiaPackagedProbe.h"
#include "Engine/World.h"
#include "HAL/PlatformMisc.h"

void ALiaPackagedProbe::StartPlay()
{
    Super::StartPlay();
    const UWorld* World = GetWorld();
    if (World && World->WorldType == EWorldType::Game && World->HasBegunPlay())
    {
        UE_LOG(LogTemp, Display, TEXT("LIA_PACKAGED_BEGINPLAY"));
    }
    FPlatformMisc::RequestExit(false);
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
        descriptor = create_fixture(folder / "game", engine["label"],
                                    game_mode=f"/Script/{PROJECT}.LiaPackagedProbe")
        source = descriptor.parent / "Source"
        (source / (PROJECT + ".Target.cs")).write_text(GAME_TARGET, encoding="utf-8")
        (source / PROJECT / "LiaPackagedProbe.h").write_text(GAME_MODE_HEADER, encoding="utf-8")
        (source / PROJECT / "LiaPackagedProbe.cpp").write_text(GAME_MODE_SOURCE, encoding="utf-8")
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

        executable = Path(artifact["path"])
        log = folder / "packaged-game.log"
        process = engine_process.start([
            str(executable), "-unattended", "-nullrhi", "-nosound", "-stdout", "-FullStdOutLogOutput",
            f"-abslog={log}", f"-UserDir={folder / 'runtime'}",
        ], cwd=executable.parent)
        outcome = process.wait(timeout=90)
        diagnostics = process.tail_text()[-6000:] + "\n" + outcome["stderr"][-2000:]
        self.assertEqual(outcome["exit_code"], 0, diagnostics)
        self.assertTrue(log.is_file(), diagnostics)
        log_bytes = log.read_bytes()
        self.assertIn(BEGIN_PLAY.encode("ascii"), log_bytes, diagnostics)
        print(f"Win64 executado: {BEGIN_PLAY}, código {outcome['exit_code']}; "
              f"SHA-256 do log {hashlib.sha256(log_bytes).hexdigest()}", flush=True)


if __name__ == "__main__":
    unittest.main()
