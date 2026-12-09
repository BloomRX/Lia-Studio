"""Local plugin inventory and confirmed activation in disposable Unreal projects."""
from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from . import editor_runs, godot, unreal_adapter
from .engine_inspection import MAX_DESCRIPTOR_BYTES
from .storage import StorageError

PROFILE = {
    "id": "unreal-ai-editor",
    "version": 1,
    "name": "Desenvolvimento com IA no Unreal Editor",
    "plugins": ["ModelContextProtocol", "AllToolsets", "ToolsetRegistry", "PythonScriptPlugin"],
}
TARGETS = {"editor": ("Editor", "Development"), "shipping": ("Game", "Shipping")}
ID = re.compile(r"[A-Za-z0-9_+.-]{1,128}\Z")
JSON_STRING_OR_TRAILING_COMMA = re.compile(r'"(?:[^"\\]|\\.)*"|,(?=\s*[}\]])')
MAX_SCAN_ENTRIES = 20_000
MAX_SCAN_DEPTH = 12
MAX_SCAN_BYTES = 64 * 1024 ** 2
MAX_SELECTION = 20


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _descriptor_bytes(path, suffix):
    path = godot._local_path(path)
    try:
        info = path.lstat()
        if path.suffix.casefold() != suffix or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_DESCRIPTOR_BYTES:
            raise ValueError("formato ou tamanho inválido")
        with path.open("rb") as stream:
            raw = stream.read(MAX_DESCRIPTOR_BYTES + 1)
        if len(raw) != info.st_size or godot._signature(info) != godot._signature(path.lstat()):
            raise ValueError("descritor mudou durante a leitura")
        return raw
    except (OSError, ValueError) as exc:
        raise StorageError("descritor de engine ou plugin ilegível, inválido ou alterado") from exc


def _read_descriptor(path, suffix):
    raw = _descriptor_bytes(path, suffix)
    try:
        text = raw.decode("utf-8-sig")
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            # Unreal accepts trailing commas in shipped descriptors. Leave strings intact.
            value = json.loads(JSON_STRING_OR_TRAILING_COMMA.sub(
                lambda token: "" if token[0] == "," else token[0], text))
        if type(value) is not dict or type(value.get("FileVersion")) is not int or value["FileVersion"] < 1:
            raise ValueError("descritor inválido")
        return value, hashlib.sha256(raw).hexdigest()
    except (ValueError, RecursionError) as exc:
        raise StorageError("descritor de engine ou plugin ilegível, inválido ou alterado") from exc


def _issue(issues, code, message, plugin=None):
    issues.append({"code": code, "message": message, **({"plugin": plugin} if plugin else {})})


def _scan_roots(engine, project, descriptor, issues):
    yield engine, engine / "Engine" / "Plugins", "engine"
    yield project, project / "Plugins", "project"
    yield project, project / "Mods", "project"
    extra = descriptor.get("AdditionalPluginDirectories", [])
    if not isinstance(extra, list) or len(extra) > 32:
        _issue(issues, "additional_uninspected", "Diretórios adicionais inválidos ou acima do limite.")
        return
    for value in extra:
        if not isinstance(value, str) or not 0 < len(value) <= 4096:
            _issue(issues, "additional_uninspected", "Diretório adicional inválido.")
            continue
        candidate = project / value
        try:
            if candidate == project or not candidate.is_relative_to(project) or ".." in candidate.parts:
                raise StorageError("fora da raiz")
            candidate = godot._local_path(candidate)
            if not candidate.is_dir():
                raise StorageError("fora da raiz")
        except (StorageError, ValueError):
            _issue(issues, "additional_uninspected", "Diretório adicional ausente, redirecionado ou fora do projeto vinculado.")
            continue
        yield project, candidate, "additional"


def _scan(engine, project, descriptor, issues):
    found = defaultdict(list)
    scanned = set()
    remaining = MAX_SCAN_ENTRIES
    remaining_bytes = MAX_SCAN_BYTES
    for base, root, source in _scan_roots(engine, project, descriptor, issues):
        try:
            root.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            _issue(issues, "scan_unreadable", "Uma raiz de plugins está inacessível.")
            continue
        try:
            godot._local_path(root)
        except StorageError:
            _issue(issues, "scan_redirected", "Uma raiz de plugins usa redirecionamento e foi ignorada.")
            continue
        pending = [(root, 0)]
        while pending:
            directory, depth = pending.pop()
            if directory in scanned:
                continue
            scanned.add(directory)
            children, files = [], []
            try:
                with os.scandir(directory) as it:
                    for child in it:
                        if remaining == 0:
                            _issue(issues, "scan_limit", "O inventário atingiu o limite de entradas examinadas.")
                            return found
                        remaining -= 1
                        info = child.stat(follow_symlinks=False)
                        path = Path(child.path)
                        if (stat.S_ISLNK(info.st_mode)
                            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                            _issue(issues, "scan_redirected", "Uma entrada redirecionada foi ignorada no inventário.")
                        elif stat.S_ISDIR(info.st_mode):
                            children.append(path)
                        elif path.suffix.casefold() == ".uplugin" and stat.S_ISREG(info.st_mode):
                            files.append((path, info.st_size))
            except OSError:
                _issue(issues, "scan_unreadable", "Uma pasta de plugins está inacessível.")
            if not files:
                if children and depth == MAX_SCAN_DEPTH:
                    _issue(issues, "scan_depth", "Uma pasta excedeu o limite de profundidade do inventário.")
                else:
                    pending.extend((path, depth + 1) for path in children)
            for path, size in files:
                if size > remaining_bytes:
                    _issue(issues, "scan_limit", "O inventário atingiu o limite de bytes examinados.")
                    return found
                remaining_bytes -= size
                if not ID.fullmatch(path.stem):
                    _issue(issues, "invalid_plugin", "Um descritor tem identificador de plugin incompatível.")
                    continue
                location = "marketplace" if source == "engine" and path.relative_to(root).parts[0].casefold() == "marketplace" else source
                value, digest = None, None
                try:
                    value, digest = _read_descriptor(path, ".uplugin")
                except StorageError:
                    _issue(issues, "invalid_plugin", "Descritor de plugin inválido ou inacessível.", path.stem)
                if value and value.get("bIsPluginExtension", value.get("IsPluginExtension")) is True:
                    _issue(issues, "platform_extension", "Uma extensão de plataforma exige inspeção do editor.", path.stem)
                    continue
                found[path.stem.casefold()].append((path.stem, location, path.relative_to(base).as_posix(), value, digest))
    return found


def _strings(raw, field):
    values = raw.get(field, [])
    if type(values) is not list or any(type(value) is not str or not value for value in values):
        raise ValueError(field)
    return {value.casefold() for value in values}


def _supports_platform(raw):
    supported = _strings(raw, "SupportedTargetPlatforms")
    return "win64" in supported or (not supported and raw.get("HasExplicitPlatforms") is not True)


def _applies(raw, context):
    target, config = TARGETS[context]
    for prefix, legacy, value in (("Platform", "Platforms", "win64"), ("Target", "Targets", target.casefold()),
                                  ("TargetConfiguration", "TargetConfigurations", config.casefold())):
        allow = _strings(raw, prefix + "AllowList" if prefix + "AllowList" in raw else "Whitelist" + legacy)
        deny = _strings(raw, prefix + "DenyList" if prefix + "DenyList" in raw else "Blacklist" + legacy)
        if value in deny or (value not in allow and (allow or (prefix == "Platform" and raw.get("HasExplicitPlatforms") is True))):
            return False
    return _supports_platform(raw)


def _references(raw, issues, plugin=None):
    entries = raw.get("Plugins", [])
    refs = {}
    if not isinstance(entries, list):
        _issue(issues, "invalid_references", "Lista de referências a plugins inválida.", plugin)
        return refs
    for entry in entries:
        if (type(entry) is not dict or type(entry.get("Name")) is not str or not ID.fullmatch(entry["Name"])
                or type(entry.get("Enabled")) is not bool or type(entry.get("Optional", False)) is not bool
                or ("Version" in entry and type(entry["Version"]) is not int)):
            _issue(issues, "invalid_references", "Uma referência a plugin é inválida.", plugin)
            continue
        key = entry["Name"].casefold()
        if key in refs:
            _issue(issues, "duplicate_reference", "Há mais de uma referência declarada para este plugin.", entry["Name"])
        else:
            refs[key] = entry
    return refs


def _label(value, default=""):
    return " ".join(value.split())[:160] if isinstance(value, str) else default


def _plugin_catalog(found, project_refs, issues):
    records, dependencies, specs = {}, {}, {}
    names = {key: value["Name"] for key, value in project_refs.items()}
    for key, candidates in sorted(found.items()):
        plugin_id, source, path, spec, digest = min(candidates, key=lambda row: (row[1], row[2]))
        if len(candidates) > 1:
            _issue(issues, "duplicate_plugin", "Mais de um descritor local tem este identificador.", plugin_id)
            records[key] = {"id": plugin_id, "source": "ambiguous",
                            "locations": sorted(row[2] for row in candidates)}
            continue
        records[key] = {"id": plugin_id, "source": source, "descriptor": path, "descriptor_sha256": digest}
        if spec is None:
            continue
        specs[key] = spec
        refs = _references(spec, issues, plugin_id)
        dependencies[key] = refs
        names.update({ref: value["Name"] for ref, value in refs.items()})
        modules = spec.get("Modules", [])
        records[key].update(
            name=_label(spec.get("FriendlyName"), plugin_id),
            version=_label(spec.get("VersionName"), str(spec["Version"]) if type(spec.get("Version")) is int else ""),
            marketplace_listed=bool(_label(spec.get("MarketplaceURL"))),
            module_types=sorted({_label(module.get("Type")) for module in modules
                                 if isinstance(module, dict) and _label(module.get("Type"))}) if isinstance(modules, list) else [],
            enabled_by_default=spec["EnabledByDefault"] if type(spec.get("EnabledByDefault")) is bool else None,
        )
    for key, name in sorted(names.items()):
        records.setdefault(key, {"id": name, "source": "missing"})
    return records, specs, dependencies


def _state(state, reason):
    return {"state": state, "reason": reason}


def _initial(record, spec, reference, suppress_defaults, context):
    source = record["source"]
    if source == "missing":
        return _state("missing", "Descritor ausente nas raízes examinadas.")
    if source == "ambiguous":
        return _state("ambiguous", "O inventário encontrou mais de um descritor.")
    if spec is None:
        return _state("unknown", "Descritor ilegível.")
    try:
        if not _supports_platform(spec):
            return _state("excluded", "O descritor não inclui Win64.")
        if reference:
            if not _applies(reference, context):
                return _state("excluded", "A referência do projeto exclui este alvo.")
            if not reference["Enabled"]:
                return _state("disabled", "Desativado na referência do projeto.")
            if "Version" in reference and reference["Version"] != spec.get("Version"):
                return _state("blocked", "A versão pedida pelo projeto difere do descritor encontrado.")
            return _state("enabled", "Habilitado na referência do projeto.")
        project_plugin = source in ("project", "additional")
        default = spec.get("EnabledByDefault", project_plugin)
        if type(default) is not bool:
            return _state("unknown", "EnabledByDefault incompatível no descritor.")
        if default and (project_plugin or not suppress_defaults):
            return _state("enabled", "Habilitado pelo padrão do descritor ou da origem do plugin.")
        return _state("disabled", "Sem ativação aplicável ao alvo.")
    except ValueError:
        return _state("unknown", "Filtros de plataforma ou do alvo inválidos.")


def _dependency_applies(reference, context):
    try:
        return reference["Enabled"] and _applies(reference, context)
    except ValueError:
        return None


def _target_states(records, specs, refs, dependencies, suppress_defaults, context):
    states = {key: _initial(record, specs.get(key), refs.get(key), suppress_defaults, context)
              for key, record in records.items()}
    queue = deque(key for key, item in states.items() if item["state"] == "enabled")
    required_by = defaultdict(set)
    blocked = {}
    while queue:
        owner = queue.popleft()
        for key, ref in dependencies.get(owner, {}).items():
            applies = _dependency_applies(ref, context)
            if applies is False:
                continue
            state = states[key]["state"]
            available = applies and state in ("enabled", "disabled") and (
                "Version" not in ref or ref["Version"] == specs[key].get("Version"))
            if not available:
                if not ref.get("Optional"):
                    blocked[owner] = ref["Name"]
                continue
            if not ref.get("Optional"):
                required_by[key].add(owner)
            if state == "disabled":
                if key in refs:
                    if not ref.get("Optional"):
                        blocked[owner] = ref["Name"]
                else:
                    states[key] = _state("enabled", "Dependência declarada de " + records[owner]["id"] + ".")
                    queue.append(key)
    queue.extend(blocked)
    while queue:
        key = queue.popleft()
        for owner in sorted(required_by[key]):
            if owner not in blocked:
                blocked[owner] = records[key]["id"]
                queue.append(owner)
    states.update({key: _state("blocked", "Dependência obrigatória inconclusiva ou indisponível: " + name + ".")
                   for key, name in blocked.items()})
    return states


def _snapshot(storage, pid):
    return _inspect_configuration(editor_runs.get_config(storage, pid).get("unreal"))


def _inspect_configuration(config):
    response = {"schema_version": 1, "engine": "unreal", "status": "unlinked", "plugins": [], "issues": []}
    if config is None:
        return response, None
    exe = godot._local_path(Path(config["executable"]))
    if len(exe.parents) < 4 or exe != exe.parents[3] / unreal_adapter.EDITOR_REL:
        raise StorageError("vincule um UnrealEditor.exe da instalação Unreal 5.x")
    base = exe.parents[3]
    version_file = godot._local_path(base / unreal_adapter.VERSION_REL)
    if not version_file.is_file() or not 0 < version_file.stat().st_size <= MAX_DESCRIPTOR_BYTES:
        raise StorageError("descritor de versão Unreal ilegível ou acima do limite")
    installation = unreal_adapter.read_install(base)
    if not installation["verified"] or not installation["version"].startswith("5."):
        raise StorageError("instalação Unreal 5.x vinculada indisponível ou incompleta")
    path = godot._local_path(Path(config["project_path"]))
    descriptor, project_digest = _read_descriptor(path, ".uproject")
    issues = response["issues"]
    found = _scan(base, path.parent, descriptor, issues)
    project_refs = _references(descriptor, issues)
    records, specs, dependencies = _plugin_catalog(found, project_refs, issues)
    suppress_defaults = descriptor.get("DisableEnginePluginsByDefault") is True
    states = {context: _target_states(records, specs, project_refs, dependencies, suppress_defaults, context)
              for context in TARGETS}
    for key, record in records.items():
        record.setdefault("name", record["id"])
        record.setdefault("version", "")
        record.setdefault("descriptor", None)
        record["project_reference"] = project_refs.get(key, {}).get("Enabled")
        record.update({context: status[key] for context, status in states.items()})
        record["dependencies"] = [
            {"id": entry["Name"], "optional": entry.get("Optional", False),
             **{context: _dependency_applies(entry, context) for context in TARGETS}}
            for _, entry in sorted(dependencies.get(key, {}).items())
        ]
    issues[:] = [json.loads(item) for item in sorted({json.dumps(issue, ensure_ascii=True, sort_keys=True) for issue in issues})]
    revision = _digest([config["revision"], project_digest, installation["version"], installation["changelist"],
                        sorted((key, sorted((row[1], row[2], row[4] or "") for row in candidates))
                               for key, candidates in found.items()), issues])
    return ({**response, "status": "available", "binding_revision": config["revision"], "inventory_revision": revision,
             "installation": installation,
             "project": {"name": path.stem, "descriptor": path.name, "mode": "fixture" if config["disposable"] else "r0"},
             "plugins": [records[key] for key in sorted(records)], "profile": PROFILE},
            (records, specs, project_refs, dependencies, suppress_defaults, path, project_digest))


def inventory(storage, pid):
    return _snapshot(storage, pid)[0]


def _associated_snapshot(descriptor, installation):
    base = Path(installation["root"])
    return _inspect_configuration({"executable": str(base / unreal_adapter.EDITOR_REL),
                                   "project_path": str(descriptor), "revision": None,
                                   "disposable": editor_runs.is_unreal_fixture(descriptor.parent)})


def associated_inventory(descriptor, installation):
    """Read plugin states from a detected association without storing an editor binding."""
    return _associated_snapshot(descriptor, installation)[0]


def associated_profile(descriptor, installation):
    snapshot = _associated_snapshot(descriptor, installation)
    inventory = snapshot[0]
    request = {"binding_revision": inventory["binding_revision"], "inventory_revision": inventory["inventory_revision"],
               "profile": PROFILE["id"]}
    return _plan(None, None, request, snapshot=snapshot)[0]


def compare_editor(snapshot, enabled):
    estimates = {item["id"].casefold(): item for item in snapshot["plugins"]}
    observed = {name.casefold() for name in enabled}
    comparison = {"observed_only": [], "estimated_only": [], "indeterminate": []}
    for name in enabled:
        item = estimates.get(name.casefold())
        state = item["editor"]["state"] if item else "unknown"
        if state in ("disabled", "excluded"):
            comparison["observed_only"].append(name)
        elif state != "enabled":
            comparison["indeterminate"].append(name)
    comparison["estimated_only"] = [item["id"] for key, item in estimates.items()
                                    if key not in observed and item["editor"]["state"] == "enabled"]
    return comparison


def _selected_dependencies(catalog, selected, editor):
    pending = deque(selected)
    required = dict.fromkeys(selected, True)
    while pending:
        owner = pending.popleft()
        for dependency in catalog[owner]["dependencies"]:
            key = dependency["id"].casefold()
            if dependency["editor"] is False:
                continue
            mandatory_path = required[owner] and not dependency["optional"]
            if key in required and (required[key] or not mandatory_path):
                continue
            required[key] = mandatory_path
            if editor[key]["state"] == "enabled":
                pending.append(key)
    return [{"id": catalog[key]["id"], "state": editor[key]["state"], "optional": not required[key]}
            for key in sorted(required.keys() - set(selected))]


def plan(storage, pid, data):
    return _plan(storage, pid, data)[0]


def _plan(storage, pid, data, *, snapshot=None):
    if type(data) is not dict or set(data) not in (
        {"binding_revision", "inventory_revision", "profile"}, {"binding_revision", "inventory_revision", "plugin_ids"},
    ):
        raise StorageError("informe a revisão do vínculo, do inventário e o perfil ou seleção de plugins")
    profile = data.get("profile")
    if "profile" in data and profile != PROFILE["id"]:
        raise StorageError("perfil de plugins desconhecido")
    values = PROFILE["plugins"] if profile else data["plugin_ids"]
    if (type(values) is not list or not 1 <= len(values) <= MAX_SELECTION
            or any(type(item) is not str or not ID.fullmatch(item) for item in values)
            or len({item.casefold() for item in values}) != len(values)):
        raise StorageError("selecione de 1 a 20 identificadores de plugins distintos")
    snapshot, model = snapshot or _snapshot(storage, pid)
    if (snapshot["status"] != "available" or data["binding_revision"] != snapshot["binding_revision"]
            or data["inventory_revision"] != snapshot["inventory_revision"]):
        raise StorageError("inventário ou vínculo mudou; atualize antes de preparar a prévia")
    catalog, specs, refs, dependencies, suppress_defaults, path, project_digest = model
    planned_refs = refs.copy()
    selected, changes, blockers, existing_shipping = [], [], [], []
    for plugin_id in sorted(values, key=str.casefold):
        key = plugin_id.casefold()
        item = catalog.get(key)
        if item is None or item["editor"]["state"] in ("missing", "ambiguous", "excluded", "unknown"):
            blockers.append({"id": plugin_id, "message": item["editor"]["reason"] if item else "Plugin ausente no inventário."})
            continue
        selected.append(key)
        enabled_in_shipping = item["shipping"]["state"] == "enabled"
        restrict_default = profile and enabled_in_shipping and key not in refs
        if item["editor"]["state"] == "disabled" or restrict_default:
            reason = ("Limitar ao Editor o padrão que também habilita o plugin em Shipping."
                      if restrict_default else "Habilitar para o alvo Editor.")
            changes.append({"id": item["id"], "reason": reason, "target_allow_list": ["Editor"]})
            planned_refs[key] = {**refs.get(key, {}), "Name": item["id"], "Enabled": True, "TargetAllowList": ["Editor"]}
        elif enabled_in_shipping:
            existing_shipping.append(item["id"])
    editor = _target_states(catalog, specs, planned_refs, dependencies, suppress_defaults, "editor")
    for key in selected:
        if editor[key]["state"] != "enabled":
            blockers.append({"id": catalog[key]["id"], "message": editor[key]["reason"]})
    if changes:
        shipping = _target_states(catalog, specs, planned_refs, dependencies, suppress_defaults, "shipping")
        for key, item in catalog.items():
            if item["shipping"]["state"] == "enabled" and shipping[key]["state"] == "blocked":
                blockers.append({"id": item["id"], "message": "Possível impacto em Shipping. " + shipping[key]["reason"]})
    if any(issue["code"] in ("scan_limit", "scan_depth", "invalid_references", "duplicate_reference")
           for issue in snapshot["issues"]):
        blockers.append({"id": "inventário", "message": "Há referências inválidas, duplicadas ou uma busca incompleta."})
    apply_blockers = []
    if snapshot["project"]["mode"] != "fixture":
        apply_blockers.append("Projeto em R0. A aplicação exige uma fixture descartável.")
    if any(issue["code"] in ("scan_redirected", "scan_unreadable", "additional_uninspected", "platform_extension")
           for issue in snapshot["issues"]):
        apply_blockers.append("Há diretórios ou extensões não inspecionados no inventário.")
    report = {
        "status": "blocked" if blockers else "ready" if changes else "no_changes",
        "profile": profile, "profile_version": PROFILE["version"] if profile else None,
        "changes": sorted(changes, key=lambda item: item["id"].casefold()), "blockers": blockers,
        "dependencies": _selected_dependencies(catalog, selected, editor),
        "affected_files": [snapshot["project"]["descriptor"]] if changes else [],
        "restart_required": bool(changes),
        "can_apply": bool(changes and not blockers and not apply_blockers),
        "apply_blockers": apply_blockers,
        "risks": [
            "A prévia preserva as configurações existentes. Novas referências ficam limitadas ao alvo Editor.",
            "O inventário é estático. Overrides de target, caminhos externos e o editor podem mudar o resultado.",
            "Confira dependências e o pacote Shipping com UBT antes de distribuir. Origem local não confirma licença.",
            *(["Referências existentes podem incluir estes plugins em Shipping: " + ", ".join(existing_shipping) + "."]
              if existing_shipping else []),
            *(["Projeto em R0. Esta prévia não autoriza mudanças no descritor."] if snapshot["project"]["mode"] == "r0" else []),
        ],
    }
    return ({**report, "plan_revision": _digest([snapshot["inventory_revision"], sorted(item.casefold() for item in values), report])},
            path, project_digest, planned_refs)


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("chaves duplicadas")
    return data


def _activation_bytes(original, changes, planned_refs):
    try:
        text = original.decode("utf-8-sig")
        descriptor = json.loads(text, object_pairs_hook=_unique_object)
        changes_by_id = {item["id"].casefold(): planned_refs[item["id"].casefold()] for item in changes}
        references = [changes_by_id.pop(ref["Name"].casefold(), ref) for ref in descriptor.get("Plugins", [])]
        descriptor["Plugins"] = [*references, *changes_by_id.values()]
        indentation = re.search(r"(?m)^([ \t]+)\"", text)
        newline = "\r\n" if "\r\n" in text else "\n"
        new = json.dumps(descriptor, ensure_ascii=False, allow_nan=False, indent=indentation[1] if indentation else 2)
        payload = (new.replace("\n", newline) + newline).encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8")
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise StorageError("o descritor precisa ter JSON inequívoco para receber alterações") from exc
    if len(payload) > MAX_DESCRIPTOR_BYTES:
        raise StorageError("o descritor atualizado excederia o limite de tamanho")
    return payload


def _write_backup(path, original):
    # An exclusive file never overwrites the backup of an earlier attempt.
    created = False
    try:
        with path.open("xb") as stream:
            created = True
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        checked = godot._local_path(path)
        info = checked.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != len(original):
            raise StorageError("a cópia de recuperação já existe com conteúdo incompatível")
        with checked.open("rb") as stream:
            if stream.read(MAX_DESCRIPTOR_BYTES + 1) != original:
                raise StorageError("a cópia de recuperação já existe com conteúdo incompatível")
    except OSError:
        if created:
            path.unlink(missing_ok=True)
        raise


def _replace_descriptor(path, original, payload):
    fd, staged = tempfile.mkstemp(prefix=".lia-plugins-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if (_descriptor_bytes(path, ".uproject") != original
                or not editor_runs.is_unreal_fixture(path.parent)):
            raise StorageError("o descritor ou a marca da fixture mudou antes da gravação")
        os.replace(staged, path)
    finally:
        Path(staged).unlink(missing_ok=True)


def apply_plan(storage, pid, data):
    if os.name != "nt":
        raise StorageError("a aplicação supervisionada de plugins requer Windows")
    if type(data) is not dict or data.get("confirm") is not True or type(data.get("plan_revision")) is not str:
        raise StorageError("confirme a aplicação da prévia com o editor encerrado")
    request = {key: value for key, value in data.items() if key not in ("confirm", "plan_revision")}
    with storage.stage_lock:
        entry = storage.get_entry(pid)
        if not entry or entry.get("archived"):
            raise StorageError("reabra o projeto do Studio antes de aplicar a prévia")
        binding = editor_runs.get_config(storage, pid).get("unreal")
        if not binding or not binding["disposable"]:
            raise StorageError("projeto em R0; a aplicação exige uma fixture descartável")
        for project in storage.list_projects():
            other_pid = project["id"]
            if not (editor_runs.has_active(storage, other_pid) or unreal_adapter.has_active(storage, other_pid)):
                continue
            other = editor_runs.get_config(storage, other_pid).get("unreal")
            if other_pid == pid or (other and Path(other["project_path"]) == Path(binding["project_path"])):
                raise StorageError("encerre o editor e as operações Unreal supervisionadas desta fixture")
        report, path, digest, refs = _plan(storage, pid, request)
        if report["plan_revision"] != data["plan_revision"]:
            raise StorageError("a prévia mudou; confira a nova revisão antes de aplicar")
        if not report["can_apply"]:
            raise StorageError("a prévia não está disponível para aplicação; confira os bloqueios")
        original = _descriptor_bytes(path, ".uproject")
        if hashlib.sha256(original).hexdigest() != digest:
            raise StorageError("o descritor mudou; confira a nova prévia antes de aplicar")
        payload = _activation_bytes(original, report["changes"], refs)
        root = godot._local_path(storage.project_path(pid))
        backup = root / "qa" / ("unreal-plugin-plan-" + report["plan_revision"] + ".uproject.bak")
        try:
            backup.parent.mkdir(exist_ok=True)
            godot._local_path(backup.parent)
            _write_backup(backup, original)
            _replace_descriptor(path, original, payload)
        except OSError as exc:
            raise StorageError("não foi possível gravar o descritor; confira a fixture e a cópia de recuperação") from exc
        return {"status": "applied", "plan_revision": report["plan_revision"], "descriptor": path.name,
                "before_sha256": digest, "after_sha256": hashlib.sha256(payload).hexdigest(),
                "backup": backup.relative_to(root).as_posix(), "restart_required": True}
