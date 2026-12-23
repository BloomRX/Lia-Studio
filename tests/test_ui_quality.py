"""Triagem do Studio com o verificador do Hub. Nunca regrava a base."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from p05 import bench


STATIC = bench.REPO / "app/static"
BASE = bench.TESTS / "ui-base.json"


class UIQuality(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Compile os mesmos bytes conferidos, sem reabrir o caminho ou usar .pyc.
        source = bench.ui_verifier()
        script = {"__name__": "verifica_ui"}
        exec(compile(source, "verifica_ui.py", "exec"), script)
        cls.verify = staticmethod(script["main"])

    def test_verifier_integrity(self):
        with patch.object(Path, "read_bytes", return_value=b"raise SystemExit(0)"):
            with self.assertRaisesRegex(bench.Violation, "diverge"):
                bench.ui_verifier()

    def test_static(self):
        self.assertEqual(self.verify([str(STATIC), "--base", str(BASE)]), 0)

    def test_new_finding_fails(self):
        # A violação existe só na leitura desta folha. Nenhum arquivo é alterado.
        read = Path.read_text

        def planted(path, *args, **kwargs):
            text = read(path, *args, **kwargs)
            if path == STATIC / "v2.css":
                text += "\n.regressao { transition: all 1s; }"
            return text

        output = io.StringIO()
        with patch.object(Path, "read_text", planted), redirect_stdout(output):
            self.assertEqual(self.verify([str(STATIC), "--base", str(BASE), "--json"]), 1)
        findings = json.loads(output.getvalue())["novos"]
        self.assertIn(("v2.css", "transition-all"), [(f["arquivo"], f["regra"]) for f in findings])


if __name__ == "__main__":
    unittest.main()
