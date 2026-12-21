"""Identidade e limites das pastas de projeto. Inspeção sob L1, sem seguir links na exclusão."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat


def canonical(path: Path) -> Path:
    return Path(os.path.normcase(os.path.realpath(path)))


def ancestors(entries: list[dict], root: Path) -> set[str]:
    """Inclui os dois PIDs se apontarem para a mesma pasta física."""
    paths = {}
    for entry in entries:
        paths.setdefault(canonical(root / entry["folder"]), set()).add(entry["id"])
    blocked = {pid for ids in paths.values() if len(ids) > 1 for pid in ids}
    for child in paths:
        for parent in child.parents:
            blocked.update(paths.get(parent, ()))
    return blocked


def ordinary_children(root: Path) -> set[str]:
    """Só irmãos reais observados nesta chamada podem dispensar realpath individual."""
    with os.scandir(root) as children:
        return {item.name for item in children if item.is_dir(follow_symlinks=False)
                and not getattr(item.stat(follow_symlinks=False), "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT}


def overlaps(path: Path, reserved) -> bool:
    candidate = canonical(path)
    for folder in reserved:
        other = canonical(folder)
        if candidate.is_relative_to(other) or other.is_relative_to(candidate):
            return True
    return False


def inside_worktree(path: Path) -> bool:
    # Uma cópia vinculada tem .git como arquivo. A principal tem um diretório.
    for parent in canonical(path).parents:
        if parent.name.casefold() == "agent_worktrees":
            return True
        try:
            (parent / ".git").lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _regular_component(path: Path) -> os.stat_result:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("ponto de reanálise na pasta do projeto")
    return info


def directory(path: Path) -> os.stat_result | None:
    """Só a ausência do último componente é uma ausência confirmada."""
    for parent in reversed(path.parents):
        _regular_component(parent)
    try:
        info = _regular_component(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError("pasta sem identidade verificável")
    return info


def check_tree(path: Path) -> None:
    pending = [path]
    while pending:
        for child in pending.pop().iterdir():
            if stat.S_ISDIR(_regular_component(child).st_mode):
                pending.append(child)


def readonly_in_quarantine(stone: dict, path: Path) -> bool:
    """Revalidar a cadeia até o arquivo sem repetir a varredura por objeto do Git."""
    staged = Path(stone["staged"])
    if staged not in path.parents or ".." in path.parts:
        return False
    try:
        folder = directory(staged)
        if folder is None or folder.st_dev != stone["dev"] or folder.st_ino != stone["ino"]:
            return False
        current = staged
        for part in path.parent.relative_to(staged).parts:
            current = current / part
            _regular_component(current)
        info = _regular_component(path)
    except ValueError:
        return False
    # chmod também alteraria o atributo nos outros nomes de um hardlink.
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY))


def quarantine_paths(stone: dict, root: Path, reference: Path) -> tuple[Path, Path]:
    """O registro pode ter sido restaurado. Nunca interpretar um caminho livre como alvo de remoção."""
    original, staged = Path(stone["original"]), Path(stone["staged"])
    prefix = f".{original.name}.pending-delete-"
    if (not original.is_absolute() or not original.name or ".." in original.parts
            or original.parent != staged.parent or not staged.name.startswith(prefix)
            or not re.fullmatch("[0-9a-f]{8}", staged.name[len(prefix):])
            or any(protected.is_relative_to(folder) for protected in (root, reference)
                   for folder in (original, staged))):
        raise ValueError("caminhos de quarentena inválidos")
    return original, staged
