"""O servidor define a pasta padrão. Só o seletor local pode escolher outra."""
import ctypes
import os
from pathlib import Path
from uuid import uuid4

from . import agent_runtime, godot, project_folders, project_source, snapshot_git, start_routes
from .storage import StorageError, validate_project_type


def choose_folder(title):
    if os.name != "nt":
        raise StorageError("Abra a janela do Studio no Windows para escolher uma pasta.")
    from ctypes import wintypes as w

    class BrowseInfo(ctypes.Structure):
        _fields_ = [("owner", w.HWND), ("root", w.LPVOID), ("display", w.LPWSTR),
                    ("title", w.LPCWSTR), ("flags", w.UINT), ("callback", w.LPVOID),
                    ("param", w.LPARAM), ("image", ctypes.c_int)]

    shell, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell.SHBrowseForFolderW.restype = w.LPVOID
    shell.SHGetPathFromIDListW.argtypes = [w.LPVOID, w.LPWSTR]
    ole.CoTaskMemFree.argtypes = [w.LPVOID]
    if ole.CoInitializeEx(None, 2) < 0:
        raise StorageError("Não foi possível abrir o seletor de pastas.")
    try:
        info = BrowseInfo(title=title, flags=0x51)  # pastas locais, edição e diálogo moderno
        item = shell.SHBrowseForFolderW(ctypes.byref(info))
        if not item:
            return None
        try:
            folder = ctypes.create_unicode_buffer(260)
            if not shell.SHGetPathFromIDListW(item, folder) or not folder.value:
                raise StorageError("Escolha uma pasta local.")
            return godot._local_path(Path(folder.value))
        finally:
            ole.CoTaskMemFree(item)
    finally:
        ole.CoUninitialize()


def initialize(folder):
    # A base vazia permite criar o primeiro worktree sem incluir arquivos da pessoa.
    git = snapshot_git.output
    git(folder, "init", "--template=", "--initial-branch=main")
    tree = git(folder, "write-tree")
    base = git(folder, "-c", "commit.gpgSign=false", "-c", "user.name=Lia Studio",
               "-c", "user.email=studio@lia.local", "commit-tree", tree, "-m", "Projeto criado pelo Lia Studio")
    git(folder, "update-ref", "refs/heads/main", base, "0" * len(base))


def default_parent(storage):
    home = Path.home()
    for base in (home / "Documents", home):
        parent = base / "Projetos Lia"
        if not project_folders.overlaps(parent, [storage.projects_dir]):
            return parent
    raise StorageError("Escolha uma pasta separada dos dados do Studio.")


def reveal_folder(folder):
    """Abre um diretório pelo identificador do Explorer, sem executar uma linha de comando."""
    if os.name != "nt":
        raise StorageError("Abra a pasta pelo Studio no Windows.")
    shell, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell.ILCreateFromPathW.restype = ctypes.c_void_p
    shell.ILFree.argtypes = [ctypes.c_void_p]
    shell.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    if ole.CoInitializeEx(None, 2) < 0:
        raise StorageError("Não foi possível iniciar o Explorador de Arquivos.")
    try:
        item = shell.ILCreateFromPathW(str(folder))
        try:
            if not item or shell.SHOpenFolderAndSelectItems(item, 0, None, 0) < 0:
                raise StorageError("Não foi possível abrir a pasta. Confira se ela ainda existe.")
        finally:
            if item:
                shell.ILFree(item)
    finally:
        ole.CoUninitialize()


def project(storage, body):
    if body.get("action") == "reveal":
        if (set(body) != {"action", "project_id", "folder"} or type(body["project_id"]) is not str
                or body["folder"] not in ("source", "data")):
            raise StorageError("Escolha uma das pastas do projeto.")
        pid = body["project_id"]
        folder = project_source.source_of(storage, pid)[3] if body["folder"] == "source" else storage.project_path(pid)
        folder = godot._local_path(folder)
        if not folder.is_dir():
            raise StorageError("A pasta não está disponível.")
        reveal_folder(folder)
        return {"opened": True}
    if body == {"action": "default_folder"}:
        return {"folder": str(default_parent(storage)), "reserved_names": sorted(agent_runtime.RESERVED_DEVICE_NAMES)}
    if body == {"action": "choose_folder"}:
        parent = choose_folder("Onde criar a nova pasta?")
        if not parent:
            return {"cancelled": True}
        # A última escolha expira ao trocar de pasta ou encerrar a janela.
        ref = uuid4().hex
        with storage.stage_lock:
            storage.conversation_folder = (ref, parent)
        return {"folder": str(parent), "folder_ref": ref, "reserved_names": sorted(agent_runtime.RESERVED_DEVICE_NAMES)}
    if body.get("action") == "create":
        if "name" not in body or set(body) - {"action", "name", "project_type", "start_route", "folder_ref"}:
            raise StorageError("Informe os dados do projeto.")
        parent = None
        if "folder_ref" in body:
            with storage.stage_lock:
                ref, parent = getattr(storage, "conversation_folder", (None, None))
                if not ref or ref != body["folder_ref"]:
                    raise StorageError("Escolha a pasta novamente.")
        return create(storage, body["name"], body.get("project_type", "other"),
                      body.get("start_route", "chat"), parent=parent)
    if body != {"action": "open"}:
        raise StorageError("Escolha criar ou abrir um projeto.")
    folder = choose_folder("Escolha a pasta do projeto")
    if not folder:
        return {"cancelled": True}
    _check_folder(storage, folder)
    if project_source.repository(folder) != str(folder):
        raise StorageError("Escolha a pasta principal de um projeto Git.")
    return project_source.link(storage, {"path": str(folder)})


def _check_folder(storage, folder):
    root = storage.projects_dir
    if (agent_runtime.boundary_problem(folder) or root.is_relative_to(folder) or folder.is_relative_to(root)
            or project_folders.inside_worktree(folder)):
        raise StorageError("Escolha uma pasta de trabalho separada dos dados do Studio e de outros repositórios.")


def _prepare_default(storage):
    parent = default_parent(storage)
    _check_folder(storage, parent)
    home = godot._local_path(Path.home())
    for part in parent.relative_to(home).parts:
        child = home / part
        child.mkdir(exist_ok=True)
        home = godot._local_path(child)
    return home


def create(storage, name, project_type, start_route="chat", *, parent=None):
    """Reserva cada pasta com mkdir exclusivo, mesmo em criações simultâneas."""
    validate_project_type(project_type)
    start_routes.validate_route(start_route)
    if (type(name) is not str or not 1 <= len(name) <= 120 or name != name.strip()
            or "/" in name or name.startswith(".") or not name.isprintable()):
        raise StorageError("Escolha um nome válido para a nova pasta.")
    agent_runtime.write_paths([name])
    try:
        parent = _prepare_default(storage) if parent is None else godot._local_path(parent)
        for number in range(1, 1001):
            suffix = "" if number == 1 else f" ({number})"
            candidate = name[:120 - len(suffix)].rstrip(" .") + suffix
            agent_runtime.write_paths([candidate])
            folder = parent / candidate
            if os.path.lexists(folder):
                continue
            _check_folder(storage, folder)
            try:
                folder.mkdir()
            except FileExistsError:
                continue
            folder = godot._local_path(folder)
            break
        else:
            raise StorageError("Escolha outro nome para o projeto.")
    except OSError:
        raise StorageError("Não foi possível criar a pasta. Escolha outro local.") from None
    initialize(folder)
    return project_source.link(storage, {"path": str(folder)},
                               new_project={"project_type": project_type, "start_route": start_route})
