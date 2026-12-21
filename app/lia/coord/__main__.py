"""Passe local do Alethe. A troca de agendamento exige operação explícita."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from . import alethe, history


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.lia.coord", description=__doc__,
                                     allow_abbrev=False)
    parser.add_argument("command", choices=("plan", "admit", "digest", "report", "ledger",
                        "status", "tick", "quota", "shadow", "activate", "rollback", "baseline", "compare"))
    parser.add_argument("--queue-py", type=Path, default=os.environ.get("ALETHE_QUEUE_PY"))
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--gate-allowlist", type=Path)
    parser.add_argument("--telemetry", type=Path, help="exportação de account/rateLimits/read")
    parser.add_argument("--reset-shadow", action="store_true")
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--id", action="append", default=[])
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="prévia sem despachar ou consumir o digest")
    mode.add_argument("--apply", action="store_true", help="efetiva a operação escolhida")
    args = parser.parse_args(argv)
    if not args.queue_py:
        parser.error("informe --queue-py ou ALETHE_QUEUE_PY")
    if args.apply and args.command in ("plan", "status", "report", "ledger", "compare"):
        parser.error("comando de leitura")
    if ((args.telemetry and args.command != "quota") or (args.id and args.command != "status")
            or (args.reset_shadow and args.command != "shadow")):
        parser.error("opções incompatíveis com o comando")
    if args.format == "markdown" and args.command != "report":
        parser.error("Markdown exige report")
    try:
        api = alethe.load(args.queue_py)
        result = alethe.execute(api, args.dir, args.command, path=args.policy,
                                allowlist=args.gate_allowlist,
                                source=args.telemetry, reset=args.reset_shadow, cycles=args.cycles, ids=args.id,
                                apply=args.apply or (args.command == "digest" and not args.dry_run))
        if sys.stdout is not None:
            print(history.markdown(result) if args.format == "markdown"
                  else json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    except PermissionError:
        print("Acesso recusado. Confira operador, sombra, lease e gatilhos de gates.", file=sys.stderr)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, RuntimeError,
            OverflowError, ET.ParseError, subprocess.SubprocessError):
        print("Falha local. Confira a distribuição, a fila, a política, a allowlist e o ledger.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
