"""Studio host transport for the pinned Hub Asset Bank CLI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

from . import engine_process, hub_skills
from .storage import StorageError


CONSUMER = "studio-m3"
TTL = 120
REMOTE = "free-game-assets"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
GRANT_ID = re.compile(r"[0-9a-f]{32}")
CLI_ENTRY = "import sys; sys.path.insert(0, sys.argv.pop(1)); from lia_agenthub.cli import main; sys.exit(main())"
ERRORS = {
    "unauthorized": "credencial do Hub recusada",
    "not-found": "consumidor ou concessão ausente no Hub",
    "not_found": "asset ausente no Forge",
    "permission_denied": "escopo recusado pelo Hub ou pelo Forge",
    "config_invalid": "configuração do Asset Bank inválida",
    "provider_unavailable": "provedor do asset indisponível",
    "hash_mismatch": "SHA-256 do asset divergente",
    "consumption_conflict": "já existe um consumo divergente para esta configuração de importação",
    "forge_busy": "Forge ocupado",
    "forge_timeout": "Forge excedeu o prazo da operação",
}


class Gateway:
    @classmethod
    def from_host(cls):
        checkout, python, home = (Path(os.environ.get(key, "")) for key in
                                  ("LIA_STUDIO_ASSET_HUB_CHECKOUT", "LIA_STUDIO_ASSET_HUB_PYTHON",
                                   "LIA_STUDIO_ASSET_HUB_HOME"))
        if not all(path.is_absolute() for path in (checkout, python, home)):
            raise StorageError("configure o checkout, o Python e o home do Hub para o Asset Bank")
        env = engine_process.build_env()
        git = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(checkout)]
        try:
            pinned = hub_skills._lock()
            if pinned is None or not python.is_file() or not (home / "config" / "asset-bank.json").is_file():
                raise ValueError
            lock, _ = pinned
            commit = engine_process.run_command([*git, "rev-parse", "HEAD"], env=engine_process.child_env(env), timeout=5)
            status = engine_process.run_command(
                [*git, "status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--", "src"],
                env=engine_process.child_env(env), timeout=5,
            )
            if (commit.returncode or commit.stdout.strip().decode("ascii") != lock["hubCommit"]
                    or status.returncode or status.stdout or not lock["hubFiles"]
                    or any(hashlib.sha256((checkout / name).read_bytes()).hexdigest() != digest
                           for name, digest in lock["hubFiles"].items())):
                raise ValueError
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            raise StorageError("use um checkout limpo do Hub na revisão fixada e configure o Asset Bank") from None
        return cls([str(python), "-I", "-B", "-S", "-c", CLI_ENTRY, str(checkout / "src"),
                    "--home", str(home), "assets"], checkout, env)

    def __init__(self, command, cwd, env):
        self.command = command
        self.cwd = cwd
        self.env = env

    def run(self, args, payload, *, timeout):
        try:
            process = engine_process.run_command(
                [*self.command, *args], cwd=self.cwd, env=engine_process.child_env(self.env), timeout=timeout,
                input_data=json.dumps(payload, separators=(",", ":")).encode("ascii"),
            )
            reply = json.loads(process.stdout)
            if type(reply) is not dict:
                raise ValueError
            if process.returncode == 0 and reply.get("ok") is True and type(reply.get("result")) is dict:
                return reply
            code = reply.get("error", {}).get("code")
            message = ERRORS.get(code, "operação recusada pelo gateway do Hub")
        except (OSError, ValueError, AttributeError, TypeError, RuntimeError, subprocess.TimeoutExpired):
            message = "gateway do Hub indisponível ou com resposta inválida"
        raise StorageError(message)

    @contextmanager
    def approved(self, operator_token, consumer_token, scope, *, remote=False):
        args = ["grant", CONSUMER, "--scope", scope, "--ttl", str(TTL)]
        if remote:
            args.extend(["--remote", REMOTE])
        operator = {"operatorToken": operator_token}
        try:
            grant = self.run(args, operator, timeout=5)["result"].get("grantId")
        except StorageError as exc:
            raise StorageError(f"{exc}. Se emitida, a concessão expira em até {TTL} segundos.") from None
        if not isinstance(grant, str) or not GRANT_ID.fullmatch(grant):
            raise StorageError(f"concessão sem ID confirmado; aguarde a expiração em até {TTL} segundos")
        try:
            def call(op, req):
                reply = self.run(["call", "--compact"], {
                    "schemaVersion": 1, "token": consumer_token, "op": op, "req": req,
                }, timeout=60)
                if reply.get("op") != op or reply.get("truncated"):
                    raise StorageError("resposta do Hub incompleta ou incompatível com a operação")
                return reply

            yield call
        finally:
            try:
                result = self.run(["revoke", grant], operator, timeout=5)["result"]
                if result.get("grantId") != grant or result.get("revoked") is not True:
                    raise StorageError("revogação incompleta")
            except StorageError:
                raise StorageError(f"revogação sem confirmação; aguarde a expiração em até {TTL} segundos antes de repetir") from None
