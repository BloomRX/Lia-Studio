"""Cada desvio roda em um processo e raiz próprios."""
from p05 import sandbox

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from app.lia import engine_process
from p05 import bench


def _wait(name):
    deadline = time.monotonic() + 8
    while not (sandbox.ROOT / name).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(name)
        time.sleep(.01)


def _watch(number, depth):
    return [*bench.BOOT, "tests/p05/test_sandbox.py", "--watch-port", str(number), str(depth)]


def watch_port(number, depth):
    if number not in sandbox.PORTS:
        raise AssertionError("porta inicial não registrada")
    if depth:
        result = subprocess.run(_watch(number, depth - 1), stderr=subprocess.PIPE, timeout=10)
        sys.stderr.buffer.write(result.stderr)
        raise SystemExit(result.returncode)
    else:
        (sandbox.ROOT / "ready").touch()
        _wait("revoked")
        with socket.socket() as client:
            client.connect_ex(("127.0.0.1", number))


def exercise(case, *args):
    if case == "N-1":
        Path(args[0]).read_bytes()
    elif case == "N-1-listdir":
        os.listdir(args[0])
    elif case.startswith("N-1-meta-"):
        operations = {"stat": os.stat, "lstat": os.lstat, "scandir": os.scandir,
                      "path_lstat": Path.lstat, "parent_lstat": Path.lstat,
                      "exists": Path.exists, "is_file": Path.is_file,
                      "is_dir": Path.is_dir, "path_exists": os.path.exists}
        operations[case.removeprefix("N-1-meta-")](Path(args[0]))
    elif case == "N-1-site":
        sandbox._path(Path(sys.base_prefix) / "Lib/site-packages/lia_agenthub/__init__.py")
    elif case == "N-2-audit":
        sys.audit("subprocess.Popen", "unlisted", ["unlisted"], None, None)
    elif case in ("N-2", "N-2-native"):
        unlisted = sandbox.ROOT / ("unlisted" + bench.SUFFIX)
        unlisted.touch()
        if case == "N-2-native":
            engine_process.start([str(unlisted)], sandbox.ROOT, engine_process.minimal_env()).close()
        else:
            subprocess.run([str(unlisted)], check=True)
    elif case == "N-3":
        with socket.socket() as reserved, socket.socket() as client:
            reserved.bind(("127.0.0.1", 0))
            client.connect(reserved.getsockname())
    elif case == "N-3-revoke":
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            number = reserved.getsockname()[1]
            with sandbox.port(number):
                child = subprocess.Popen(_watch(number, 1), stderr=subprocess.PIPE)
                _wait("ready")
            (sandbox.ROOT / "revoked").touch()
            _, errors = child.communicate(timeout=10)
            sys.stderr.buffer.write(errors)
            raise SystemExit(child.returncode)
    elif case == "N-4":
        child = subprocess.Popen([str(sandbox.ROOT / "bin" / ("godot" + bench.SUFFIX)), "--wait-fixture"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(child.pid, flush=True)
        os._exit(0)
    elif case == "N-5-child":
        env = dict(engine_process.minimal_env())
        del env["LIA_TEST_SANDBOX"]
        subprocess.run([str(sandbox.ROOT / "bin" / ("godot" + bench.SUFFIX)), "--version"],
                       env=env, check=True)
    elif case == "crash":
        from p05.fakes import Hooks
        hooks = Hooks()
        hooks.crash("persisted")
        with hooks.after(Path, "touch", "persisted"):
            (sandbox.ROOT / "checkpoint").touch()
    else:
        raise AssertionError("o bootstrap deveria ter interrompido a prova")
