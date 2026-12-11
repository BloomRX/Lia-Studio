"""Recover evidence-backed references in fresh briefs and stored handoffs."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import agent_brief, handoff, knowledge, planning, project_source, unreal_adapter
from app.lia.storage import Storage


INPUT = "ue59-enhanced-input-default-keys"
TRAVERSAL = "relatos-traversal-assertions"
SHADOWING = "relatos-cpp-shadowing-c4458"
RELATOS = "bloomrx/relatos"


class StudioKnowledgeTests(unittest.TestCase):
    def test_engine_and_project_scope_and_exact_signals(self):
        hits = knowledge.recommend("O Input Mapping Context trata default_key_mappings?",
                                   engine="unreal", engine_version="5.9.0")
        self.assertEqual([hit["id"] for hit in hits], [INPUT])
        self.assertEqual(hits[0]["scope"], "engine")
        self.assertEqual(hits[0]["evidence"], "reported_runtime")
        self.assertEqual(hits[0]["context_authority"], "reference")
        self.assertIn("default_key_mappings", hits[0]["remedy"])
        self.assertEqual(hits[0]["sources"][0]["repository"], "BloomRX/Relatos")
        for version in (None, "5.8.7", "5.90", "6.0"):
            self.assertEqual(knowledge.recommend("Enhanced Input", engine="unreal", engine_version=version), [])
        self.assertEqual(knowledge.recommend("default_key_mappings_extra", engine="godot", engine_version="5.9"), [])
        self.assertEqual(knowledge.recommend("Relatos.R1.Traversal", repository="outra/relatos"), [])
        traversal = knowledge.recommend("Relatos.R1.Traversal", repository=RELATOS)
        self.assertEqual([(row["id"], row["evidence"]) for row in traversal], [(TRAVERSAL, "reviewed_source")])

    def test_unconfirmed_diagnostic_withheld_from_worker_even_on_explicit_search(self):
        self.assertEqual(knowledge.recommend("C4458", repository=RELATOS), [])
        candidate = knowledge.recommend("C4458", repository=RELATOS, include_candidates=True)
        self.assertEqual([(row["id"], row["evidence"]) for row in candidate], [(SHADOWING, "unconfirmed")])
        self.assertEqual(knowledge.brief_context(candidate), "")

    def test_uba_pipe_diagnostic_recovers_versioned_fixture_evidence_for_unreal_59(self):
        query = "UbaSessionServer: Failed to create standard pipes (Unknown win32 error 5)"
        hits = knowledge.recommend(query, engine="unreal", engine_version="5.9.0")
        self.assertEqual([row["id"] for row in hits], ["ue59-uba-appcontainer-standard-pipes"])
        self.assertEqual(hits[0]["sources"][0]["revision"], "d9b231edcc0731f1087bd63acea89e3e0bf44e3c")
        self.assertIn("rc.exe direto", knowledge.brief_context(hits))
        self.assertEqual(knowledge.recommend(query, engine="unreal", engine_version="5.8"), [])
        self.assertEqual(knowledge.recommend("erro 9018", engine="unreal", engine_version="5.9.0"), [])

    def test_linker_temp_diagnostic_is_recovered_only_with_its_path_signal(self):
        hits = knowledge.recommend(r"LNK1104: AC\Temp\lnk{fixture}.tmp")
        self.assertEqual([row["id"] for row in hits], ["lia-appcontainer-private-temp"])
        self.assertIn("dentro da área gravável", knowledge.brief_context(hits))
        self.assertEqual(knowledge.recommend("LNK1104"), [])

    def test_ubt_trace_path_diagnosis_requires_the_matching_symptom_and_version(self):
        query = "UBT sem Build.log no AppContainer"
        hits = knowledge.recommend(query, engine="unreal", engine_version="5.9.0")
        self.assertEqual([row["id"] for row in hits], ["ue59-ubt-appcontainer-trace-path"])
        self.assertIn("Trace.uba", knowledge.brief_context(hits))
        self.assertEqual(knowledge.recommend(query, engine="unreal", engine_version="5.8.0"), [])
        self.assertEqual(knowledge.recommend("UBT lento", engine="unreal", engine_version="5.9.0"), [])

    def test_meshutilities_diagnostic_is_version_scoped(self):
        query = "Crash em UnrealEditor-MeshUtilities.dll com 0xc06d007e"
        hits = knowledge.recommend(query, engine="unreal", engine_version="5.9")
        self.assertEqual([row["id"] for row in hits], ["ue59-meshutilities-embree-delay-load"])
        self.assertIn("dependências diferidas", knowledge.brief_context(hits))
        self.assertEqual(knowledge.recommend("0xc06d007e", engine="unreal", engine_version="5.9"), [])
        self.assertEqual(knowledge.recommend(query, engine="unreal", engine_version="5.8"), [])

    def test_editor_startup_reference_requires_epic_signal_and_matching_engine(self):
        query = "Not run: the Unreal Editor is running a slow task, which blocks editor tools."
        refs = knowledge.recommend(query, engine="unreal", engine_version="5.9.0")
        self.assertEqual([row["id"] for row in refs], ["ue59-mcp-editor-startup"])
        self.assertIn("autorização", knowledge.brief_context(refs))
        self.assertEqual(knowledge.recommend(query, engine="godot", engine_version="4.4"), [])

    def test_firewall_preparation_reference_can_be_reused_without_an_engine_binding(self):
        refs = knowledge.recommend("windows_firewall_preparation_required")
        self.assertEqual([(row["id"], row["scope"]) for row in refs], [("lia-windows-firewall-private-copies", "ecosystem")])
        self.assertIn("ActiveStore", knowledge.brief_context(refs))
        self.assertEqual(knowledge.recommend("falha durante a preparação"), [])

    def test_latest_revision_replaces_or_invalidates_reference_without_falling_back(self):
        item = next(row for row in knowledge.LESSONS if row.id == INPUT)
        revised = replace(item, revision=2)
        retired = replace(item, revision=3, active=False)
        query = {"engine": "unreal", "engine_version": "5.9.0"}
        with patch.object(knowledge, "LESSONS", (item, revised)):
            hits = knowledge.recommend("Enhanced Input", **query)
            self.assertEqual([row["revision"] for row in hits], [2])
            with patch.object(knowledge, "LESSONS", (item, revised, retired)):
                self.assertEqual(knowledge.recommend("Enhanced Input", **query), [])
                self.assertEqual(knowledge.brief_context(hits), "")

    def test_query_does_not_enter_brief_and_results_are_bounded(self):
        secret = "PRIVATE-FIXTURE-MARKER"
        hits = knowledge.recommend(f"Enhanced Input, Distance Matching, FootIK, commandlet {secret}",
                                   engine="unreal", engine_version="5.9.0")
        self.assertEqual(len(hits), knowledge.MAX_REFERENCES)
        self.assertNotIn(secret, str(hits))
        hits[0]["remedy"] = secret
        self.assertNotIn(secret, knowledge.brief_context(hits))
        self.assertEqual(knowledge.repository_identity("git@github.com:BloomRX/Relatos.git"), RELATOS)
        self.assertIsNone(knowledge.repository_identity(f"https://{secret}@github.com/BloomRX/Relatos.git"))

    def test_fresh_brief_gets_known_input_regression_from_bound_project_after_store_reopen(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        game = root / "game"
        game.mkdir()
        descriptor = game / "Fixture.uproject"
        descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        subprocess.run(["git", "-C", str(game), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(game), "remote", "add", "origin", "https://github.com/BloomRX/Relatos.git"], check=True)
        storage = Storage(root / "store")
        pid = project_source.link(storage, {"path": str(descriptor)})["project_id"]
        module = planning.create_module(storage, pid, {"name": "Validação"})
        task = planning.create_task(storage, pid, module["id"], {"name": "Enhanced Input",
                                                                "objective": "Revisar Input Mapping Context"})
        reopened = Storage(storage.projects_dir)
        with patch.object(unreal_adapter, "discover_installs", return_value=[{"label": "5.9", "root": "Fixture UE",
                                                                               "version": "5.9.0", "verified": True}]):
            lessons = project_source.knowledge_for_task(reopened, pid, task["name"], workspace=game)
            brief = agent_brief.compose_brief(task, "Rever o mapeamento", mode="edit", tier="T1", lessons=lessons)
            snapshot = handoff.preview(reopened, pid, module["id"], task["id"])
        # Controlled regression for the fresh handoff, not proof of Unreal gameplay.
        for context in (brief, snapshot["content"]):
            self.assertIn("default_key_mappings", context)
            self.assertIn("W/Esc por teclado", context)
            self.assertNotIn("DistanceCurveModifier", context)
            self.assertNotIn("C4458", context)
        self.assertFalse(snapshot["saved"])


if __name__ == "__main__":
    unittest.main()
