"""Validação independente dos links, com o ambiente e a supervisão dos gates."""
from pathlib import Path
import os
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CASES = {
    "tests/p05/test_desktop_flow.py": [
        "Flow.test_profile_redirect",
    ],
    "tests/p05/test_sandbox.py": [
        "Inventory.test_link_itself_and_ancestors",
        "NonGoals.test_link_swap_after_check_is_not_detected",
        "Isolation.test_fixture_junction_preserves_reparse_metadata",
    ],
    "tests/test_animation_authoring.py": [
        "TestAnimationAuthoring.test_rejects_unknown_contract_bad_keys_and_corrupt_storage_without_writes",
    ],
    "tests/test_app_discovery.py": [
        "AppDiscoveryTest.test_extra_root_direct_exe_duplicates_and_symlink_are_rejected",
    ],
    "tests/test_assets.py": [
        "TestAssets.test_invalid_paths_metadata_and_symlink_cannot_write",
    ],
    "tests/test_attempt_history.py": [
        "TestAttemptHistory.test_symlink_rejected_without_following_external_file",
    ],
    "tests/test_code_drafts.py": [
        "TestCodeDrafts.test_create_rejects_path_symlink_and_bad_history_before_write",
    ],
    "tests/test_codex_transport.py": [
        "CodexLocalConfigTest.test_profile_config_rejects_symlink",
        "CodexLocalConfigTest.test_rejects_reparse_points_for_profile_and_project_layer",
    ],
    "tests/test_core.py": [
        "TestStorage.test_markdown_links_are_never_read_or_overwritten",
        "TestStorage.test_journal_append_rejects_symlink_without_leaking_target",
        "TestStorage.test_project_folder_symlink_does_not_expose_outside",
        "TestStorage.test_external_folder_via_symlinked_parent_is_rejected",
        "TestPersistence.test_json_symlink_is_not_followed_or_recovered",
        "TestBootstrap.test_bootstrap_preflight_prevents_partial_rewrite_on_markdown_link",
        "TestDecisions.test_invalid_inputs_and_symlink_preflight_leave_json_untouched",
        "TestSessions.test_invalid_history_blocks_simulation_before_task_mutation",
        "TestHandoff.test_handoff_rejects_unknown_cross_project_archived_and_symlink",
        "TestEvidence.test_rejects_path_escape_symlinks_cross_target_and_invalid_qa",
        "TestHttpApi.test_bad_wizard_planning_and_markdown_link_return_400_without_writes",
        "TestUserSkills.test_bad_inputs_links_and_external_changes_fail_closed",
    ],
    "tests/test_draft_jobs.py": [
        "TestDraftJobs.test_symlinked_job_history_blocks_model_and_preserves_external_file",
    ],
    "tests/test_engine_inspection.py": [
        "TestEngineInspection.test_invalid_formats_paths_symlinks_size_and_confirmation",
    ],
    "tests/test_external_engine_inspection.py": [
        "TestExternalEngineInspection.test_rejects_wrong_kind_missing_confirmation_paths_links_and_changes",
    ],
    "tests/test_start_routes.py": [
        "TestStartRoutes.test_brief_symlink_preflight_preserves_all_existing_data",
    ],
    "tests/test_unity_inspection.py": [
        "TestUnityInspection.test_invalid_duplicate_symlink_and_missing_confirmation_fail_closed",
    ],
    "tests/test_unreal_adapter.py": [
        "LocalLFSFixtures.test_rejects_a_symlink_in_the_object_cache",
    ],
    "tests/test_unreal_development_resources.py": [
        "UnrealDevelopmentResourcesTest.test_redirected_resource_is_not_scanned",
    ],
    "tests/test_validation_sessions.py": [
        "TestLocalSyntaxValidation.test_fail_closed_on_unlisted_outside_symlink_and_no_confirm",
    ],
    "tests/test_windows_evidence.py": [
        "WindowsEvidenceTests.test_save_is_new_and_stays_inside_repo",
    ],
}


def check_links():
    import verify_alpha

    os.environ["LIA_EXIGE_LINKS"] = "1"
    passed = True
    for script, tests in CASES.items():
        if not verify_alpha.check(script, [sys.executable, script, "-v", *tests]):
            passed = False
    return passed


def run():
    from tools import gate_runner as gates

    if os.environ.get("LIA_EXIGE_LINKS") != "1":
        raise SystemExit("Defina LIA_EXIGE_LINKS=1 para validar os links no Windows.")
    tools = [Path(sys.executable), Path(shutil.which("node")).resolve(), Path(shutil.which("git")).resolve()]
    record = {}
    with gates.scratch(gates.external(sys.argv[1])) as folder:
        gates.owner_guard.arm(folder / "projects", (), {}, "")
        env = gates.environment(folder, *tools)
        print(gates.check_tools(env, *tools), flush=True)
        argv = [sys.executable, "-I", "-B", "-X", "utf8", "-c", gates.BOOT, "tools/windows_links.py", "--check"]
        log = gates.supervise(argv, env, 900, record)
        print(log)
        return record.get("rc") == 0 and log.splitlines().count("OK") == len(CASES)


if __name__ == "__main__":
    raise SystemExit(0 if (check_links() if sys.argv[1:] == ["--check"] else run()) else 1)
