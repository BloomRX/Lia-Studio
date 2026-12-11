"""Discover capabilities and perform specific reads in a supervised Unreal fixture."""
from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import struct
import time
try:
    import tomllib
except ImportError:  # Python 3.9/3.10 can still run the other Studio workflows.
    tomllib = None

from . import editor_runs, godot, godot_runs, unreal_adapter, unreal_plugins, validation_sessions
from .storage import StorageError

LOOPBACK = "127.0.0.1"
PROTOCOL = "2025-03-26"
SUPPORTED = {PROTOCOL, "2025-06-18", "2025-11-25"}
MAX_RESPONSE = 256 * 1024
NAME = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
SESSION_ID = re.compile(r"[\x21-\x7e]{1,160}\Z")
TAG = re.compile(r"(?=.{1,128}\Z)[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z")
TAG_TOOLSET = "GameplayTagsToolset.GameplayTagsToolset"
TAG_TOOL = "ListTags"
TAG_LIMIT = 100
PLUGIN_TOOLSET = "PluginToolset.PluginToolset"
PLUGIN_TOOL = "ListEnabledPlugins"
PLUGIN_LIMIT = 2048
POLICY_READ = "mcp_read"
READ_OPERATIONS = {"list_tags": ({"parent_tag": {"type": "string"}}, "Consulte Gameplay Tags abaixo da tag informada."),
                   "list_plugins": ({}, "Consulte os plugins habilitados nesta instância do Editor.")}


def read_definitions(operations):
    return [{"type": "function", "name": "lia_unreal_" + name, "description": note,
             "inputSchema": {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}}
            for name, (fields, note) in READ_OPERATIONS.items() if name in operations]


def _project_client(root, agent, *, standalone=False):
    relative = ".codex/config.toml" if agent == "codex" else ".mcp.json"
    path = root / relative
    summary = {"file": relative, "state": "absent", "port": None, "sha256": None}
    if not os.path.lexists(path):
        return summary
    try:
        path = godot._local_path(path)
        before = path.stat()
        if not path.is_file() or before.st_nlink != 1 or before.st_size > MAX_RESPONSE:
            raise ValueError
        with path.open("rb") as stream:
            if godot._signature(os.fstat(stream.fileno())) != godot._signature(before):
                raise ValueError
            raw = stream.read(MAX_RESPONSE + 1)
        if len(raw) != before.st_size or godot._signature(godot._local_path(path).stat()) != godot._signature(before):
            raise ValueError
        summary["sha256"] = hashlib.sha256(raw).hexdigest()
        content = raw.decode("utf-8-sig")
        if agent == "codex":
            if tomllib is None:
                return {**summary, "state": "toml_parser_unavailable"}
            document = tomllib.loads(content)
            section = document.get("mcp_servers", {})
            if standalone and (set(document) != {"mcp_servers"} or not isinstance(section, dict)
                               or set(section) != {"unreal-mcp"} or set(path.parent.iterdir()) != {path}):
                return {**summary, "state": "custom_configuration"}
        else:
            section = json.loads(content, object_pairs_hook=unreal_plugins._unique_object).get("mcpServers", {})
        if not isinstance(section, dict):
            raise ValueError
        if "unreal-mcp" not in section:
            return {**summary, "state": "not_configured"}
        entry = section["unreal-mcp"]
        if not isinstance(entry, dict):
            raise ValueError
        # Only the official loopback HTTP endpoint can be used by this adapter.
        # Headers, env, commands and unknown settings stay private and are never inherited.
        if (entry.keys() - {"type", "url", "enabled"} or entry.get("type", "http") != "http"
                or type(entry.get("enabled", True)) is not bool):
            return {**summary, "state": "custom_configuration"}
        match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/mcp", str(entry.get("url", "")))
        if not match or not 1024 <= int(match[1]) <= 65535:
            return {**summary, "state": "unsupported_endpoint"}
        return {**summary, "state": "configured" if entry.get("enabled", True) else "disabled", "port": int(match[1])}
    except (OSError, ValueError, AttributeError, RecursionError, StorageError):
        return {**summary, "state": "unreadable"}


def project_readiness(descriptor, installation, *, source_descriptor=None):
    """Report project settings and the installed Editor profile; a live handshake is separate."""
    clients = {agent: _project_client(descriptor.parent, agent) for agent in ("claude", "codex")}
    differences = []
    if source_descriptor is not None and source_descriptor != descriptor:
        for agent, client in clients.items():
            if client != _project_client(source_descriptor.parent, agent):
                differences.append(client["file"])
        if (unreal_plugins._descriptor_bytes(descriptor, ".uproject")
                != unreal_plugins._descriptor_bytes(source_descriptor, ".uproject")):
            differences.append(descriptor.name)
    plan = unreal_plugins.associated_profile(descriptor, installation) if installation else None
    profile = None if plan is None else {key: plan[key] for key in (
        "profile", "profile_version", "status", "changes", "dependencies", "blockers", "restart_required", "plan_revision",
        "can_apply", "apply_blockers", "existing_shipping")}
    return {"profile": profile, "clients": clients, "different_from_source": differences,
            "server": "unchecked", "access": "studio_adapter"}


def bound_endpoint(storage, pid, descriptor, agent):
    binding = editor_runs.get_config(storage, pid).get("unreal")
    if not binding or Path(binding["project_path"]) != descriptor:
        raise StorageError("o vínculo do Editor não corresponde ao descritor desta execução")
    rid, live_descriptor, proc = editor_runs.active_unreal_editor(storage, pid, binding["revision"])
    if live_descriptor != descriptor:
        raise StorageError("o Editor ativo pertence a outro diretório de projeto")
    client = _project_client(descriptor.parent, agent)
    if client["state"] not in ("absent", "not_configured", "configured"):
        raise StorageError("a configuração MCP do cliente exige revisão antes de usar o Editor")
    if client["port"] is not None:
        port = client["port"]
    else:
        # Probe only a unique loopback listener already owned by the supervised process.
        ports = {port for addr, port, owner in _listeners(socket.AF_INET)
                 if addr == LOOPBACK and owner == proc.pid and port >= 1024}
        if len(ports) != 1:
            raise StorageError("não foi possível identificar uma porta MCP inequívoca do Editor supervisionado")
        port, = ports
    _check_endpoint(proc, port)
    return {"revision": binding["revision"], "port": port, "confirm": True, "editor_run_id": rid}


def _listeners(family):
    """Read the Windows owner-PID listener table without running a shell."""
    query = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    query.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                      wintypes.ULONG, ctypes.c_int, wintypes.ULONG)
    query.restype = wintypes.DWORD
    size = wintypes.DWORD()
    listener_table, insufficient_buffer = 3, 122
    result = query(None, ctypes.byref(size), False, family, listener_table, 0)
    for _ in range(3):
        if result != insufficient_buffer or not 4 <= size.value <= 4 * 1024 * 1024:
            break
        buffer = ctypes.create_string_buffer(size.value)
        result = query(buffer, ctypes.byref(size), False, family, listener_table, 0)
        if result == 0:
            fmt = struct.Struct("<I4sIIII" if family == socket.AF_INET else "<16sII16sIIII")
            count = struct.unpack_from("<I", buffer)[0]
            if 4 + fmt.size * count > len(buffer):
                raise OSError("tabela de listeners TCP incompleta")
            for index in range(count):
                row = fmt.unpack_from(buffer, 4 + fmt.size * index)
                addr, port = (row[1], row[2]) if family == socket.AF_INET else (row[0], row[2])
                yield socket.inet_ntop(family, addr), socket.ntohs(port & 0xffff), row[-1]
            return
    raise OSError("tabela de listeners TCP indisponível")


def _check_endpoint(process, port):
    if not process.is_running():
        raise StorageError("a sessão Unreal foi encerrada")
    listeners = [row for family in (socket.AF_INET, socket.AF_INET6)
                 for row in _listeners(family) if row[1] == port]
    if ((LOOPBACK, port, process.pid) not in listeners
        or any(addr not in (LOOPBACK, "::1") or owner != process.pid for addr, _, owner in listeners)):
        raise StorageError("a porta MCP precisa pertencer ao editor selecionado e escutar apenas em loopback")


def _json_result(response, sequence, deadline):
    if response.headers.get_content_type() == "text/event-stream":
        size = 0
        lines = []
        while size < MAX_RESPONSE and time.monotonic() < deadline:
            line = response.readline(MAX_RESPONSE - size + 1)
            if not line:
                break
            size += len(line)
            if size > MAX_RESPONSE:
                break
            if line.startswith(b"data:"):
                lines.append(line[5:].strip())
            elif not line.strip() and lines:
                message = json.loads(b"\n".join(lines))
                if isinstance(message, dict) and message.get("id") == sequence:
                    return message
                lines.clear()
    elif response.headers.get_content_type() == "application/json":
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) <= MAX_RESPONSE:
            return json.loads(raw)
    raise StorageError("resposta MCP indisponível ou acima do limite")


class _DiscoverySession:
    def __init__(self, process, port):
        self.process, self.port = process, port
        self.seq = 0
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        self.deadline = time.monotonic() + 12

    def request(self, method, params=None, *, notify=False, close=False):
        _check_endpoint(self.process, self.port)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise StorageError("a descoberta MCP excedeu o prazo")
        self.seq += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notify:
            payload["id"] = self.seq
        with closing(http.client.HTTPConnection(LOOPBACK, self.port, timeout=min(remaining, 3))) as conn:
            conn.connect()
            _check_endpoint(self.process, self.port)
            conn.request("DELETE" if close else "POST", "/mcp",
                         None if close else json.dumps(payload), self.headers)
            with conn.getresponse() as response:
                if close:
                    return None
                if response.status not in ((200, 202, 204) if notify else (200,)):
                    raise StorageError(f"Unreal MCP respondeu com HTTP {response.status}")
                session = response.getheader("Mcp-Session-Id")
                if session:
                    if not SESSION_ID.fullmatch(session) or session != self.headers.get("Mcp-Session-Id", session):
                        raise StorageError("identificador de sessão MCP inválido")
                    self.headers["Mcp-Session-Id"] = session
                if notify:
                    return None
                message = _json_result(response, self.seq, self.deadline)
            _check_endpoint(self.process, self.port)
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or type(message.get("id")) is not int
            or message["id"] != self.seq
            or "error" in message or not isinstance(message.get("result"), dict)):
            raise StorageError("a descoberta recebeu uma resposta JSON-RPC inválida")
        return message["result"]

    def close(self):
        if "Mcp-Session-Id" in self.headers:
            try:
                self.request(None, close=True)
            except (OSError, http.client.HTTPException, StorageError, struct.error):
                pass


class EditorStarting(StorageError):
    """Epic confirmed it refused dispatch while a slow task was active."""


class EditorModal(StorageError):
    """Epic confirmed a modal dialog blocked dispatch."""


def _require_tool_result(result):
    if result.get("isError") is True:
        content = result.get("content")
        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get("type") == "text" and isinstance(content[0].get("text"), str)):
            message = content[0]["text"]
            if message.startswith("Not run: the Unreal Editor is running a slow task, which blocks editor tools. "
                                  "This call made no changes."):
                raise EditorStarting("o editor Unreal ainda está ocupado; aguarde e consulte novamente")
            if message.startswith("Not run: the Unreal Editor is showing a modal dialog, which blocks editor tools. "
                                  "This call made no changes."):
                raise EditorModal("uma decisão no editor Unreal impede esta operação")
        raise StorageError("Unreal MCP recusou a consulta")


def _toolset_names(result):
    _require_tool_result(result)
    content = result.get("content")
    if not isinstance(content, list) or any(not isinstance(item, dict) for item in content):
        raise StorageError("formatos de toolsets Unreal incompatíveis")
    names = set()
    for item in content:
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            names.update(re.findall(r"(?m)^-\s+([A-Za-z0-9_.-]{1,160}):", item["text"]))
    return sorted(names)[:100]


def _validate_request(data, extra=frozenset()):
    if os.name != "nt":
        raise StorageError("Unreal MCP requer Studio local em Windows")
    if (type(data) is not dict or set(data) != {"revision", "port", "confirm"} | extra or data["confirm"] is not True
        or not isinstance(data["revision"], str) or type(data["port"]) is not int or not 1024 <= data["port"] <= 65535):
        raise StorageError("confirme o vínculo Unreal e informe a porta MCP local")


@contextmanager
def _verified_session(storage, pid, data):
    run_id, descriptor, process = editor_runs.active_unreal_editor(storage, pid, data["revision"])
    if "editor_run_id" in data and data["editor_run_id"] != run_id:
        raise StorageError("o editor Unreal mudou; descubra a sessão atual e confirme novamente")
    with verified_process_session(descriptor, process, data["port"]) as (protocol, session):
        yield run_id, protocol, session


@contextmanager
def verified_process_session(descriptor, process, port):
    session = _DiscoverySession(process, port)
    try:
        hello = session.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                               "clientInfo": {"name": "lia-studio", "version": "1"}})
        server = hello.get("serverInfo")
        meta = hello.get("_meta")
        instance = meta.get("com.epicgames.unrealengine/instance") if isinstance(meta, dict) else None
        protocol = hello.get("protocolVersion")
        if (not isinstance(server, dict) or server.get("name") != "unreal-mcp"
            or not isinstance(protocol, str) or protocol not in SUPPORTED
            or not isinstance(instance, dict) or instance.get("projectName") != descriptor.stem
            or type(instance.get("projectDirectory")) is not str
            or Path(instance["projectDirectory"]) != descriptor.parent
            or type(instance.get("processId")) is not int or instance["processId"] != process.pid):
            raise StorageError("o Unreal MCP não confirmou a identidade do editor vinculado")
        session.headers["MCP-Protocol-Version"] = protocol
        session.request("notifications/initialized", notify=True)
        yield protocol, session
    except (OSError, http.client.HTTPException, ValueError, RecursionError, struct.error) as exc:
        raise StorageError("não foi possível consultar o Unreal MCP da sessão vinculada") from exc
    finally:
        session.close()


def _confirm_editor(storage, pid, revision, run_id, process):
    confirmed_run, _, confirmed_process = editor_runs.active_unreal_editor(storage, pid, revision)
    if confirmed_run != run_id or confirmed_process is not process:
        raise StorageError("o editor Unreal mudou durante a consulta")


def discover(storage, pid, data):
    _validate_request(data)
    with _verified_session(storage, pid, data) as (run_id, protocol, session):
        result = session.request("tools/list")
        listed = result.get("tools")
        if not isinstance(listed, list):
            raise StorageError("Unreal MCP não retornou uma lista de ferramentas")
        tools = {item["name"] for item in listed if isinstance(item, dict) and isinstance(item.get("name"), str)
                 and NAME.fullmatch(item["name"])}
        toolsets = None
        if "list_toolsets" in tools:
            toolsets = _toolset_names(session.request("tools/call", {"name": "list_toolsets", "arguments": {}}))
        _confirm_editor(storage, pid, data["revision"], run_id, session.process)
        return {"editor_run_id": run_id, "protocol": protocol, "tools": sorted(tools)[:100],
                "toolsets": toolsets, "tools_truncated": len(tools) > 100 or bool(result.get("nextCursor"))}


def _require_read_contract(result, tool_id, properties):
    _require_tool_result(result)
    content = result.get("content")
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
        or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str)):
        raise StorageError("schema de leitura do Unreal MCP incompatível")
    try:
        metadata = json.loads(content[0]["text"])
        tool = metadata["tools"][tool_id]
        input_schema, output_schema = tool["inputSchema"], tool["outputSchema"]
        authorized = (tool["name"] == tool_id and tool["annotations"]["accessMode"] == "read"
                      and tool["annotations"]["readOnlyHint"] is True
                      and input_schema["type"] == "object" and input_schema.get("required", []) == list(properties)
                      and input_schema["additionalProperties"] is False
                      and set(input_schema.get("properties", {})) == properties.keys()
                      and all(input_schema["properties"][name]["type"] == kind for name, kind in properties.items())
                      and output_schema["type"] == "object" and output_schema["required"] == ["returnValue"]
                      and set(output_schema["properties"]) == {"returnValue"}
                      and output_schema["properties"]["returnValue"]["type"] == "array"
                      and output_schema["properties"]["returnValue"]["items"]["type"] == "string")
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        authorized = False
    if not authorized:
        raise StorageError("Unreal MCP não anunciou o contrato de leitura esperado")


def verified_reads(storage, pid, endpoint):
    operations = []
    with _verified_session(storage, pid, endpoint) as (rid, _, session):
        listed = session.request("tools/list").get("tools")
        names = {row.get("name") for row in listed if isinstance(row, dict) and isinstance(row.get("name"), str)} if isinstance(listed, list) else set()
        if not {"describe_tools", "call_tool"} <= names:
            raise StorageError("o Editor não anunciou a consulta e a execução seletiva de ferramentas")
        for operation, tool, properties in (("list_tags", f"{TAG_TOOLSET}.{TAG_TOOL}", {"parentTag": "string"}),
                                            ("list_plugins", f"{PLUGIN_TOOLSET}.{PLUGIN_TOOL}", {})):
            result = session.request("tools/call", {"name": "describe_tools", "arguments": {"tool_names": [tool]}})
            try:
                _require_read_contract(result, tool, properties)
            except StorageError:
                continue
            operations.append(operation)
        _confirm_editor(storage, pid, endpoint["revision"], rid, session.process)
    return operations


def _read_context(storage, pid, data, extra=frozenset()):
    _validate_request(data, {"module_id", "task_id", "editor_run_id"} | extra)
    mid, tid = data["module_id"], data["task_id"]
    if not isinstance(data["editor_run_id"], str) or not validation_sessions.ID.fullmatch(data["editor_run_id"]):
        raise StorageError("informe a sessão de editor confirmada na descoberta MCP")
    if not all(isinstance(value, str) and value for value in (mid, tid)):
        raise StorageError("selecione uma Task para registrar a consulta")
    godot_runs._validate_target(storage, pid, mid, tid)
    if (storage.get_entry(pid) or {}).get("archived"):
        raise StorageError("reabra o projeto antes de consultar o Unreal MCP")
    config = editor_runs.get_config(storage, pid).get("unreal")
    if not config or config["revision"] != data["revision"]:
        raise StorageError("vínculo Unreal mudou; confirme novamente")
    installed = godot._local_path(Path(config["executable"]))
    if len(installed.parents) < 4 or installed != installed.parents[3] / unreal_adapter.EDITOR_REL:
        raise StorageError("configure um Unreal Editor 5.9 verificado")
    engine = unreal_adapter.read_install(installed.parents[3])
    if not engine["verified"] or not engine["version"].startswith("5.9."):
        raise StorageError("a consulta requer uma instalação verificada da Unreal 5.9")
    return config, engine, mid, tid


def _read_array(storage, pid, data, session, run_id, toolset, tool, arguments, properties, authorize=None):
    tool_id = f"{toolset}.{tool}"
    contract = session.request("tools/call", {"name": "describe_tools", "arguments": {"tool_names": [tool_id]}})
    _require_read_contract(contract, tool_id, properties)
    _confirm_editor(storage, pid, data["revision"], run_id, session.process)
    if authorize:
        authorize()
    result = session.request("tools/call", {"name": "call_tool", "arguments": {
        "toolset_name": toolset, "tool_name": tool, "arguments": arguments,
    }})
    _require_tool_result(result)
    content = result.get("structuredContent")
    return content.get("returnValue") if isinstance(content, dict) else None


def read_tags(storage, pid, data, *, authorize=None):
    config, engine, mid, tid = _read_context(storage, pid, data, {"parent_tag"})
    parent = data["parent_tag"]
    if not isinstance(parent, str) or (parent and not TAG.fullmatch(parent)):
        raise StorageError("informe uma Gameplay Tag válida para filtrar")
    started = godot_runs._now()
    with _verified_session(storage, pid, data) as (run_id, protocol, session):
        tags = _read_array(storage, pid, data, session, run_id, TAG_TOOLSET, TAG_TOOL,
                           {"parentTag": parent}, {"parentTag": "string"}, authorize)
        if (not isinstance(tags, list) or any(not isinstance(value, str) or not TAG.fullmatch(value)
            or (parent and not value.casefold().startswith(parent.casefold() + ".")) for value in tags)):
            raise StorageError("ListTags retornou dados incompatíveis com o filtro confirmado")
        with storage.stage_lock:
            if authorize:
                authorize()
            _confirm_editor(storage, pid, data["revision"], run_id, session.process)
            return unreal_adapter.record_mcp_observation(
                storage, pid, mid, tid, config["project_path"], engine["version"], started, unreal_adapter.MCP_TAGS_ACTION, {
                "editor_run_id": run_id, "protocol": protocol, "tool": f"{TAG_TOOLSET}.{TAG_TOOL}",
                "parent_tag": parent, "tags": tags[:TAG_LIMIT], "count": len(tags), "truncated": len(tags) > TAG_LIMIT,
            })


def read_plugins(storage, pid, data, *, authorize=None):
    config, engine, mid, tid = _read_context(storage, pid, data)
    started = godot_runs._now()
    with _verified_session(storage, pid, data) as (run_id, protocol, session):
        enabled = _read_array(storage, pid, data, session, run_id, PLUGIN_TOOLSET, PLUGIN_TOOL, {}, {}, authorize)
        if (not isinstance(enabled, list) or not 1 <= len(enabled) <= PLUGIN_LIMIT
            or any(not isinstance(name, str) or not unreal_plugins.ID.fullmatch(name) for name in enabled)
            or len({name.casefold() for name in enabled}) != len(enabled)
            or PLUGIN_TOOLSET.split(".")[0].casefold() not in {name.casefold() for name in enabled}):
            raise StorageError("ListEnabledPlugins retornou uma lista inválida ou incompleta")
        enabled.sort(key=str.casefold)
    snapshot = unreal_plugins.inventory(storage, pid)
    if (snapshot["status"] != "available" or snapshot["binding_revision"] != data["revision"]
            or snapshot["project"]["mode"] != "fixture"
            or any(snapshot["installation"][field] != engine[field] for field in ("version", "changelist"))):
        raise StorageError("vínculo ou instalação mudou durante a consulta")
    observation = {"editor_run_id": run_id, "protocol": protocol, "tool": f"{PLUGIN_TOOLSET}.{PLUGIN_TOOL}",
                   "enabled": enabled, "count": len(enabled), "inventory_revision": snapshot["inventory_revision"],
                   "comparison": unreal_plugins.compare_editor(snapshot, enabled)}
    with storage.stage_lock:
        if authorize:
            authorize()
        _confirm_editor(storage, pid, data["revision"], run_id, session.process)
        return unreal_adapter.record_mcp_observation(
            storage, pid, mid, tid, config["project_path"], engine["version"], started, unreal_adapter.MCP_PLUGINS_ACTION, observation)
