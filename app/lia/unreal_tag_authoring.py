"""Declare a single Gameplay Tag through the official Editor tool on disposable data."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import time

from .env_contract import Profile, env_for
from . import editor_runs, engine_process, godot, godot_runs, resource_admission, unreal_adapter, unreal_mcp, unreal_plugins
from .storage import StorageError

ACTION = "mcp_add_tag"
OPERATION = "add_tag"
DEFINITION = {"type": "function", "name": "lia_unreal_add_tag",
              "description": "Declare uma Gameplay Tag no DefaultGameplayTags.ini autorizado e registre a evidência do Editor.",
              "inputSchema": {"type": "object", "properties": {"tag": {"type": "string"}},
                              "required": ["tag"], "additionalProperties": False}}
TAG_FILE = Path("Config/DefaultGameplayTags.ini")
SECTION = "[/Script/GameplayTags.GameplayTagsSettings]"
PLUGIN = {"ModelContextProtocol", "ToolsetRegistry", "GameplayTagsToolset"}
ADD_TOOL = f"{unreal_mcp.TAG_TOOLSET}.AddTag"
MAX_CONFIG = 256 * 1024
TAG_ROW = re.compile(r'^\s*\+?GameplayTagList\s*=\s*\(\s*Tag\s*=\s*(?:"([^"]+)"|([\w.-]+))\s*[,)]', re.IGNORECASE)


def scoped_path(descriptor, cwd, write_paths):
    from .agent_runtime import _path_key

    target = descriptor.parent / TAG_FILE
    relative = target.relative_to(cwd).as_posix()
    if _path_key(relative) in set(map(_path_key, write_paths)):
        return target
    return None


def installation(descriptor):
    project, _ = unreal_plugins._read_descriptor(descriptor, ".uproject")
    found = unreal_adapter._install_for(str(project.get("EngineAssociation", "")), unreal_adapter.discover_installs())
    if not found or not found["version"].startswith("5.9."):
        raise StorageError("a declaração de Gameplay Tags exige Unreal 5.9 associada ao projeto")
    return found


def _config(path):
    godot._local_path(path.parent.parent)
    if os.path.lexists(path.parent):
        godot._local_path(path.parent)
    if not os.path.lexists(path):
        return None, None
    path = godot._local_path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_CONFIG:
        raise StorageError("o arquivo de Gameplay Tags excedeu o limite ou não é um arquivo local exclusivo")
    with path.open("rb") as stream:
        identity = godot._signature(before)
        if godot._signature(os.fstat(stream.fileno())) != identity:
            raise StorageError("o arquivo de Gameplay Tags mudou durante a abertura")
        payload = stream.read(MAX_CONFIG + 1)
    if len(payload) != before.st_size or godot._signature(godot._local_path(path).lstat()) != identity:
        raise StorageError("o arquivo de Gameplay Tags mudou durante a leitura")
    return payload, identity


def _insert_tag(original, tag):
    try:
        text = (original or b"").decode("utf-8-sig")
    except UnicodeError as exc:
        raise StorageError("use UTF-8 no DefaultGameplayTags.ini") from exc
    if "\x00" in text:
        raise StorageError("o arquivo de Gameplay Tags não é texto UTF-8")
    lines = text.splitlines(keepends=True)
    sections = [index for index, line in enumerate(lines) if line.lstrip().startswith("[")]
    headers = [index for index in sections if lines[index].strip().casefold() == SECTION.casefold()]
    if len(headers) > 1:
        raise StorageError("a seção GameplayTagsSettings está duplicada")
    newline = "\r\n" if "\r\n" in text else "\n"
    row = f'+GameplayTagList=(Tag="{tag}",DevComment=""){newline}'
    if headers:
        start, = headers
        end = next((index for index in sections if index > start), len(lines))
        present = False
        for line in lines[start + 1:end]:
            if re.match(r"^\s*ImportTagsFromConfig\s*=\s*(?:False|0|No)\b", line, re.IGNORECASE):
                raise StorageError("ImportTagsFromConfig está desabilitado no arquivo autorizado")
            if re.match(r"^\s*[!.\-]GameplayTagList\s*=", line, re.IGNORECASE):
                raise StorageError("o arquivo usa operadores de composição de GameplayTagList que exigem revisão")
            if match := TAG_ROW.match(line):
                found = match[1] or match[2]
                if found.casefold() == tag.casefold():
                    if found != tag:
                        raise StorageError("já existe uma Gameplay Tag com outra capitalização")
                    present = True
        if present:
            return None
        if end and not lines[end - 1].endswith(("\r", "\n")):
            lines[end - 1] += newline
        lines.insert(end, row)
    else:
        if text and not text.endswith(("\r", "\n")):
            lines.append(newline)
        lines.extend((SECTION + newline, "ImportTagsFromConfig=True" + newline, row))
    payload = "".join(lines).encode("utf-8-sig" if original and original.startswith(b"\xef\xbb\xbf") else "utf-8")
    if len(payload) > MAX_CONFIG:
        raise StorageError("a atualização excederia o limite do arquivo de Gameplay Tags")
    return payload


def _write(path, original, after):
    if original[0] is None:
        godot._local_path(path.parent.parent)
        path.parent.mkdir(exist_ok=True)
    parent = godot._local_path(path.parent)
    fd, name = tempfile.mkstemp(prefix=".lia-tag-", dir=parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        if _config(path) != original:
            raise StorageError("DefaultGameplayTags.ini mudou durante a operação; confira o diff e tente novamente")
        if original[0] is None:
            # On Windows rename refuses to overwrite a destination that appeared after the check.
            staged.rename(path)
        else:
            staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _verify_add_contract(session):
    description = session.request("tools/list")
    try:
        tool, = description["tools"]
        if description.get("nextCursor") is not None:
            raise ValueError("catálogo paginado fora do escopo")
        schema = tool["inputSchema"]
        expected = {"tagName", "devComment", "tagSource"}
        if (tool["name"] == ADD_TOOL and tool["annotations"]["accessMode"] == "write"
                and tool["annotations"].get("readOnlyHint") is not True and schema["type"] == "object"
                and schema["additionalProperties"] is False and set(schema["properties"]) == expected
                and set(schema.get("required", [])) <= expected
                and all(schema["properties"][key]["type"] == "string" for key in expected)):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise StorageError("o Unreal MCP não anunciou o contrato de escrita AddTag esperado")


def _check_startup(waiting, is_cancelled):
    if waiting.done():
        waiting.result()
        raise StorageError("o Editor descartável encerrou antes de disponibilizar o MCP")
    if is_cancelled is not None and is_cancelled():
        raise StorageError("o turno do worker encerrou")


def _await_listener(process, waiting, port, deadline, is_cancelled):
    while time.monotonic() < deadline:
        _check_startup(waiting, is_cancelled)
        occupied = [row for row in unreal_mcp._listeners(socket.AF_INET) if row[1] == port]
        if occupied:
            unreal_mcp._check_endpoint(process, port)
            return
        time.sleep(.3)
    raise StorageError("o Editor descartável não abriu a porta MCP no prazo")


def _declare_tag(descriptor, process, port, tag, authorize):
    with unreal_mcp.verified_process_session(descriptor, process, port) as (protocol, session):
        _verify_add_contract(session)
        authorize()
        result = session.request("tools/call", {"name": ADD_TOOL, "arguments": {
            "tagName": tag, "devComment": "", "tagSource": TAG_FILE.name}})
        unreal_mcp._require_tool_result(result)
        return protocol


def _declare_when_ready(descriptor, process, port, tag, authorize, waiting, deadline, is_cancelled):
    delay = .5
    while time.monotonic() < deadline:
        _check_startup(waiting, is_cancelled)
        try:
            return _declare_tag(descriptor, process, port, tag, authorize)
        except unreal_mcp.EditorStarting:
            # Epic explicitly reports that the previous call made no changes.
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
            delay = min(2, delay * 2)
    raise StorageError("o Editor continuou ocupado até o prazo de inicialização")


def _native_add(root, engine, tag, authorize, is_cancelled):
    with (resource_admission.reserve("editor") as reservation,
          tempfile.TemporaryDirectory(prefix="mcp-tag-", dir=root) as folder):
        project = godot._local_path(Path(folder))
        descriptor = project / "LiaTagAuthoring.uproject"
        descriptor.write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.9",
            "DisableEnginePluginsByDefault": True,
            "Plugins": [{"Name": name, "Enabled": True, "TargetAllowList": ["Editor"]} for name in sorted(PLUGIN)]}),
            encoding="utf-8")
        config = project / "Config"
        config.mkdir()
        tags = project / TAG_FILE
        tags.write_text(SECTION + "\nImportTagsFromConfig=True\n", encoding="utf-8")
        inventory = unreal_plugins.associated_inventory(descriptor, engine)
        editor_plugins = {row["id"] for row in inventory["plugins"] if row["editor"]["state"] == "enabled"}
        if not PLUGIN <= editor_plugins or "AllToolsets" in editor_plugins:
            raise StorageError("dependências do perfil Unreal MCP indisponíveis para o Editor descartável")
        with socket.socket() as endpoint:
            endpoint.bind((unreal_mcp.LOOPBACK, 0))
            port = endpoint.getsockname()[1]
        (config / "DefaultEditorPerProjectUserSettings.ini").write_text(
            "[/Script/ModelContextProtocol.ModelContextProtocolSettings]\n"
            f"bAutoStartServer=True\nServerPortNumber={port}\nServerUrlPath=/mcp\nbEnableToolSearch=False\n"
            "!AdditionalAllowedOrigins=ClearArray\n", encoding="utf-8")
        (config / "DefaultGame.ini").write_text(
            "[/Script/ToolsetRegistry.ToolsetRegistrySettings]\n!AllowedNames=ClearArray\n"
            "+AllowedNames=/^GameplayTagsToolset[.]GameplayTagsToolset([.]AddTag)?$/\n", encoding="utf-8")
        (config / "DefaultEngine.ini").write_text(
            "[/Script/EngineSettings.GameMapsSettings]\nEditorStartupMap=/Engine/Maps/Entry\n", encoding="utf-8")
        exe = godot._executable(str(Path(engine["root"]) / unreal_adapter.EDITOR_REL))
        authorize()
        argv = [str(exe), str(descriptor), *editor_runs.UNATTENDED_UNREAL, f"-UserDir={project}", "-NoSourceControl"]
        with ThreadPoolExecutor(max_workers=1) as supervisor:
            process = engine_process.start(argv, project, env_for(Profile.OS_MIN, os.environ),
                                           unattended=True,
                                           memory_limit_bytes=reservation.memory_budget_bytes)
            try:
                deadline = time.monotonic() + 120
                waiting = supervisor.submit(process.wait, 144)
                _await_listener(process, waiting, port, deadline, is_cancelled)
                protocol = _declare_when_ready(descriptor, process, port, tag, authorize, waiting, deadline, is_cancelled)
            finally:
                process.close()
            waiting.result()
        contents, _ = _config(tags)
        if contents is None or _insert_tag(contents, tag) is not None:
            raise StorageError("o AddTag não confirmou a persistência no arquivo do Editor descartável")
        return protocol


def add_tag(storage, pid, tag, authorize, *, is_cancelled=None):
    if type(tag) is not str or not unreal_mcp.TAG.fullmatch(tag):
        raise StorageError("informe uma Gameplay Tag válida")
    started = godot_runs._now()
    record, descriptor, path = authorize()
    original = _config(path)
    payload = _insert_tag(original[0], tag)
    if payload is None:
        return {"status": "already_present"}
    engine = installation(descriptor)
    try:
        protocol = _native_add(storage.project_path(pid), engine, tag, authorize, is_cancelled)
    except engine_process.InteractionRequired:
        raise
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740:
            raise engine_process.InteractionRequired("windows_elevation_required") from exc
        raise StorageError("o Editor descartável não concluiu a declaração via Unreal MCP") from exc
    with storage.stage_lock:
        current, bound, target = authorize()
        if (current["id"], bound, target) != (record["id"], descriptor, path):
            raise StorageError("o worktree mudou antes de aplicar a declaração autorizada")
        storage.preflight_structured_write(pid, unreal_adapter.NAME)
        _write(target, original, payload)
        observation = {"agent_run_id": record["id"], "protocol": protocol, "tool": ADD_TOOL, "tag": tag,
                       "path": target.relative_to(Path(record["cwd"])).as_posix(),
                       "sha256_before": hashlib.sha256(original[0]).hexdigest() if original[0] is not None else None,
                       "sha256_after": hashlib.sha256(payload).hexdigest()}
        try:
            run = unreal_adapter.record_mcp_observation(
                storage, pid, current["module_id"], current["task_id"], str(descriptor), engine["version"],
                started, unreal_adapter.MCP_ADD_TAG_ACTION, observation)
        except StorageError as exc:
            raise StorageError("tag gravada no worktree; o registro de evidência falhou. Confira o diff antes de continuar") from exc
        return {"status": "applied", "run_id": run["id"]}
