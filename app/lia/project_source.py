"""Local project links and bounded, explicitly selected context."""
from __future__ import annotations

import hashlib
import json
import os
from itertools import islice
from pathlib import Path
import stat

from . import agent_runtime, development_resources, editor_runs, engine_inspection, godot, knowledge, unreal_adapter
from .storage import StorageError, project_revision

DOCUMENTS = (
    "PROJECT_INDEX.md", "README.md", "GDD.md", "docs/GDD.md",
    "docs/README.md", "docs/INDEX.md", "DECISIONS.md", "docs/DECISIONS.md",
    "PROJECT_BRIEF.md", "HANDOFF.md",
)
MAX_DOC_BYTES = 24 * 1024
UNRECOGNIZED = ("a pasta não contém um projeto reconhecido. Selecione a raiz de um repositório Git local "
                "ou um descritor de engine")


def _kind(path):
    if path.suffix.casefold() == ".uproject" and path.stem:
        return "unreal"
    if path.name == "project.godot":
        return "godot"
    if path.parts[-2:] == ("ProjectSettings", "ProjectVersion.txt"):
        return "unity"
    raise StorageError("selecione o descritor Unreal, Godot ou Unity")


def _check_root(storage, root):
    if agent_runtime.boundary_problem(root):
        raise StorageError("o projeto precisa estar em uma pasta local de desenvolvimento")
    if root.is_relative_to(storage.projects_dir) or storage.projects_dir.is_relative_to(root):
        raise StorageError("o projeto e o armazenamento do Studio devem estar em pastas separadas")


def _descriptor(value, storage):
    if type(value) is not str or not 1 <= len(value) <= 4096:
        raise StorageError("informe uma pasta ou descritor de engine local")
    path = godot._local_path(Path(value))
    if path.is_dir():
        try:
            entries = list(islice(path.iterdir(), 4097))
        except OSError:
            raise StorageError("caminho local ausente ou inacessível") from None
        if len(entries) > 4096:
            raise StorageError("a pasta tem muitas entradas; informe o descritor diretamente")
        matches = [item for item in entries if item.suffix.casefold() == ".uproject" or item == path / "project.godot"]
        unity = path / "ProjectSettings" / "ProjectVersion.txt"
        if unity.parent in entries:
            godot._local_path(unity.parent)
            try:
                unity.lstat()
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                raise StorageError("caminho local ausente ou inacessível") from None
            else:
                matches.append(unity)
        if not matches:
            _check_root(storage, path)
            marker = path / ".git"
            if not os.path.lexists(marker):
                raise StorageError(UNRECOGNIZED)
            godot._local_path(marker)
            if repository(path) != str(path):
                raise StorageError(UNRECOGNIZED)
            return path, "generic"
        if len(matches) > 1:
            raise StorageError("informe um descritor diretamente quando a pasta não identificar um jogo único")
        path = godot._local_path(matches[0])
    return path, _kind(path)


def _root(descriptor, kind):
    if kind == "generic":
        return descriptor
    return descriptor.parent.parent if kind == "unity" else descriptor.parent


def project_details(entry):
    """Projeção passiva do índice. A origem pode estar offline."""
    source = entry.get("source")
    descriptor = source.get("descriptor") if isinstance(source, dict) else None
    return {**entry, "description": entry.get("description", ""),
            "revision": project_revision(entry),
            "origin": descriptor if isinstance(descriptor, str) else None}


def inspect_link(storage, path):
    descriptor, kind = _descriptor(path, storage)
    root = _root(descriptor, kind)
    if kind == "generic":
        # A prévia identifica a raiz física. HEAD e alterações nos arquivos não mudam o vínculo.
        try:
            info = root.lstat()
            marker = (root / ".git").lstat()
        except OSError:
            raise StorageError("caminho local ausente ou inacessível") from None
        identity = ["generic", os.path.normcase(str(root)), info.st_dev, info.st_ino, marker.st_dev, marker.st_ino]
        return descriptor, kind, root, hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    _check_root(storage, root)
    metadata = engine_inspection.inspect_external(None, "", kind, str(descriptor), True)
    return descriptor, kind, root, metadata["sha256"]


def find_link(storage, descriptor, kind):
    source = {"engine": kind, "descriptor": str(descriptor)}
    entries = storage.list_projects()
    existing = next((entry for entry in entries if entry.get("source") == source), None)
    if existing or kind not in editor_runs.ENGINES:
        return existing
    matches = [entry for entry in entries if not entry.get("source")
               and _existing_editor_matches(storage, entry["id"], kind, descriptor)]
    if len(matches) > 1:
        raise StorageError("mais de um projeto do Studio já usa este editor; resolva o vínculo existente")
    return matches[0] if matches else None


def link(storage, body, *, expected_digest=None, new_project=None):
    if type(body) is not dict or body.keys() != {"path"}:
        raise StorageError("informe somente o caminho da pasta ou do descritor")
    descriptor, kind, root, digest = inspect_link(storage, body["path"])
    if expected_digest is not None and digest != expected_digest:
        raise StorageError("o descritor mudou durante a confirmação; gere outra prévia")
    source = {"engine": kind, "descriptor": str(descriptor)}
    with storage.stage_lock:
        if new_project is not None:
            if kind != "generic" or find_link(storage, descriptor, kind):
                raise StorageError("A pasta do projeto mudou ou já foi vinculada.")
            entry = storage.create_project(root.name, source=source, **new_project)
            return _result(entry, created=True)
        if existing := find_link(storage, descriptor, kind):
            if not existing.get("source"):
                existing = storage.bind_project_source(existing["id"], source)
            return _result(existing, created=False)
        entry = storage.create_project(root.name if kind != "unreal" else descriptor.stem,
                                       project_type="other" if kind == "generic" else "game", source=source)
        return _result(entry, created=True)


def _result(entry, *, created):
    return {"project_id": entry["id"], "created": created, "archived": entry.get("archived", False)}


def _existing_editor_matches(storage, pid, kind, descriptor):
    config = editor_runs.get_config(storage, pid).get(kind)
    return config and Path(config["project_path"]) == descriptor


def source_of(storage, pid):
    entry = storage.get_entry(pid)
    source = entry.get("source") if entry else None
    if not source:
        raise StorageError("vincule a pasta ou o descritor do projeto primeiro")
    if type(source) is not dict or source.keys() != {"engine", "descriptor"}:
        raise StorageError("vínculo de projeto inválido")
    descriptor, kind = _descriptor(source["descriptor"], storage)
    if kind != source["engine"]:
        raise StorageError("a engine do vínculo mudou")
    return entry, descriptor, kind, _root(descriptor, kind)


def _document_paths(root):
    paths = list(DOCUMENTS)
    for folder in ("docs", "decisions", "handoff"):
        try:
            directory = godot._local_path(root / folder)
            candidates = [item.relative_to(root).as_posix() for item in islice(directory.iterdir(), 64)
                          if item.suffix.casefold() == ".md" and not item.name.startswith(".")]
        except (OSError, StorageError):
            continue
        paths.extend(item for item in sorted(candidates) if item not in paths)
    return paths[:32]


def _files(root, selected):
    documents, seen = [], set()
    for relative in _document_paths(root):
        file = root / relative
        try:
            file = godot._local_path(file)
            before = file.lstat()
            if not stat.S_ISREG(before.st_mode):
                continue
            doc = {"path": relative, "bytes": before.st_size, "selected": relative in selected}
            if relative in selected:
                if before.st_size > MAX_DOC_BYTES:
                    raise StorageError("documento selecionado excede 24 KiB")
                with file.open("rb") as stream:
                    if godot._signature(os.fstat(stream.fileno())) != godot._signature(before):
                        raise StorageError("documento mudou durante a leitura")
                    raw = stream.read(MAX_DOC_BYTES + 1)
                if len(raw) != before.st_size or godot._signature(godot._local_path(file).lstat()) != godot._signature(before):
                    raise StorageError("documento mudou durante a leitura")
                doc.update(sha256=hashlib.sha256(raw).hexdigest(), content=raw.decode("utf-8-sig"))
            seen.add(relative)
            documents.append(doc)
        except (OSError, UnicodeError, StorageError):
            if relative in selected:
                raise StorageError(f"documento selecionado indisponível ou inválido: {relative}") from None
    if set(selected) - seen:
        raise StorageError("documento selecionado indisponível")
    return documents


def repository(root):
    path = unreal_adapter._git(root, "rev-parse", "--show-toplevel")
    return str(godot._local_path(Path(path))) if path else None


def knowledge_for_task(storage, pid, query, *, workspace=None, include_candidates=False):
    """Reuse the bound project and installed engine for a selective brief."""
    if not knowledge.has_match(query, include_candidates=include_candidates):
        return []
    try:
        _, descriptor, kind, root = source_of(storage, pid)
    except StorageError:
        return []
    engine_version = None
    if kind == "unreal":
        try:
            with descriptor.open("rb") as stream:
                raw = stream.read(engine_inspection.MAX_DESCRIPTOR_BYTES + 1)
            if len(raw) <= engine_inspection.MAX_DESCRIPTOR_BYTES:
                data = json.loads(raw.decode("utf-8-sig"))
                if isinstance(data, dict) and isinstance(association := data.get("EngineAssociation"), str):
                    install = unreal_adapter._install_for(association, unreal_adapter.discover_installs())
                    engine_version = install["version"] if install else None
        except (OSError, ValueError, RecursionError):
            pass  # Generic and project-specific references remain usable.
    origin = unreal_adapter._git(Path(workspace) if workspace else root, "config", "--local", "--get", "remote.origin.url")
    return knowledge.recommend(query, engine=kind, engine_version=engine_version,
                               repository=knowledge.repository_identity(origin), include_candidates=include_candidates)


def resources_for_task(storage, pid, query, *, local_preview=False):
    sections = development_resources.requested_sections(query)
    if not sections:
        return []
    try:
        _, descriptor, kind, _ = source_of(storage, pid)
        return development_resources.task_references(storage, pid, descriptor, kind, query, sections,
                                                      local_preview=local_preview)
    except (StorageError, OSError):
        pass  # An unavailable optional inventory cannot prevent a delegation.
    return []


def context(storage, pid, selected=()):
    if len(selected) > 3 or len(set(selected)) != len(selected):
        raise StorageError("selecione até três documentos da lista do projeto")
    entry, descriptor, kind, root = source_of(storage, pid)
    engine = {"id": kind, "descriptor": str(descriptor), "descriptor_sha256": None}
    if kind != "generic":
        metadata = engine_inspection.inspect_external(None, "", kind, str(descriptor), True)
        engine["descriptor_sha256"] = metadata["sha256"]
    if kind == "unreal":
        observation = unreal_adapter.inspect_project(str(descriptor))
        install = observation["engine"]
        engine.update(installation=install, targets=observation["targets"], disposable=observation["disposable"])
    elif kind == "godot":
        engine.update(candidates=godot.discover(), installation=None)
    elif kind == "unity":
        from . import app_discovery
        candidates = app_discovery.discover(True, [])["candidates"]
        engine.update(declared_version=metadata["declared_editor_version"],
                      candidates=[item for item in candidates if item["app"] == "unity"], installation=None)
    repo = str(root) if kind == "generic" else repository(root)
    git = None
    if repo:
        git = {"root": repo, "head": unreal_adapter._git(Path(repo), "rev-parse", "HEAD")}
    return {"project_id": pid, "name": entry["name"], "root": str(root), "git": git,
            "engine": engine, "documents": _files(root, selected), "context_authority": "reference"}
