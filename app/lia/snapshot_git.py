"""Local Git commands for Studio materialization of worker snapshots."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from .env_contract import Profile, env_for
from . import engine_process, project_folders
from .storage import StorageError


_FILTER_KEY = re.compile(r"filter\.([A-Za-z0-9_.-]{1,80})\.(?:clean|smudge|process|required)\Z")


def command(cwd, *args, index=None, timeout=60):
    overrides = {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
    if index is not None:
        overrides["GIT_INDEX_FILE"] = str(index)
    env = env_for(Profile.GIT, os.environ, overrides)
    git = ["git", "-C", str(cwd), "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
           "-c", "submodule.recurse=false", "-c", "protocol.allow=never"]
    try:
        result = engine_process.run_command([*git, "config", "--null", "--name-only", "--get-regexp", r"^filter\."],
                                            env=env, timeout=15)
        if result.returncode not in (0, 1) or len(result.stdout) > 32_768:
            raise StorageError("não foi possível verificar os filtros Git do snapshot")
        names = set()
        for key in result.stdout.decode("ascii").split("\0"):
            if key and (match := _FILTER_KEY.fullmatch(key)):
                names.add(match[1])
            elif key and key.rpartition(".")[2] in ("clean", "smudge", "process", "required"):
                raise StorageError("filtro Git incompatível com o snapshot controlado")
        for name in sorted(names):
            for option, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
                git.extend(("-c", f"filter.{name}.{option}={value}"))
        return engine_process.run_command([*git, *args], env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
        raise StorageError("não foi possível executar o Git controlado do snapshot") from exc


def output(cwd, *args):
    result = command(cwd, *args)
    if result.returncode:
        raise StorageError("o Git recusou a operação de snapshot")
    return result.stdout.decode("utf-8", errors="replace").strip()


def checked_index(cwd):
    """O status de um gitlink populado usaria a configuração do repositório filho."""
    result = command(cwd, "--no-optional-locks", "ls-files", "-v", "--stage", "-z")
    if result.returncode:
        raise StorageError("Não foi possível conferir o índice Git.")
    entries = result.stdout.split(b"\0")
    for entry in entries:
        if entry[2:9] != b"160000 ":
            continue
        try:
            path = Path(cwd) / entry.split(b"\t", 1)[1].decode("utf-8")
            if project_folders.directory(path) is None or not any(path.iterdir()):
                continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            pass
        raise StorageError("Não é possível conferir a entrega com um submódulo preenchido ou inacessível.")
    return entries
