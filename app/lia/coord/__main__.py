"""Passe local do Alethe. A troca de agendamento exige operação explícita."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from .. import coordination_profiles, godot, local_server
from ..kernel import KernelError
from ..storage import ROLES_FILE, Storage, StorageError
from . import alethe, history, policy

STUDIO = ("accounts-export", "roles-get", "roles-put", "roles-recover")
PROJECTION = ("accounts-migrate", "accounts-derive", "accounts-check")


def studio_command(args):
    root = godot._local_path(args.studio)
    if args.command in ("accounts-export", "roles-get"):
        store = Storage(root, create=False)
        if args.command == "accounts-export":
            return coordination_profiles.export(store, alethe._clock())
        return coordination_profiles.preferences(store, probe_local=args.probe_local)
    if not args.apply or alethe.is_worker():
        raise PermissionError("alteração reservada ao operador")
    data = None
    if args.command == "roles-put":
        raw = sys.stdin.read(262145)
        if len(raw) > 262144:
            raise ValueError("preferências excedem o limite")
        data = json.loads(raw, object_pairs_hook=policy._unique)
        if type(data) is not dict:
            raise ValueError("preferências inválidas")
    with local_server.claim(root, ("127.0.0.1", 0)):
        store = Storage(root, create=False)
        if args.command == "roles-recover":
            with store.kernel.request():
                store.recover_json(ROLES_FILE, confirm=True)
        return coordination_profiles.preferences(store, data, probe_local=args.probe_local)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.lia.coord", description=__doc__,
                                     allow_abbrev=False)
    parser.add_argument("command", choices=("plan", "admit", "digest", "report", "ledger", "processes",
                        "status", "tick", "quota", "shadow", "activate", "rollback", "baseline", "compare",
                        *STUDIO, *PROJECTION))
    parser.add_argument("--queue-py", type=Path, default=os.environ.get("ALETHE_QUEUE_PY"))
    parser.add_argument("--dir", type=Path)
    parser.add_argument("--studio", type=Path, help="raiz absoluta do armazenamento do Studio")
    parser.add_argument("--probe-local", action="store_true", help="consultar a lista local do Ollama")
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--gate-allowlist", type=Path)
    parser.add_argument("--telemetry", type=Path, help="exportação de account/rateLimits/read")
    parser.add_argument("--reset-shadow", action="store_true")
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--id", action="append", default=[])
    parser.add_argument("--pid", type=int, help="um único processo a conferir")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="prévia sem despachar ou consumir o digest")
    mode.add_argument("--apply", action="store_true", help="efetiva a operação escolhida")
    args = parser.parse_args(argv)
    if args.command not in STUDIO and (not args.queue_py or not args.dir):
        parser.error("informe --dir e --queue-py ou ALETHE_QUEUE_PY")
    if args.command in STUDIO + PROJECTION and (not args.studio or not args.studio.is_absolute()):
        parser.error("informe --studio com caminho absoluto")
    if args.studio and args.command not in STUDIO + PROJECTION:
        parser.error("o passe usa o armazenamento conferido por accounts-migrate")
    if args.probe_local and args.command not in ("roles-get", "roles-put"):
        parser.error("consulta local exclusiva das preferências")
    if args.apply and args.command in ("plan", "status", "report", "ledger", "compare",
                                      "accounts-check", "accounts-export", "roles-get"):
        parser.error("comando de leitura")
    if args.command == "processes" and args.apply and (not args.policy or args.pid is None):
        parser.error("encerramento exige --policy e --pid")
    if ((args.telemetry and args.command != "quota") or (args.id and args.command != "status")
            or (args.pid is not None and (args.command != "processes" or not 4 < args.pid <= 0xffffffff))
            or (args.reset_shadow and args.command != "shadow")):
        parser.error("opções incompatíveis com o comando")
    if args.format == "markdown" and args.command != "report":
        parser.error("Markdown exige report")
    try:
        if args.command in STUDIO:
            result = studio_command(args)
        else:
            api = alethe.load(args.queue_py)
            result = alethe.execute(api, args.dir, args.command, path=args.policy, studio=args.studio,
                                    allowlist=args.gate_allowlist, pid=args.pid,
                                    source=args.telemetry, reset=args.reset_shadow, cycles=args.cycles, ids=args.id,
                                    apply=args.apply or (args.command == "digest" and not args.dry_run))
        if sys.stdout is not None:
            print(history.markdown(result) if args.format == "markdown"
                  else json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    except PermissionError:
        print("Acesso recusado. Confira operador, sombra, lease e gatilhos de gates.", file=sys.stderr)
    except (StorageError, KernelError, OSError, ValueError, TypeError, LookupError, AttributeError, RuntimeError,
            OverflowError, ET.ParseError, subprocess.SubprocessError):
        print("Falha local. Confira o armazenamento, a projeção de contas, a distribuição, a fila e a política.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
