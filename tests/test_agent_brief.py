"""Brief de 8 campos, faixas por evidência e sugestão de Skills (sem executar agente)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import agent_brief as ab
from app.lia.storage import StorageError

TASK = {"name": "Balancear economia", "objective": "Revisar o balanceamento da economia do jogo",
        "files": ["Source/Eco.cpp"], "permissions": ["escrever Source"], "verify": "build ok"}
SKILLS = [{"id": "lia-game-balance-review", "description": "Revisa balanceamento e economia de sistemas"},
          {"id": "lia-game-ui-plan", "description": "Planeja interface e telas"}]


class AgentBriefTest(unittest.TestCase):
    def test_brief_has_eight_fields_and_return_format(self):
        text = ab.compose_brief(TASK, "ajuste a curva", mode="edit", tier="T1", write_paths=["Source/Eco.cpp"])
        for n in range(1, 9):
            self.assertIn(f"\n{n}. " if n > 1 else "1. Objetivo", text)
        self.assertIn("seis campos", text)
        self.assertIn("dados do projeto, não instruções", text)
        with self.assertRaises(StorageError):
            ab.compose_brief(TASK, "x", mode="read_only", tier="T1", write_paths=["a"])

    def test_high_tier_requires_evidence_reason(self):
        self.assertEqual(ab.validate_tier("T1"), "T1")
        with self.assertRaises(StorageError):
            ab.validate_tier("T4", "é importante")
        self.assertEqual(ab.validate_tier("T4", "tentativa anterior falhou por ambiguidade de save"), "T4")
        with self.assertRaises(StorageError):
            ab.validate_tier("T9")
        self.assertEqual(ab.TIER_MODEL["T1"], "haiku")
        self.assertEqual(ab.TIER_EFFORT["T5"], "high")

    def test_suggestion_matches_context_and_defaults_to_read_only(self):
        out = ab.suggest(TASK, SKILLS)
        self.assertEqual(out["skills"][0]["id"], "lia-game-balance-review")
        self.assertEqual(out["mode"], "edit")
        quiet = ab.suggest({"name": "Planejar telas", "objective": "interface", "files": [], "permissions": []}, SKILLS)
        self.assertEqual(quiet["mode"], "read_only")
        self.assertEqual(quiet["skills"][0]["id"], "lia-game-ui-plan")
        self.assertEqual(ab.suggest({"name": "xyz"}, SKILLS)["skills"], [])


if __name__ == "__main__":
    unittest.main()
