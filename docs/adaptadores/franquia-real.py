"""Recebe a exportação oficial já coletada ou deriva a leitura dos recibos."""
import os
from pathlib import Path
import sys

sys.path.insert(0, os.environ["COORD_STUDIO"])
from app.lia.coord.__main__ import main
from app.lia.coord import alethe


def publicar(leituras):
    """Recebe tuplas (rótulo, diretório do perfil, instante com fuso, resposta RPC)."""
    api = alethe.load(Path(os.environ["ALETHE_QUEUE_PY"]))
    rows = {}
    for label, home, at, response in leituras:
        rows[label] = {"profile": "codex-" + api.profile_key(Path(home).resolve())[:16],
                       "observed_at": at.isoformat(), "result": response.get("result") or {}}
    return alethe.execute(api, Path(os.environ["ALETHE_QUEUE_DIR"]), "quota",
                          path=Path(os.environ["COORD_POLICY"]), source=rows, apply=True)

if __name__ == "__main__":
    raise SystemExit(main(["quota", "--apply", "--dir", os.environ["ALETHE_QUEUE_DIR"],
                           "--policy", os.environ["COORD_POLICY"], *sys.argv[1:]]))
