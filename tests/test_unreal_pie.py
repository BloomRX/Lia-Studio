"""Opt-in Windows smoke: build a disposable Unreal project and verify real PIE."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import agent_runtime, engine_process, planning, run_history, unreal_adapter
from app.lia.storage import Storage

PIE_TEST = "LiaStudio.Fixture.PlayInEditor"
PROJECT = "LiaPieSmoke"
MODULE = r"""
#include "CoreMinimal.h"
#include "Modules/ModuleManager.h"

IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, LiaPieSmoke, "LiaPieSmoke");

#if WITH_EDITOR && WITH_DEV_AUTOMATION_TESTS
#include "Editor.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "HAL/PlatformTime.h"
#include "Misc/AutomationTest.h"
#include "Tests/AutomationEditorCommon.h"
#ifdef LIA_FIXTURE_GAMEPLAY_TAG
#include "GameplayTagContainer.h"
#endif

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FLiaStudioPieSmoke, "LiaStudio.Fixture.PlayInEditor",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

DEFINE_LATENT_AUTOMATION_COMMAND_TWO_PARAMETER(
    FLiaAssertPlaying, FAutomationTestBase*, Test, double, Deadline);

bool FLiaAssertPlaying::Update()
{
    const FWorldContext* Context = GEditor ? GEditor->GetPIEWorldContext() : nullptr;
    const UWorld* World = Context ? Context->World() : nullptr;
    const bool bPlaying = World && World->WorldType == EWorldType::PIE && World->HasBegunPlay();
    const APlayerController* PlayerController = bPlaying ? World->GetFirstPlayerController() : nullptr;
    if (PlayerController && PlayerController->IsLocalController())
    {
        Test->AddInfo(TEXT("A PIE world began play with a local PlayerController"));
#ifdef LIA_FIXTURE_GAMEPLAY_TAG
        const FGameplayTag Tag = FGameplayTag::RequestGameplayTag(FName(LIA_FIXTURE_GAMEPLAY_TAG), false);
        if (Test->TestTrue(TEXT("PIE recognizes the Gameplay Tag declared in the snapshot"), Tag.IsValid()))
        {
            Test->AddInfo(TEXT("PIE loaded Gameplay Tag ") LIA_FIXTURE_GAMEPLAY_TAG);
        }
#endif
        return true;
    }
    if (FPlatformTime::Seconds() >= Deadline)
    {
        if (!bPlaying)
        {
            Test->AddError(TEXT("No PIE world began play before the deadline"));
        }
        else if (!PlayerController)
        {
            Test->AddError(TEXT("PIE began play, but GetFirstPlayerController returned null before the deadline"));
        }
        else
        {
            Test->AddError(TEXT("PIE began play, but its first PlayerController was not local before the deadline"));
        }
        return true;
    }
    return false;
}

bool FLiaStudioPieSmoke::RunTest(const FString& Parameters)
{
    if (!TestNotNull(TEXT("Transient editor map"), FAutomationEditorCommonUtils::CreateNewMap()))
    {
        return false;
    }

    ADD_LATENT_AUTOMATION_COMMAND(FStartPIECommand(false));
    ADD_LATENT_AUTOMATION_COMMAND(FLiaAssertPlaying(this, FPlatformTime::Seconds() + 30.0));
    ADD_LATENT_AUTOMATION_COMMAND(FEndPlayMapCommand());
    return true;
}
#endif
"""
BUILD_RULES = r"""
using UnrealBuildTool;

public class LiaPieSmoke : ModuleRules
{
    public LiaPieSmoke(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PrivateDependencyModuleNames.AddRange(new[] { "Core", "CoreUObject", "Engine" });
        if (Target.bBuildEditor)
        {
            PrivateDependencyModuleNames.Add("UnrealEd");
        }
    }
}
"""
EDITOR_TARGET = r"""
using UnrealBuildTool;

public class LiaPieSmokeEditorTarget : TargetRules
{
    public LiaPieSmokeEditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.Latest;
        IncludeOrderVersion = EngineIncludeOrderVersion.Latest;
        ExtraModuleNames.Add("LiaPieSmoke");
    }
}
"""


def create_fixture(root, association, *, game_mode=None, gameplay_tag=None):
    source = root / "Source"
    module = source / PROJECT
    module.mkdir(parents=True)
    (root / "Content").mkdir()
    config = root / "Config"
    config.mkdir()
    game_mode_setting = f"GlobalDefaultGameMode={game_mode}\n" if game_mode else ""
    (config / "DefaultEngine.ini").write_text(
        "[/Script/EngineSettings.GameMapsSettings]\n"
        "EditorStartupMap=/Engine/Maps/Entry\nGameDefaultMap=/Engine/Maps/Entry\n"
        f"{game_mode_setting}"
        "[/Script/WindowsTargetPlatform.WindowsTargetSettings]\n"
        "DefaultGraphicsRHI=DefaultGraphicsRHI_DX11\n", encoding="utf-8")
    (root / ".lia-disposable").touch()
    descriptor = root / (PROJECT + ".uproject")
    descriptor.write_text(json.dumps({
        "FileVersion": 3, "EngineAssociation": association,
        "Modules": [{"Name": PROJECT, "Type": "Runtime", "LoadingPhase": "Default"}],
        "Plugins": [{"Name": name, "Enabled": False} for name in
                    ("AllToolsets", "AIAssistant", "ModelContextProtocol")],
    }), encoding="utf-8")
    (source / (PROJECT + "Editor.Target.cs")).write_text(EDITOR_TARGET, encoding="utf-8")
    rules, code = BUILD_RULES, MODULE
    if gameplay_tag is not None:
        dependency = 'PrivateDependencyModuleNames.Add("UnrealEd");'
        rules = rules.replace(dependency, dependency + '\n            PrivateDependencyModuleNames.Add("GameplayTags");')
        code = f"#define LIA_FIXTURE_GAMEPLAY_TAG TEXT({json.dumps(gameplay_tag)})\n" + code
    (module / (PROJECT + ".Build.cs")).write_text(rules, encoding="utf-8")
    (module / (PROJECT + ".cpp")).write_text(code, encoding="utf-8")
    return descriptor


@unittest.skipUnless(os.name == "nt" and os.environ.get("LIA_TEST_UNREAL_ROOT"),
                     "PIE real opt-in via LIA_TEST_UNREAL_ROOT")
class UnrealPieTest(unittest.TestCase):
    def test_pie_through_the_supervised_adapter(self):
        engine = unreal_adapter.read_install(os.environ["LIA_TEST_UNREAL_ROOT"], label="LiaPieFixture")
        self.assertTrue(engine["verified"], engine)
        self.assertTrue(engine["version"].startswith("5.9."), engine)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="lia-pie-", dir=os.environ.get("LIA_TEST_UNREAL_TEMP")))).resolve()
        descriptor = create_fixture(folder / "game", engine["label"])
        (descriptor.parent / ".gitignore").write_text("/Binaries/\n/DerivedDataCache/\n/Intermediate/\n/Saved/\n", encoding="utf-8")
        git = ["git", "-C", str(descriptor.parent)]
        subprocess.run([*git, "init", "-q", "-b", "fixture-pie"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Lia Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "Fixture Unreal para PIE"], check=True)
        commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        storage = Storage(folder / "studio")
        pid = storage.create_project("Teste PIE")["id"]
        mid = planning.create_module(storage, pid, {"name": "PIE"})["id"]
        criterion = "Confirmar BeginPlay com PlayerController local"
        tid = planning.create_task(storage, pid, mid, {"name": "Confirmar BeginPlay", "verify": criterion})["id"]
        fake_executable = folder / "codex.exe"
        fake_executable.touch()
        config = agent_runtime.save_config(storage, pid, {"enabled": True, "agents": {"codex": {
            "executable": str(fake_executable), "max_budget_usd": 0.1, "timeout_s": 30,
            "billing": "local_model", "model": ""}}, "edit_roots": [], "read_roots": [], "confirm": True})
        marker = "Registrar prova da revisão"
        child = [sys.executable, "-I", "-S", "-B", "-c",
                 "from pathlib import Path; Path('qa-fixture.txt').write_text('Revisao do worktree\\n', encoding='utf-8')"]
        with (patch.object(agent_runtime, "classify_auth", return_value={"mode": "local_model", "plan": None}),
              patch.object(agent_runtime, "build_argv", return_value=child)):
            agent = agent_runtime.run(storage, pid, {"agent": "codex", "prompt": marker, "mode": "edit",
                "module_id": mid, "task_id": tid, "workspace": str(descriptor.parent),
                "revision": config["revision"], "confirm": True})
        from time import monotonic, sleep
        deadline = monotonic() + 15
        while agent_runtime.has_active(storage, pid) and monotonic() < deadline:
            sleep(0.05)
        edit = agent_runtime.get_run(storage, pid, agent["id"])
        self.assertEqual((edit["status"], edit["review"]), ("completed", "pending"))
        self.assertIn("Revisao do worktree", agent_runtime.read_diff(storage, pid, agent["id"])["diff"])
        agent_runtime.review(storage, pid, agent["id"], {"decision": "accept", "confirm": True})
        original = descriptor
        descriptor = Path(edit["cwd"]) / descriptor.name
        worktree_git = ["git", "-C", str(descriptor.parent)]
        accepted = subprocess.check_output([*worktree_git, "rev-parse", "HEAD"], text=True).strip()
        real_run = unreal_adapter.run

        def execute(timeout, **options):
            with patch.object(unreal_adapter, "run", side_effect=lambda *args, **kwargs: real_run(*args, **kwargs, installs=[engine])):
                link = agent_runtime.verify_with_unreal(storage, pid, agent["id"], {**options, "confirm": True})
            rid = link["unreal_run_id"]
            try:
                return unreal_adapter.wait_for(storage, pid, rid, timeout)
            finally:
                if unreal_adapter.get_run(storage, pid, rid)["status"] in ("running", "cancellation_pending"):
                    unreal_adapter.cancel(storage, pid, rid, {"confirm": True})
                    unreal_adapter.wait_for(storage, pid, rid, 30)

        build = execute(360, action="build", target=PROJECT + "Editor")
        self.assertEqual(build["status"], "completed", build["result"])
        start_source = build["result"]["source_provenance"]
        self.assertEqual(start_source["start"]["git"], {"commit": accepted, "branch": edit["branch"], "dirty": False})
        self.assertEqual(start_source["finish"], start_source["start"])
        self.assertEqual(start_source["comparison"], "matching_clean_checkpoints")
        print(f"UBT {build['id']}: código {build['result']['exit_code']}, commit {accepted}", flush=True)
        run = execute(240, action="test", test_filter=PIE_TEST, build_run_id=build["id"])
        restarted = Storage(storage.projects_dir)
        detail = run_history.run_detail(restarted, pid, run["id"])
        result = detail["run"]["result"]
        log_path = descriptor.parent / "Saved" / "Logs" / (PROJECT + ".log")
        diagnostics = []
        if log_path.is_file():
            with log_path.open("rb") as stream:
                stream.seek(max(0, log_path.stat().st_size - 256 * 1024))
                diagnostics = [line for line in stream.read().decode("utf-8", "replace").splitlines()
                               if any(label in line for label in ("Error:", "Fatal error", PIE_TEST))][-16:]
        self.assertEqual(result["validation_status"], "passed",
                         f"{result['code']} ({result['exit_code']})\n" + "\n".join(diagnostics))
        self.assertEqual((result["automation"]["total"], result["automation"]["succeeded"]), (1, 1))
        self.assertEqual(result["build_prerequisite"]["id"], build["id"])
        observed = result["source_provenance"]
        self.assertEqual(observed["start"], start_source["finish"])
        self.assertEqual(observed["finish"], unreal_adapter._source_checkpoint(descriptor))
        self.assertEqual(observed["finish"]["git"]["commit"], accepted)
        status = subprocess.check_output([*worktree_git, "status", "--porcelain=v1"], text=True).strip()
        self.assertEqual(observed["comparison"], "changed" if status else "matching_clean_checkpoints")
        print(f"Origem do PIE {observed['comparison']}; status Git da fixture: {status or 'limpo'}", flush=True)
        self.assertEqual(detail["evidence"][0]["integrity"], "intact")
        report_path = unreal_adapter.report_dir(descriptor, run["id"]) / "index.json"
        self.assertIn(b"with a local PlayerController", report_path.read_bytes())
        self.assertTrue(any(PIE_TEST in line for line in diagnostics), diagnostics)
        print(f"PIE {run['id']}: {PIE_TEST}; SHA-256 {result['automation']['sha256']}", flush=True)

        review = run_history.add_review(restarted, pid, run["id"], {
            "decision": "needs_review", "reviewer": "Fixture PIE", "comment": "Registro de homologação do fluxo de revisão.",
            "criterion": {"id": "task-verify", "revision": detail["review_context"]["revision"]},
        })
        planning.update_task(restarted, pid, mid, tid, {"verify": "Critério revisado após a execução"})
        reopened = run_history.run_detail(Storage(storage.projects_dir), pid, run["id"])
        self.assertEqual(reopened["reviews"], [review])
        self.assertEqual(review["criterion"]["text"], criterion)
        self.assertEqual(review["evidence_ids"], [detail["evidence"][0]["id"]])
        self.assertEqual(reopened["run"]["result"]["validation_status"], "passed")
        self.assertEqual(reopened["run"]["result"]["agent_run_id"], agent["id"])
        persisted_edit = agent_runtime.get_run(Storage(storage.projects_dir), pid, agent["id"])
        self.assertEqual([item["unreal_run_id"] for item in persisted_edit["result"]["unreal_runs"]], [build["id"], run["id"]])
        self.assertEqual(subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(), commit)
        self.assertFalse((original.parent / "qa-fixture.txt").exists())
        self.assertEqual(planning.get_modules(restarted, pid)[0]["tasks"][0]["status"], "pendente")
        print(f"Revisão de fixture {review['id']}: critério preservado após editar e reabrir", flush=True)


if __name__ == "__main__":
    unittest.main()
