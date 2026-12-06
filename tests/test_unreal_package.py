"""Opt-in Win64 smoke: build, cook, stage and start a packaged game."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from test_unreal_pie import PROJECT, create_fixture
from app.lia import editor_runs, planning, run_history, unreal_adapter, unreal_plugins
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
#if UE_BUILD_SHIPPING
#include "Interfaces/IPluginManager.h"
#include "Misc/CommandLine.h"
#include "Misc/FileHelper.h"
#include "Misc/Parse.h"
#endif

void ALiaPackagedProbe::StartPlay()
{
    Super::StartPlay();
    const UWorld* World = GetWorld();
    if (World && World->WorldType == EWorldType::Game && World->HasBegunPlay())
    {
        UE_LOG(LogTemp, Display, TEXT("LIA_PACKAGED_BEGINPLAY"));
#if UE_BUILD_SHIPPING
        const TCHAR* EditorPlugins[] = {
            TEXT("AllToolsets"), TEXT("ModelContextProtocol"),
            TEXT("ToolsetRegistry"), TEXT("PluginToolset"),
        };
        bool bEditorPluginsAbsent = true;
        for (const TCHAR* Name : EditorPlugins)
        {
            bEditorPluginsAbsent &= !IPluginManager::Get().FindEnabledPlugin(Name).IsValid();
        }
        FString FixtureLogPath;
        if (bEditorPluginsAbsent && FParse::Value(FCommandLine::Get(), TEXT("abslog="), FixtureLogPath))
        {
            FFileHelper::SaveStringToFile(TEXT("LIA_PACKAGED_BEGINPLAY\nEDITOR_TOOLSETS_DISABLED\n"),
                *(FixtureLogPath + TEXT(".probe")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
        }
#endif
    }
    FPlatformMisc::RequestExit(false);
}
"""


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_ROOT"),
                     "UAT real opt-in via LIA_TEST_UNREAL_ROOT")
class UnrealPackageTest(unittest.TestCase):
    def test_package_win64_through_the_supervised_adapter(self):
        self.package_and_play("Development")

    @unittest.skipUnless(os.environ.get("LIA_TEST_UNREAL_SHIPPING"), "Shipping real opt-in via LIA_TEST_UNREAL_SHIPPING")
    def test_shipping_distribution_copy_through_the_supervised_adapter(self):
        self.package_and_play("Shipping")

    def package_and_play(self, configuration):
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
        shipping = configuration == "Shipping"
        if shipping:
            config = json.loads(descriptor.read_bytes())
            config["DisableEnginePluginsByDefault"] = True
            descriptor.write_text(json.dumps(config), encoding="utf-8")
            rules = source / PROJECT / f"{PROJECT}.Build.cs"
            rules.write_text(rules.read_text(encoding="utf-8").replace('"Core", "CoreUObject", "Engine"',
                                                                    '"Core", "CoreUObject", "Engine", "Projects"'), encoding="utf-8")
        store = Storage(folder / "studio")
        pid = store.create_project("UAT Win64")["id"]
        mid = planning.create_module(store, pid, {"name": "Release da fixture"})["id"]
        tid = planning.create_task(store, pid, mid, {"name": "Empacotar e verificar"})["id"]
        selection = editor_runs.save_config(store, pid, "unreal", {
            "executable": str(Path(engine["root"]) / unreal_adapter.EDITOR_REL),
            "project_path": str(descriptor), "confirm": True,
        })
        if shipping:
            snapshot = unreal_plugins.inventory(store, pid)
            request = {"binding_revision": selection["revision"], "inventory_revision": snapshot["inventory_revision"],
                       "profile": unreal_plugins.PROFILE["id"]}
            plan = unreal_plugins.plan(store, pid, request)
            self.assertTrue(plan["can_apply"], plan["blockers"])
            self.assertEqual(len(plan["changes"]), 4)
            applied = unreal_plugins.apply_plan(store, pid, {**request, "plan_revision": plan["plan_revision"], "confirm": True})
            print(f"Perfil IA aplicado; SHA-256 {applied['after_sha256']}", flush=True)
            # 5.9's editor cook can still load the experimental plugins from Editor-only references.
            # Package a distribution copy so the authoring descriptor stays identical.
            authoring = descriptor
            authoring_bytes = authoring.read_bytes()
            distribution = folder / "distribution"
            shutil.copytree(authoring.parent, distribution)
            descriptor = distribution / authoring.name
            release = json.loads(descriptor.read_bytes())
            editor_plugins = set(unreal_plugins.PROFILE["plugins"])
            for item in release["Plugins"]:
                if item["Name"] in editor_plugins:
                    item["Enabled"] = False
            # Keep the engine defaults in the distribution project. A clean runtime still
            # needs Niagara's renderer CVars and the engine's animation settings from ACL.
            release.pop("DisableEnginePluginsByDefault")
            descriptor.write_text(json.dumps(release), encoding="utf-8")
            selection = editor_runs.save_config(store, pid, "unreal", {
                "executable": str(Path(engine["root"]) / unreal_adapter.EDITOR_REL),
                "project_path": str(descriptor), "confirm": True,
            })

        started = unreal_adapter.run(store, pid, {
            "action": "package", "uproject": str(descriptor), "target": PROJECT,
            "module_id": mid, "task_id": tid, "confirm": True, "configuration": configuration,
        }, installs=[engine])
        rid = started["id"]
        print(f"UAT {rid}: {configuration}, {descriptor.parent.name}", flush=True)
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
        self.assertGreater(artifact["manifest"]["files"], 5)
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        self.assertEqual(detail["evidence"][0]["sha256"], artifact["sha256"])
        print(f"Win64: {artifact['bytes']} bytes, {len(artifact['cooked_containers'])} containers; "
              f"SHA-256 {artifact['sha256']}", flush=True)

        playtest = unreal_adapter.run(store, pid, {
            "action": "playtest", "revision": selection["revision"], "package_run_id": rid, "confirm": True,
        }, installs=[engine])["id"]
        try:
            run = unreal_adapter.wait_for(store, pid, playtest, 90)
        finally:
            if unreal_adapter.get_run(store, pid, playtest)["status"] in ("running", "cancellation_pending"):
                unreal_adapter.cancel(store, pid, playtest, {"confirm": True})
                unreal_adapter.wait_for(store, pid, playtest, 30)
        outcome = run["result"]
        diagnostics = outcome["code"] + "\n" + outcome["stdout"][-6000:] + "\n" + outcome["stderr"][-2000:]
        self.assertEqual(run["status"], "completed", diagnostics)
        self.assertEqual(outcome["exit_code"], 0, diagnostics)
        self.assertEqual(outcome["validation_status"], "not_run")
        self.assertEqual(outcome["package_prerequisite"]["manifest_sha256"], artifact["manifest"]["sha256"])
        self.assertEqual((run["module_id"], run["task_id"]), (mid, tid))
        self.assertEqual(run["configuration"], configuration)
        reopened = Storage(store.projects_dir)
        if shipping:
            self.assertEqual(authoring.read_bytes(), authoring_bytes)
            probe = unreal_adapter.playtest_dir(descriptor, playtest) / "game.log.probe"
            self.assertTrue(probe.is_file(), diagnostics)
            raw = probe.read_bytes()
            self.assertEqual(raw, b"LIA_PACKAGED_BEGINPLAY\nEDITOR_TOOLSETS_DISABLED\n")
            rel = "qa/shipping-beginplay.probe"
            local = reopened.project_path(pid) / rel
            local.parent.mkdir(exist_ok=True)
            local.write_bytes(raw)
            evidence = run_history.register_evidence(reopened, pid, playtest, {"path": rel, "kind": "file"})
            detail = run_history.run_detail(Storage(store.projects_dir), pid, playtest)
            evidence = next(item for item in detail["evidence"] if item["id"] == evidence["id"])
            proof = (reopened.project_path(pid) / evidence["path"]).read_bytes()
        else:
            evidence = run_history.run_detail(reopened, pid, playtest)["evidence"][0]
            proof = Path(evidence["path"]).read_bytes()
        self.assertEqual(evidence["integrity"], "intact", diagnostics)
        self.assertIn(BEGIN_PLAY.encode("ascii"), proof, diagnostics)
        self.assertEqual(evidence["sha256"], hashlib.sha256(proof).hexdigest())
        review = run_history.add_review(reopened, pid, playtest, {
            "reviewer": "Codex — verificação em fixture", "decision": "needs_review",
            "comment": "BeginPlay confirmado pela evidência da fixture. Avaliação de gameplay pendente.",
        })
        self.assertEqual(run_history.run_detail(Storage(store.projects_dir), pid, playtest)["reviews"], [review])
        self.assertEqual(planning.get_modules(reopened, pid)[0]["tasks"][0]["status"], "pendente")
        print(f"Playtest {playtest}: {BEGIN_PLAY}, código {outcome['exit_code']}; "
              f"SHA-256 da evidência {evidence['sha256']}; manifesto {artifact['manifest']['sha256']}", flush=True)


if __name__ == "__main__":
    unittest.main()
