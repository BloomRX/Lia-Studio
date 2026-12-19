"""Own the Windows Forge gate and its Node, Python and Electron descendants."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.lia import engine_process
from app.lia.env_contract import Profile, env_for
from app.lia.storage import resolve_root


def main():
    resolve_root()
    node = shutil.which("node.exe" if os.name == "nt" else "node")
    if not node:
        print("Node.js indisponível no PATH.", file=sys.stderr)
        return 1
    argv = [str(Path(node).resolve()), str(Path(__file__).with_suffix(".cjs")), "--supervised", *sys.argv[1:]]
    env = env_for(Profile.TOOL, os.environ)
    try:
        result = engine_process.run_command(argv, cwd=ROOT, env=env, timeout=600)
    except subprocess.TimeoutExpired as exc:
        sys.stdout.buffer.write(exc.stdout or b"")
        sys.stderr.buffer.write(exc.stderr or b"")
        print("O gate excedeu 10 minutos.", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Não foi possível executar o gate supervisionado.", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return 0 if result.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
