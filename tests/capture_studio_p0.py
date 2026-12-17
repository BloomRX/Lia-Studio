"""Captura P0 isolada. Use python -B tests/capture_studio_p0.py [--check]."""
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

BASE = "f058bfc464c6a07654d7edb4b6c38df556392ac0"


def main():
    # Inclui somente o ambiente de ferramentas locais. O Job supervisiona também o Chromium.
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "ComSpec", "SystemDrive", "ProgramFiles", "ProgramFiles(x86)",
        "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "NODE_PATH",
        "PLAYWRIGHT_BROWSERS_PATH") if key in os.environ}

    def git(*args):
        result = run_command([shutil.which("git"), *args], cwd=ROOT, timeout=30, env=env)
        result.check_returncode()
        return result.stdout.decode("utf-8")

    def assets(before):
        def read(name):
            path = "app/static/" + name
            return git("show", BASE + ":" + path) if before else (ROOT / path).read_bytes().decode("utf-8")
        index = read("index.html")
        files = re.findall(r'"/static/([\w.-]+\.(?:js|css))"', index)
        return {"/": index, **{"/static/" + name: read(name) for name in files}}

    dest = ROOT / "evidencias"
    dest.mkdir(exist_ok=True)
    bundle = dict(base=BASE, head=git("rev-parse", "HEAD").strip(), antes=assets(True), depois=assets(False))
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest, delete=False) as temp:
        json.dump(bundle, temp)
    try:
        result = run_command([shutil.which("node"), "tests/capture_studio_p0.cjs", temp.name,
                              *sys.argv[1:]], cwd=ROOT, timeout=2400, env=env)
        sys.stdout.buffer.write(result.stdout + result.stderr)
        return result.returncode
    finally:
        Path(temp.name).unlink()


if __name__ == "__main__":
    sys.exit(main())
