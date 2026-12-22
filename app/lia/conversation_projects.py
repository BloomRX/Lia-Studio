"""Só o seletor local escolhe a origem. O índice do Studio guarda os metadados à parte."""
import ctypes
import os
from pathlib import Path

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


def project(storage, body):
    creating = body.get("action") == "create"
    if creating:
        if set(body) != {"action", "name", "project_type", "start_route"}:
            raise StorageError("Informe os dados do projeto.")
        name = body["name"]
        validate_project_type(body["project_type"])
        start_routes.validate_route(body["start_route"])
        if (type(name) is not str or not 1 <= len(name) <= 120 or name != name.strip()
                or "/" in name or name.startswith(".") or not name.isprintable()):
            raise StorageError("Escolha um nome válido para a nova pasta.")
        agent_runtime.write_paths([name])
    elif body != {"action": "open"}:
        raise StorageError("Escolha criar ou abrir um projeto.")
    parent = choose_folder("Onde criar a nova pasta?" if creating else "Escolha a pasta do projeto")
    if not parent:
        return {"cancelled": True}
    folder = parent / name if creating else parent
    root = storage.projects_dir
    if (agent_runtime.boundary_problem(folder) or root.is_relative_to(folder) or folder.is_relative_to(root)
            or project_folders.inside_worktree(folder)):
        raise StorageError("Escolha uma pasta de trabalho separada dos dados do Studio e de outros repositórios.")
    if not creating:
        if project_source.repository(folder) != str(folder):
            raise StorageError("Escolha a pasta principal de um projeto Git.")
        return project_source.link(storage, {"path": str(folder)})
    try:
        folder.mkdir()
    except FileExistsError:
        raise StorageError("A pasta já existe. Escolha outro nome ou abra o projeto existente.") from None
    initialize(folder)
    descriptor, kind, _, _ = project_source.inspect_link(storage, str(folder))
    with storage.stage_lock:
        if project_source.find_link(storage, descriptor, kind):
            raise StorageError("Este projeto já foi aberto.")
        entry = storage.create_project(name, start_route=body["start_route"], project_type=body["project_type"],
                                       source={"engine": kind, "descriptor": str(descriptor)})
        return {"project_id": entry["id"], "created": True}
