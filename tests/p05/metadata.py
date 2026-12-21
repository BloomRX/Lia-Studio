"""Operações de metadados que o audit hook do CPython não cobre."""
import ctypes  # sysconfig resolve a instalação do interpretador na importação
import functools
import os
from pathlib import Path
import re
import shutil
import stat
import sys

from . import bench

_lstat = os.lstat
_readlink = os.readlink
_stdlib = tuple(Path(p).resolve() for p in sys.path if p and Path(p).is_absolute()
                and Path(p).is_relative_to(sys.base_prefix) and Path(p) != Path(sys.base_prefix))
_external = {"site-packages", "dist-packages", "lia_agenthub", "lia_agenthub.py",
             "lia-agenthub", "lia-agenthub.exe", "lia-agenthub.cmd"}


def _forbidden(path):
    return any(p.casefold() in _external or p.casefold().startswith(".p5-") for p in path.parts)


def _python_paths():
    # Resolver só o executável confiável no bootstrap. Uma junction da venv
    # pode mudar o nome usado pelo stat final de Path.resolve no Python 3.11.
    executable = Path(os.path.abspath(sys.executable))
    return {executable, Path(os.path.realpath(executable))}


_python = _python_paths()


class Paths:
    def __init__(self, root, policy, deny):
        self.root = root
        self.deny = deny
        self.tools = _python | {Path(os.path.abspath(p)) for p in (policy.node, policy.git) if p}
        self.tool_dirs = {tool.parent for tool in self.tools if not tool.is_relative_to(root)}
        if os.name == "nt":
            self.tools.update(policy.system / p for p in (
                "cmd.exe", "icacls.exe", "tar.exe", "curl.exe", "findstr.exe",
                "whoami.exe", "WindowsPowerShell/v1.0/powershell.exe"))
        self.read = (bench.REPO, *_stdlib)
        self.parents = frozenset((*root.parents, *bench.REPO.parents))
        self.tool_parents = {parent for tool in self.tools for parent in tool.parents}
        self.system = policy.system if os.name == "nt" else None
        self.commands = {name: tool for name, tool in (("git", policy.git), ("node", policy.node))}

    def godot_locations(self, locations):
        # O PATH de bench.fresh inclui Git, Node e Python apenas para executar
        # essas ferramentas. A descoberta não deve sondar seus vizinhos.
        @functools.wraps(locations)
        def candidates():
            for value, source in locations():
                if source == "PATH" and Path(value).parent in self.tool_dirs:
                    continue
                yield value, source
        return candidates

    def check(self, name, writing=False, *, unlink=False, metadata=False, follow_symlinks=True, depth=0):
        if isinstance(name, int) or name is None or name == os.devnull:
            return
        raw = os.fsdecode(name)
        if os.name == "nt" and raw.replace("/", "\\").startswith("\\\\"):
            # Não transformar UNC, dispositivos ou caminhos NT em nomes relativos ao cwd.
            if not re.match(r"^\\\\\?\\[A-Za-z]:\\", raw):
                self.deny("caminho inválido")
            raw = raw[4:]
        path = Path(os.path.abspath(raw))
        if depth > 32 or (os.name == "nt" and (":" in str(path)[2:] or path.drive.startswith("\\\\"))):
            self.deny("caminho inválido")
        if unlink:
            path = path.parent
        if path.is_relative_to(self.root):
            base = self.root
        elif not writing and not _forbidden(path):
            if metadata and path in self.tools:
                return
            base = next((p for p in self.read if path.is_relative_to(p)), None)
        else:
            base = None
        if base is None:
            self.deny("escrita" if writing else "metadados" if metadata else "leitura")

        # Só consultar componentes após a validação lexical. Validar o alvo
        # de cada link/junction antes de seguir o próximo componente.
        current = base
        parts = path.parts[len(base.parts):]
        if not follow_symlinks:
            # Verificar a cadeia até o pai. O último componente é o objeto
            # consultado, mesmo se apontar para fora da bancada.
            parts = parts[:-1]
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = _lstat(current)
            except (FileNotFoundError, NotADirectoryError):
                break
            if (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                target = current.parent / _readlink(current)
                self.check(target.joinpath(*parts[index + 1:]), writing, depth=depth + 1)
                break

    def install(self):
        which = shutil.which
        lstat = Path.lstat
        is_symlink = Path.is_symlink
        resolve = Path.resolve

        # No 3.11, pathlib usa lstat para is_symlink e stat após realpath.
        # Responder sobre os prefixos canônicos sem liberar stat, listagem
        # ou leitura dos diretórios do host.
        def symlink(path):
            return False if path in self.parents else is_symlink(path)

        def resolved(path, strict=False):
            if path == self.system:
                return path
            return resolve(path, strict=strict)

        Path.is_symlink = symlink
        Path.resolve = resolved

        def component(path):
            # Os validadores percorrem path.parents até a unidade. Representar
            # esse prefixo canônico pela própria raiz, sem consultar o host.
            if path in self.parents or path in self.tool_parents:
                caller = sys._getframe(1)
                # As fixtures de junction podem interpor Path.lstat e
                # delegar ao original para os componentes não simulados.
                if Path.lstat is not component and caller.f_back is not None:
                    caller = caller.f_back
                name = caller.f_globals.get("__name__")
                if name == "app.lia.godot":
                    target = caller.f_locals.get("path")
                    if (isinstance(target, Path) and path in target.parents
                            and (target in self.tools or target.is_relative_to(self.root))):
                        return _lstat(self.root)
                if name in ("app.lia.project_folders", "app.lia.project_folders_mutant"):
                    target = caller.f_locals.get("path")
                    if (caller.f_code.co_name == "_regular_component" and target == path
                            and path in self.root.parents):
                        return _lstat(self.root)
                if name == "app.lia.run_history" and path in self.parents:
                    return _lstat(self.root)
            if (path.name == ".git" and path.parent in self.root.parents
                    and sys._getframe(1).f_globals.get("__name__") in (
                        "app.lia.codex_transport", "app.lia.project_folders", "app.lia.project_folders_mutant")):
                # Equivale ao limite de descoberta GIT_CEILING_DIRECTORIES.
                raise FileNotFoundError
            return lstat(path)

        Path.lstat = component

        def find(command, mode=os.F_OK | os.X_OK, path=None):
            # Não sondar o diretório de um executável à procura de outro.
            # A resolução de Git e Node já ocorreu no bootstrap.
            if command in self.commands:
                tool = self.commands[command]
                search = os.environ["PATH"] if path is None else path
                if tool and Path(tool).parent in map(Path, search.split(os.pathsep)):
                    return tool
                return None
            return which(command, mode, path)

        shutil.which = find
        if hasattr(os, "listdrives"):
            # A raiz descartável não expõe volumes do host (Python 3.12+).
            os.listdrives = lambda: []

        def guarded(original, attr):
            @functools.wraps(original)
            def call(path=None, *args, **kwargs):
                directory = kwargs.get("dir_fd")
                checked = path
                if directory is not None and not os.path.isabs(path):
                    checked = Path(_readlink(f"/proc/self/fd/{directory}")) / os.fsdecode(path)
                if attr in ("islink", "isjunction") and Path(os.fsdecode(checked)) in self.parents:
                    # storage valida todos os ancestrais até a unidade. As
                    # raízes canônicas já foram resolvidas pelo executor.
                    return False
                if attr == "realpath" and Path(os.fsdecode(checked)) == self.system:
                    # O launcher de icacls normaliza o cwd antes de substituí-lo.
                    return os.fspath(path)
                follow = (attr not in ("lstat", "islink", "isjunction", "lexists", "readlink")
                          and kwargs.get("follow_symlinks", True))
                self.check(checked if checked is not None else ".", metadata=True, follow_symlinks=follow)
                return original(path, *args, **kwargs)
            return call

        # Windows usa atalhos nativos para exists/isfile, inclusive no
        # pathlib. No POSIX, os.path já delega para os.stat/os.lstat.
        for attr in ("stat", "lstat", "scandir", "listdir", "access", "readlink"):
            setattr(os, attr, guarded(getattr(os, attr), attr))
        for attr in ("exists", "lexists", "isfile", "isdir", "islink", "isjunction", "realpath",
                     "ismount", "isdevdrive"):
            if hasattr(os.path, attr):
                setattr(os.path, attr, guarded(getattr(os.path, attr), attr))
