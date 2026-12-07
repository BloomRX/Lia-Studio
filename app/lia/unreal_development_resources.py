"""Read-only development resource inventory for a verified local Unreal installation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from . import assets, editor_runs, godot, resource_catalog, unreal_adapter, unreal_plugins
from .engine_inspection import MAX_DESCRIPTOR_BYTES
from .storage import StorageError

_INSTALL_TOOLS = (unreal_adapter.UBT_REL, unreal_adapter.CMD_REL, unreal_adapter.EDITOR_REL)
_TEMPLATE_SECTION = "/script/gameprojectgeneration.templateprojectdefs"
_NAME = re.compile(r"[A-Za-z0-9_+.-]{1,128}\Z")
_LOCALIZED = re.compile(r'^\(\s*Language\s*=\s*"([^"\\]+)"\s*,\s*Text\s*=\s*("(?:[^"\\]|\\.)*")\s*\)$')
_VARIANT = re.compile(r'^\(\s*Name\s*=\s*"?([A-Za-z0-9_+.-]{1,128})"?\s*[,)]', re.I)
_MOUNT = re.compile(r'\bMountName\s*=\s*"?([A-Za-z0-9_+.-]{1,128})"?\s*[,)]', re.I)
_MAX_DIRECTORY_ENTRIES = 512
_MAX_ANIMATION_ENTRIES = 2048
_MAX_ANIMATION_DEPTH = 7
_MAX_LIBRARY_FOLDERS = 32
_BRIEF_LIMIT = 4
_RESOURCE_SIGNALS = {
    "templates": frozenset(("template", "templates", "starter", "modelo", "third person", "first person", "top down")),
    "animation": frozenset(("animation", "animations", "animacao", "animacoes", "motion matching", "control rig", "animgraph")),
    "plugins": frozenset(("plugin", "plugins", "enhanced input", "niagara", "metasounds", "control rig", "motion matching")),
    "source": frozenset(("engine source", "engine documentation", "codigo fonte da engine", "documentacao da engine")),
    "assets": frozenset(("assets", "asset", "fbx", "gltf", "textura", "rig")),
}
_GENERIC = frozenset(("template", "templates", "modelo", "plugin", "plugins", "animation", "animacao", "source", "engine"))
_DOCS = {
    "installation": "https://dev.epicgames.com/documentation/en-us/unreal-engine/install-unreal-engine",
    "templates": "https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-templates-reference",
    "template_descriptor": "https://dev.epicgames.com/documentation/en-us/unreal-engine/converting-a-project-to-an-unreal-engine-template",
    "animation_sample": "https://dev.epicgames.com/documentation/unreal-engine/game-animation-sample-project-in-unreal-engine",
    "content_examples": "https://dev.epicgames.com/documentation/unreal-engine/content-examples-sample-project-for-unreal-engine",
}


def _issue(issues, code, relative):
    issue = {"code": code, "path": relative.as_posix()}
    if issue not in issues:
        issues.append(issue)


def _entry(root, relative, issues):
    try:
        path = godot._local_path(root / relative)
        return path.lstat()
    except StorageError as exc:
        if not isinstance(exc.__cause__, FileNotFoundError):
            _issue(issues, "path_unavailable", relative)
    except OSError:
        _issue(issues, "path_unavailable", relative)
    return None


def _children(root, relative, issues):
    directory = _entry(root, relative, issues)
    if directory is None or not stat.S_ISDIR(directory.st_mode):
        return []
    rows = []
    try:
        with os.scandir(root / relative) as entries:
            for index, entry in enumerate(entries):
                if index == _MAX_DIRECTORY_ENTRIES:
                    _issue(issues, "directory_limit", relative)
                    return []
                item = relative / entry.name
                info = entry.stat(follow_symlinks=False)
                if (stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    _issue(issues, "path_unavailable", item)
                elif stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
                    rows.append((item, info))
    except OSError:
        _issue(issues, "path_unavailable", relative)
        return []
    current = _entry(root, relative, issues)
    if current is None or godot._signature(current) != godot._signature(directory):
        _issue(issues, "directory_changed", relative)
        return []
    return sorted(rows, key=lambda row: (str(row[0]).casefold(), str(row[0])))


def _metadata(root, relative, issues):
    info = _entry(root, relative, issues)
    if info is None:
        return None
    try:
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_DESCRIPTOR_BYTES:
            raise ValueError("invalid descriptor size or type")
        with (root / relative).open("rb") as stream:
            signature = godot._signature(info)
            if godot._signature(os.fstat(stream.fileno())) != signature:
                raise ValueError("descriptor changed")
            raw = stream.read(MAX_DESCRIPTOR_BYTES + 1)
            if len(raw) != info.st_size or godot._signature(os.fstat(stream.fileno())) != signature:
                raise ValueError("descriptor changed")
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        return raw.decode(encoding), hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError):
        _issue(issues, "invalid_descriptor", relative)
        return None


def _descriptor(root, relative, issues):
    info = _entry(root, relative, issues)
    if info is not None:
        try:
            return unreal_plugins._read_descriptor(root / relative, relative.suffix.casefold())
        except StorageError:
            _issue(issues, "invalid_descriptor", relative)
    return None


def _template_fields(text):
    active, fields = False, {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            active = line.casefold() == "[" + _TEMPLATE_SECTION + "]"
        elif active and line and line[0] not in ";#" and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if not key:
                continue
            modifier = key[0] if key[0] in "+.-!" else ""
            field = key[1:] if modifier else key
            values = fields.setdefault(field.casefold(), [])
            if modifier == "!":
                values.clear()
            elif modifier == "-":
                values[:] = [old for old in values if old != value]
            else:
                values.append(value)
    return fields


def _label(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _english(values, limit):
    for value in reversed(values):
        match = _LOCALIZED.fullmatch(value)
        if match and match[1].casefold() == "en":
            try:
                return _label(json.loads(match[2]), limit)
            except ValueError:
                continue
    return ""


def _named_matches(pattern, values):
    return sorted({match[1] for value in values for match in pattern.finditer(value)}, key=lambda name: (name.casefold(), name))


def _template_packs(root, issues):
    relative = Path("Templates/TemplateResources")
    packs = {}
    for level, info in _children(root, relative, issues):
        if stat.S_ISDIR(info.st_mode):
            for pack, pack_info in _children(root, level, issues):
                if stat.S_ISDIR(pack_info.st_mode) and _NAME.fullmatch(pack.name):
                    packs.setdefault(pack.name.casefold(), []).append(pack)
    return packs


def _templates(root, issues):
    packs = _template_packs(root, issues)
    templates, animation_content = [], set()
    for folder, info in _children(root, Path("Templates"), issues):
        if not stat.S_ISDIR(info.st_mode):
            continue
        defs = folder / "Config/TemplateDefs.ini"
        if not (metadata := _metadata(root, defs, issues)):
            continue
        text, ini_digest = metadata
        fields = _template_fields(text)
        project_paths = [path for path, entry in _children(root, folder, issues)
                         if stat.S_ISREG(entry.st_mode) and path.suffix.casefold() == ".uproject"]
        if not fields or len(project_paths) != 1 or not (project := _descriptor(root, project_paths[0], issues)):
            _issue(issues, "invalid_template", defs)
            continue
        descriptor, project_digest = project
        sources = descriptor.get("Modules", [])
        asset_types = list(dict.fromkeys(_label(name, 100) for field in fields.get("assettypes", [])
                                        for name in field.split(",") if name.strip()))[:32]
        mount_names = _named_matches(_MOUNT, [*fields.get("sharedcontentpacks", []), *fields.get("variants", [])])
        content = [pack for name in mount_names for pack in packs.get(name.casefold(), [])]
        has_animation = any("animation" in kind.casefold() for kind in asset_types)
        if has_animation:
            animation_content.add(folder / "Content")
            animation_content.update(pack / "Content" for pack in content)
        allow = fields.get("ballowprojectcreation", [""])[-1].casefold()
        templates.append({
            "id": folder.name, "name": _english(fields.get("localizeddisplaynames", []), 160) or folder.name,
            "description": _english(fields.get("localizeddescriptions", []), 380),
            "source": "installation", "descriptor": project_paths[0].as_posix(), "template_defs": defs.as_posix(),
            "project_sha256": project_digest, "template_defs_sha256": ini_digest,
            "kind": "cpp" if isinstance(sources, list) and sources else "no_cpp_modules_declared",
            "categories": list(dict.fromkeys(_label(value.strip('"'), 100) for value in fields.get("categories", [])))[:16],
            "variants": _named_matches(_VARIANT, fields.get("variants", []))[:32],
            "allows_project_creation": {"true": True, "false": False}.get(allow),
            "asset_types_declared": asset_types, "animation_declared": has_animation,
            "shared_content": [{"mount": name, "paths": [path.as_posix() for path in packs.get(name.casefold(), [])]}
                               for name in mount_names[:32]],
        })
    return templates, animation_content


def _animation(root, content_roots, issues):
    relative = Path("Engine/Content/Animation")
    engine_files = [path.as_posix() for path, info in _children(root, relative, issues)
                    if stat.S_ISREG(info.st_mode) and path.suffix.casefold() == ".uasset"]
    plugins = []
    for directory, info in _children(root, Path("Engine/Plugins/Animation"), issues):
        if not stat.S_ISDIR(info.st_mode) or not _NAME.fullmatch(directory.name):
            continue
        path = directory / (directory.name + ".uplugin")
        if item := _descriptor(root, path, issues):
            spec, digest = item
            plugins.append({"id": directory.name, "name": _label(spec.get("FriendlyName"), 160) or directory.name,
                            "descriptor": path.as_posix(), "descriptor_sha256": digest})

    libraries, remaining = [], _MAX_ANIMATION_ENTRIES
    pending = [(path, 0, False) for path in sorted(content_roots, key=lambda path: path.as_posix().casefold(), reverse=True)]
    while pending:
        directory, depth, animation_named = pending.pop()
        entries = _children(root, directory, issues)
        remaining -= len(entries)
        if remaining < 0 or len(libraries) >= _MAX_LIBRARY_FOLDERS:
            _issue(issues, "animation_scan_limit", directory)
            break
        animation_named = animation_named or directory.name.casefold() in ("anim", "anims", "animation", "animations")
        if animation_named:
            files = [path.as_posix() for path, info in entries
                     if stat.S_ISREG(info.st_mode) and path.suffix.casefold() == ".uasset"]
            if files:
                libraries.append({"path": directory.as_posix(), "uasset_files": len(files), "examples": files[:6]})
        children = [path for path, info in entries if stat.S_ISDIR(info.st_mode) and not path.name.startswith("__")]
        if depth < _MAX_ANIMATION_DEPTH:
            pending.extend((path, depth + 1, animation_named) for path in reversed(children))
        elif children:
            _issue(issues, "animation_scan_depth", directory)
    return {"engine_content_paths": engine_files, "native_plugins": plugins, "template_asset_directories": libraries}


def _local_sections(root, section, issues):
    candidate = Path("Engine") / section
    info = _entry(root, candidate, issues)
    return {"path": candidate.as_posix() if info is not None and stat.S_ISDIR(info.st_mode) else None,
            "directories": [path.as_posix() for path, info in _children(root, candidate, issues) if stat.S_ISDIR(info.st_mode)]}


def inspect_install(root):
    """Inspect a trusted adapter installation root. All returned resource paths are relative."""
    root = godot._local_path(Path(root))
    issues = []
    if not _metadata(root, unreal_adapter.VERSION_REL, issues):
        raise StorageError("descritor de versão Unreal indisponível ou inválido")
    for relative in _INSTALL_TOOLS:
        info = _entry(root, relative, issues)
        if info is None or not stat.S_ISREG(info.st_mode):
            raise StorageError("instalação Unreal vinculada indisponível ou incompleta")
    # read_install also inspects the optional UAT path. Refuse redirected paths before that read.
    prior = len(issues)
    _entry(root, unreal_adapter.UAT_REL, issues)
    if len(issues) != prior:
        raise StorageError("instalação Unreal vinculada usa redirecionamento no leitor de empacotamento")
    installation = unreal_adapter.read_install(root)
    if not installation["verified"] or not installation["version"].startswith("5."):
        raise StorageError("instalação Unreal 5.x vinculada indisponível ou incompleta")
    templates, animation_content = _templates(root, issues)
    feature_packs = [{"id": path.stem, "path": path.as_posix(), "bytes": info.st_size}
                     for path, info in _children(root, Path("FeaturePacks"), issues)
                     if stat.S_ISREG(info.st_mode) and path.suffix.casefold() == ".upack"]
    result = {
        "schema_version": 1, "status": "available", "engine": "unreal",
        "installation": {key: installation[key] for key in ("version", "changelist")},
        "templates": templates, "feature_packs": feature_packs, "source": _local_sections(root, "Source", issues),
        "documentation": {**_local_sections(root, "Documentation", issues), "official_references": dict(_DOCS)},
        "animation": _animation(root, animation_content, issues),
    }
    result["issues"] = sorted(issues, key=lambda issue: (issue["path"], issue["code"]))
    result["inventory_revision"] = unreal_plugins._digest(result)
    return result


def _catalog_animation():
    if not resource_catalog.configured():
        return {"status": "unconfigured", "searches": []}
    try:
        return {"status": "available", "searches": [
            {"text": term, **resource_catalog.search({"text": term})}
            for term in ("Game Animation Sample", "Unreal animation")
        ]}
    except StorageError:
        return {"status": "unavailable", "searches": []}


def inventory(storage, pid):
    """Resolve the bound editor, rather than accepting paths from a request or a plugin descriptor."""
    binding = editor_runs.get_config(storage, pid).get("unreal")
    if binding is None:
        return {"schema_version": 1, "status": "unlinked", "engine": "unreal", "binding_revision": None}
    exe = godot._local_path(Path(binding["executable"]))
    if len(exe.parents) < 4 or exe != exe.parents[3] / unreal_adapter.EDITOR_REL:
        raise StorageError("vincule o UnrealEditor.exe de uma instalação Unreal 5.x")
    result = inspect_install(exe.parents[3])
    return {**result, "binding_revision": binding["revision"], "catalog_animation": _catalog_animation()}


def _words(value):
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    flat = unicodedata.normalize("NFKD", spaced).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", flat))


def requested_sections(query):
    words = f" {_words(query)} "
    return {section for section, signals in _RESOURCE_SIGNALS.items() if any(f" {signal} " in words for signal in signals)}


def task_references(storage, pid, descriptor, query, sections):
    """Select stable identifiers for a worker without sending inventory prose or paths."""
    terms = frozenset(_words(query).split()) - _GENERIC
    candidates = []

    def add(kind, identifier, label, state, revision, *, fallback=False):
        if not isinstance(identifier, str) or not resource_catalog.RESOURCE_ID.fullmatch(identifier):
            return
        score = len(terms & set(_words(label).split()))
        if score or fallback:
            candidates.append((score, kind, identifier, state, revision))

    binding, install = None, None
    if sections - {"assets"}:
        try:
            saved = editor_runs.get_config(storage, pid).get("unreal")
            if saved and Path(saved["project_path"]) == descriptor:
                binding = saved
                exe = godot._local_path(Path(binding["executable"]))
                base = exe.parents[3] if len(exe.parents) >= 4 else None
                if base and exe == base / unreal_adapter.EDITOR_REL and _metadata(base, unreal_adapter.VERSION_REL, []):
                    install = unreal_adapter.read_install(base)
            else:
                spec, _ = unreal_plugins._read_descriptor(descriptor, ".uproject")
                association = spec.get("EngineAssociation")
                if isinstance(association, str) and association:
                    install = unreal_adapter._install_for(association, unreal_adapter.discover_installs())
        except (StorageError, OSError):
            pass

    if install and install["verified"]:
        root = godot._local_path(Path(install["root"]))
        issues = []
        if sections & {"templates", "animation"}:
            templates, _ = _templates(root, issues)
            for row in templates:
                if "templates" in sections or row["animation_declared"]:
                    add("template instalado", row["id"], f'{row["id"]} {row["name"]}',
                        "criação permitida pelo descritor" if row["allows_project_creation"] else "consulte os metadados de criação",
                        row["template_defs_sha256"], fallback="templates" in sections or row["animation_declared"])
        if "source" in sections:
            for name in ("Source", "Documentation"):
                if _local_sections(root, name, issues)["path"]:
                    add("diretório da instalação", f"Engine.{name}", name, "presente", None, fallback=True)
        if "plugins" in sections:
            try:
                report = (unreal_plugins.inventory(storage, pid) if binding else
                          unreal_plugins.associated_inventory(descriptor, install))
                if report.get("binding_revision") == (binding or {}).get("revision"):
                    for row in report["plugins"]:
                        state = row["editor"]["state"]
                        add("plugin Unreal", row["id"], f'{row["id"]} {row["name"]}',
                            {"enabled": "habilitado no descritor do Editor", "disabled": "desabilitado no descritor do Editor"}.get(state, "consulte a configuração efetiva"),
                            report["inventory_revision"])
            except (StorageError, OSError):
                pass
        if binding and editor_runs.get_config(storage, pid).get("unreal") != binding:
            candidates.clear()

    if "animation" in sections:
        for search in _catalog_animation()["searches"]:
            for row in search["items"]:
                add("Resource Catalog", row["resource_id"], row["name"], "verifique disponibilidade e licença", row["revision"], fallback=True)

    if sections & {"assets", "animation"}:
        try:
            for row in assets._load(storage, pid):
                if "path" in row:
                    add("asset registrado no projeto", row["id"], Path(row["path"]).stem,
                        "confirme os bytes, a autoria e a licença", row["sha256"])
                else:
                    resource = row["resource"]
                    add("recurso vinculado ao projeto", resource["resource_id"], resource["name"],
                        "confirme a revisão e a licença", resource["revision"])
        except StorageError:
            pass

    results, seen = [], set()
    ranked = sorted(candidates, key=lambda row: (-row[0], row[1], row[2].casefold(), row[2]))
    # Keep the best hit per source before adding more entries from that source.
    for distinct_kind in (True, False):
        used = set()
        for _, kind, identifier, state, revision in ranked:
            if (kind, identifier) in seen or distinct_kind and kind in used:
                continue
            seen.add((kind, identifier))
            used.add(kind)
            results.append(f"{kind} {identifier} ({state})" + (f" @{revision[:12]}" if revision else ""))
            if len(results) == _BRIEF_LIMIT:
                return results
    return results
