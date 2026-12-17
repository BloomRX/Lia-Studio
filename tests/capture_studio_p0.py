"""Captura P0 isolada. Use python -B tests/capture_studio_p0.py --output PASTA_EXTERNA."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.lia.engine_process import run_command

BASE = "a66253cf2388bdc5cdfbf24ac252f6c306cb43e5"
BASE_P06 = "231d79019574033c6b6c501961ed6d82d934f3f8"
LEGACY = "f058bfc464c6a07654d7edb4b6c38df556392ac0"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Pasta exclusiva fora de worktrees")
    parser.add_argument("--legacy", action="store_true", help="Comparar com a interface anterior à P0.0")
    parser.add_argument("--check", action="store_true", help="Validar sem navegador nem capturas")
    args = parser.parse_args()
    base = LEGACY if args.legacy else BASE
    if not args.check and not args.output:
        parser.error("Informe --output com a pasta externa autorizada.")
    dest = args.output.resolve() if args.output else None
    if dest and any((parent / ".git").exists() for parent in (dest, *dest.parents)):
        parser.error("Não grave evidências em uma árvore Git.")
    # Inclui somente o ambiente de ferramentas locais. O Job supervisiona também o Chromium.
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "ComSpec", "SystemDrive", "ProgramFiles", "ProgramFiles(x86)",
        "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "NODE_PATH",
        "PLAYWRIGHT_BROWSERS_PATH") if key in os.environ}

    def git(*args):
        result = run_command([shutil.which("git"), *args], cwd=ROOT, timeout=30, env=env)
        result.check_returncode()
        return result.stdout.decode("utf-8")

    def assets(revision):
        def read(name):
            path = "app/static/" + name
            return git("show", revision + ":" + path) if revision else (ROOT / path).read_bytes().decode("utf-8")
        index = read("index.html")
        files = re.findall(r'"/static/([\w.-]+\.(?:js|css))"', index)
        return {"/": index, **{"/static/" + name: read(name) for name in files}}

    if dest:
        dest.mkdir(parents=True, exist_ok=True)
    revisions = {"antes": base, "base-p06": BASE_P06, "depois": None}
    bundle = dict(revisions=revisions, legacy=args.legacy, head=git("rev-parse", "HEAD").strip(),
                  files={name: assets(rev) for name, rev in revisions.items()})
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest, delete=False) as temp:
        json.dump(bundle, temp)
    try:
        result = run_command([shutil.which("node"), "tests/capture_studio_p0.cjs", temp.name,
                              *(["--check"] if args.check else [])], cwd=ROOT, timeout=2400, env=env)
        sys.stdout.buffer.write(result.stdout + result.stderr)
        return result.returncode
    finally:
        Path(temp.name).unlink()


if __name__ == "__main__":
    sys.exit(main())
