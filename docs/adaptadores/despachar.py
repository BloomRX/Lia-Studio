"""Interface add compatível. Configure DESPACHO_ORIGINAL com a cópia homologada."""
import os
import sys

sys.path.insert(0, os.environ["COORD_STUDIO"])
from app.lia.coord.legacy import add

__all__ = ["add"]
