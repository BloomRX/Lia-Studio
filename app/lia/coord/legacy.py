"""Pontos transitórios de _ops. O cadastro original nunca chama tick."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

from . import alethe, history, policy

REGISTRATION_SHA = "5d9eb5b8e0511fb20ceefd18e32fab44e192dde8e2047f7c881613743077ffb5"


def add(tid, cwd, mode, effort, cost, brief, deps=()):
    api = alethe.load(Path(os.environ["ALETHE_QUEUE_PY"]))
    directory = Path(os.environ["ALETHE_QUEUE_DIR"]).resolve(strict=True)
    if alethe.is_worker() or not (directory / ".queue.lock").is_file():
        raise PermissionError("cadastro reservado ao operador")
    script = Path(os.environ["DESPACHO_ORIGINAL"]).resolve(strict=True)
    source = script.read_bytes()
    if hashlib.sha256(source).hexdigest() != REGISTRATION_SHA:
        raise ValueError("adaptador original divergente")
    # Módulo privado por chamada. Reutiliza sobreposição de escrita e orçamento
    # sob a mesma trava de Queue.add, sem importar bytecode da árvore externa.
    spec = importlib.util.spec_from_file_location("cadastro_original", script)
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, str(script), "exec"), vars(module))
    module.Q = directory
    module._alethe = lambda: api
    return module.add(tid, cwd, mode, effort, cost, brief, deps)


def poll(api, directory, ids, options, dry):
    if not dry:
        alethe.execute(api, directory, "tick", apply=True, **options)
    status = alethe.execute(api, directory, "status", ids=ids)
    states = status["tasks"]
    for name in status["exhausted"]:
        states[name] = "interrupted_exhausted"
    # Prévia para o vigia. O cursor global pertence à consulta do coordenador.
    preview = alethe.execute(api, directory, "digest", **options)
    items = [item for item in preview["items"] if item.get("id") in ids]
    return states, {"items": items, "hash": history._hash(items)}


def watch(args):
    import msvcrt
    from contextlib import ExitStack

    dry = args[:1] == ["--seco"]
    if dry and len(args) < 3:
        return 2
    ids = sorted(set(args[2:] if dry else args))
    if not ids or any(not policy.ID.fullmatch(name) for name in ids):
        return 2
    api = alethe.load(Path(os.environ["ALETHE_QUEUE_PY"]))
    directory = (Path(args[1]) / "fila" if dry else Path(os.environ["ALETHE_QUEUE_DIR"])).resolve(strict=True)
    options = {} if dry else {"path": Path(os.environ["COORD_POLICY"]),
                             "allowlist": Path(os.environ["COORD_GATES"])}
    with ExitStack() as stack:
        if not dry:
            lock = directory / (".vigia-" + history._hash(ids) + ".lock")
            handle = stack.enter_context(lock.open("a+b"))
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return 3
        seen = None
        result = 0
        while ids:
            states, preview = poll(api, directory, ids, options, dry)
            if preview["items"] and preview["hash"] != seen:
                print(json.dumps(preview, sort_keys=True), flush=True)
            seen = preview["hash"]
            for name, state in states.items():
                if state not in ("running", "queued", "interrupted"):
                    if state == "missing":
                        result = 2
                    print(f"{name}:{state}", flush=True)
                    ids.remove(name)
            if ids:
                time.sleep(60)
        return result


if __name__ == "__main__":
    try:
        sys.exit(watch(sys.argv[1:]))
    except (LookupError, OSError, ValueError, RuntimeError):
        sys.exit(2)
