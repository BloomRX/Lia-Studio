"""Interrompe inclusive imports transitivos durante a instalação da bancada."""
import sys


class BeforeIsolation:
    @staticmethod
    def find_spec(fullname, path, target=None):
        if fullname == "app" or fullname.startswith("app."):
            raise SystemExit("P05_EARLY_APP")


sys.meta_path.insert(0, BeforeIsolation)
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p05 import sandbox

sys.meta_path.remove(BeforeIsolation)
sandbox._main(*sys.argv[1:])
