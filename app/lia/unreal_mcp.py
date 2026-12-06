"""Discover capabilities from a supervised Unreal fixture over local MCP."""
from contextlib import closing
import ctypes
from ctypes import wintypes
import http.client
import json
import os
import re
import socket
import struct
import time

from . import editor_runs
from .storage import StorageError

LOOPBACK = "127.0.0.1"
PROTOCOL = "2025-03-26"
SUPPORTED = {PROTOCOL, "2025-06-18", "2025-11-25"}
MAX_RESPONSE = 256 * 1024
NAME = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
SESSION_ID = re.compile(r"[\x21-\x7e]{1,160}\Z")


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


def _toolset_names(result):
    if result.get("isError") is True:
        content = result.get("content")
        if (isinstance(content, list) and any(isinstance(item, dict) and isinstance(item.get("text"), str)
            and item["text"].startswith("Not run: the Unreal Editor is running a slow task") for item in content)):
            raise StorageError("o editor Unreal ainda está ocupado; aguarde e consulte novamente")
        raise StorageError("Unreal MCP não conseguiu listar os toolsets")
    content = result.get("content")
    if not isinstance(content, list) or any(not isinstance(item, dict) for item in content):
        raise StorageError("formatos de toolsets Unreal incompatíveis")
    names = set()
    for item in content:
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            names.update(re.findall(r"(?m)^-\s+([A-Za-z0-9_.-]{1,160}):", item["text"]))
    return sorted(names)[:100]


def discover(storage, pid, data):
    if os.name != "nt":
        raise StorageError("a descoberta Unreal MCP requer Studio local em Windows")
    if (type(data) is not dict or set(data) != {"revision", "port", "confirm"} or data["confirm"] is not True
        or not isinstance(data["revision"], str) or type(data["port"]) is not int or not 1024 <= data["port"] <= 65535):
        raise StorageError("confirme o vínculo Unreal e informe a porta MCP local")
    run_id, project, process = editor_runs.active_unreal_editor(storage, pid, data["revision"])
    session = _DiscoverySession(process, data["port"])
    try:
        hello = session.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                               "clientInfo": {"name": "lia-studio", "version": "1"}})
        server = hello.get("serverInfo")
        meta = hello.get("_meta")
        instance = meta.get("com.epicgames.unrealengine/instance") if isinstance(meta, dict) else None
        protocol = hello.get("protocolVersion")
        if (not isinstance(server, dict) or server.get("name") != "unreal-mcp"
            or not isinstance(protocol, str) or protocol not in SUPPORTED
            or not isinstance(instance, dict) or instance.get("projectName") != project
            or instance.get("processId") != process.pid):
            raise StorageError("o Unreal MCP não confirmou a identidade do editor vinculado")
        session.headers["MCP-Protocol-Version"] = protocol
        session.request("notifications/initialized", notify=True)
        result = session.request("tools/list")
        listed = result.get("tools")
        if not isinstance(listed, list):
            raise StorageError("Unreal MCP não retornou uma lista de ferramentas")
        tools = {item["name"] for item in listed if isinstance(item, dict) and isinstance(item.get("name"), str)
                 and NAME.fullmatch(item["name"])}
        toolsets = None
        if "list_toolsets" in tools:
            toolsets = _toolset_names(session.request("tools/call", {"name": "list_toolsets", "arguments": {}}))
        confirmed_run, _, confirmed_process = editor_runs.active_unreal_editor(storage, pid, data["revision"])
        if confirmed_run != run_id or confirmed_process is not process:
            raise StorageError("o editor Unreal mudou durante a descoberta")
        return {"editor_run_id": run_id, "protocol": protocol, "tools": sorted(tools)[:100],
                "toolsets": toolsets, "tools_truncated": len(tools) > 100 or bool(result.get("nextCursor"))}
    except (OSError, http.client.HTTPException, ValueError, RecursionError, struct.error) as exc:
        raise StorageError("não foi possível consultar o Unreal MCP da sessão vinculada") from exc
    finally:
        session.close()
