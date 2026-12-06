"""Cliente do Unreal MCP OFICIAL (Epic, UE 5.9, experimental) — o Studio não implementa servidor MCP.

Complementa ``unreal_mcp.py`` (Codex: descoberta de uma sessão supervisionada pelo Studio, com a porta
conferida contra o PID do editor). Este módulo cobre o uso: descrição seletiva, chamada com política
e integração com o Agent Runtime. Não inicia nem encerra o editor.

O servidor roda dentro do Unreal Editor (plugins ModelContextProtocol + toolsets), em loopback, sem
autenticação. Por padrão opera em modo *tool search*: ``tools/list`` devolve só quatro
meta-ferramentas (list_toolsets, describe_toolsets, describe_tools, call_tool). O Studio usa isso
como descoberta seletiva: lista nomes, descreve só os toolsets pedidos e só busca schemas de
ferramentas específicas. Cada ferramenta traz ``annotations.accessMode`` (read/write).

Fronteiras (não são sandbox):
- só 127.0.0.1; o editor alcançado precisa declarar o MESMO diretório de projeto do workspace
  (impede agir no Relatos achando que é a fixture);
- ferramenta de escrita (ou de modo desconhecido) exige workspace ``.lia-disposable`` + confirmação;
- escrita via MCP altera o editor em execução e o projeto no disco, FORA do worktree: a revisão de
  diff do Studio não a cobre;
- o histórico guarda só metadados e o hash do retorno, nunca o conteúdo.
Compilação, testes, processos e builds continuam no adapter Unreal (``unreal_adapter``).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import godot, godot_runs
from .storage import StorageError

DEFAULT_PORT = 8000
PATH = "/mcp"
META_TOOLS = ("list_toolsets", "describe_toolsets", "describe_tools", "call_tool")
DISCOVERY_TOOLS = META_TOOLS[:3]
CALLS_FILE = "unreal_mcp_calls.json"
MAX_RESPONSE = 4 * 1024 * 1024
MAX_CALLS = 200
TOOLSET = re.compile(r"[A-Za-z0-9_.]{1,120}")
TOOL = re.compile(r"[A-Za-z0-9_.]{1,160}")
TIMEOUT_S = 60


def endpoint_for(port) -> str:
    if type(port) is not int or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise StorageError("porta do Unreal MCP inválida (1024 a 65535)")
    return f"http://127.0.0.1:{port}{PATH}"


class _Session:
    """Sessão JSON-RPC mínima sobre HTTP (aceita resposta JSON ou SSE)."""

    def __init__(self, endpoint: str, timeout: int = TIMEOUT_S):
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{4,5}/mcp", endpoint):
            raise StorageError("endpoint do Unreal MCP deve ser http://127.0.0.1:<porta>/mcp")
        self.endpoint, self.timeout, self.sid, self.n = endpoint, timeout, None, 0
        self.info = None

    def rpc(self, method: str, params=None, *, notify: bool = False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self.n += 1
            body["id"] = self.n
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.endpoint, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                self.sid = res.headers.get("Mcp-Session-Id") or self.sid
                raw = res.read(MAX_RESPONSE + 1)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise StorageError("Unreal MCP inacessível: abra o editor com os plugins habilitados") from exc
        if len(raw) > MAX_RESPONSE:
            raise StorageError("resposta do Unreal MCP excede o limite")
        text = raw.decode("utf-8", errors="replace")
        if notify or not text.strip():
            return None
        if text.lstrip().startswith(("event:", "data:")):
            text = "".join(line[5:] for line in text.splitlines() if line.startswith("data:"))
        try:
            msg = json.loads(text)
        except ValueError as exc:
            raise StorageError("resposta inválida do Unreal MCP") from exc
        if type(msg) is not dict or "error" in msg:
            raise StorageError("Unreal MCP recusou a chamada: " + str((msg or {}).get("error"))[:200])
        return msg.get("result")

    def open(self) -> dict:
        result = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                         "clientInfo": {"name": "lia-studio", "version": "0"}})
        self.rpc("notifications/initialized", notify=True)
        self.info = result or {}
        return self.info

    def tool(self, name: str, arguments: dict):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if type(result) is not dict:
            raise StorageError("retorno inesperado do Unreal MCP")
        return result


def _norm(p) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _text(result: dict) -> str:
    parts = [c.get("text", "") for c in result.get("content", []) if type(c) is dict and c.get("type") == "text"]
    return "\n".join(parts)


def _identity(info: dict) -> dict:
    meta = (info.get("_meta") or {}).get("com.epicgames.unrealengine/instance") or {}
    return {"project_name": str(meta.get("projectName", ""))[:120],
            "project_dir": str(meta.get("projectDirectory", ""))[:500],
            "project_file": str(meta.get("projectFile", ""))[:500],
            "engine_version": str(meta.get("engineVersion", ""))[:60]}


def probe(port: int = DEFAULT_PORT, workspace: str | None = None) -> dict:
    """Confere conexão, versão, projeto do editor e modo de descoberta. Nunca lança por indisponibilidade."""
    endpoint = endpoint_for(port)
    try:
        session = _Session(endpoint, timeout=8)
        info = session.open()
        tools = [t.get("name") for t in (session.rpc("tools/list") or {}).get("tools", []) if type(t) is dict]
    except StorageError as exc:
        return {"reachable": False, "endpoint": endpoint, "reason": str(exc)}
    ident = _identity(info)
    name = (info.get("serverInfo") or {}).get("name")
    out = {"reachable": True, "endpoint": endpoint, "server": name,
           "server_version": str((info.get("serverInfo") or {}).get("version", ""))[:60],
           "protocol": info.get("protocolVersion"), **ident,
           "tool_search": sorted(tools) == sorted(META_TOOLS), "top_level_tools": len(tools),
           "official_epic_server": ident["engine_version"] != "" and name == "unreal-mcp"}
    if workspace is not None:
        out["matches_workspace"] = bool(ident["project_dir"]) and _norm(ident["project_dir"]) == _norm(workspace)
    return out


def _check_workspace(session: _Session, workspace: str) -> dict:
    ident = _identity(session.info or {})
    if not ident["project_dir"] or _norm(ident["project_dir"]) != _norm(workspace):
        raise StorageError("o editor conectado não é o projeto do workspace informado (recusado)")
    return ident


def list_toolsets(port: int, workspace: str) -> list:
    session = _Session(endpoint_for(port))
    session.open()
    _check_workspace(session, workspace)
    text = _text(session.tool("list_toolsets", {}))
    return [{"name": m.group(1), "summary": m.group(2)[:160]}
            for m in re.finditer(r"^- ([A-Za-z0-9_.]+): ?(.*)$", text, re.M)]


def describe(port: int, workspace: str, toolsets: list) -> list:
    """Nomes e modo de acesso das ferramentas de poucos toolsets (sem schemas: economiza contexto)."""
    if (type(toolsets) is not list or not 1 <= len(toolsets) <= 5
            or any(type(t) is not str or not TOOLSET.fullmatch(t) for t in toolsets)):
        raise StorageError("informe de 1 a 5 toolsets (nomes qualificados)")
    session = _Session(endpoint_for(port))
    session.open()
    _check_workspace(session, workspace)
    result = session.tool("describe_toolsets", {"toolset_names": toolsets})
    try:
        data = json.loads(_text(result))
    except ValueError as exc:
        raise StorageError("descrição inválida do Unreal MCP") from exc
    out = []
    for name, ts in (data.get("toolsets") or {}).items():
        for tool in ts.get("tools", []):
            access = (tool.get("annotations") or {}).get("accessMode")
            out.append({"toolset": name, "tool": str(tool.get("name", ""))[:160].rsplit(".", 1)[-1],
                        "access": access if access in ("read", "write") else "unknown",
                        "summary": str(tool.get("description", "")).split("\n")[0][:140]})
    return out


def validate_calls(records) -> None:
    if type(records) is not list or len(records) > MAX_CALLS:
        raise StorageError("histórico do Unreal MCP inválido")
    for r in records:
        if (type(r) is not dict or set(r) != {"id", "started_at", "endpoint", "project_name", "toolset", "tool",
                                              "access", "ok", "result_sha256", "result_bytes", "error"}
                or r["access"] not in ("read", "write", "unknown")):
            raise StorageError("registro do Unreal MCP inválido")


def _record(storage, pid, rec: dict) -> None:
    with storage.stage_lock:
        records = storage.read_structured(pid, CALLS_FILE)
        validate_calls(records)
        storage.write_history(pid, CALLS_FILE, (records + [rec])[-MAX_CALLS:])


def list_calls(storage, pid) -> list:
    with storage.stage_lock:
        records = storage.read_structured(pid, CALLS_FILE)
    validate_calls(records)
    return records


def call(storage, pid, data: dict) -> dict:
    """Chama UMA ferramenta. Escrita só em fixture descartável e com confirmação; metadados persistidos."""
    allowed = {"port", "workspace", "toolset", "tool", "arguments", "confirm"}
    if (type(data) is not dict or set(data) - allowed or not {"port", "workspace", "toolset", "tool"} <= set(data)
            or type(data["workspace"]) is not str or not TOOLSET.fullmatch(str(data["toolset"]))
            or not TOOL.fullmatch(str(data["tool"])) or type(data.get("arguments", {})) is not dict):
        raise StorageError("informe port, workspace, toolset, tool e arguments")
    workspace = str(godot._local_path(Path(data["workspace"])))
    session = _Session(endpoint_for(data["port"]))
    session.open()
    ident = _check_workspace(session, workspace)
    # modo de acesso vem do próprio servidor; desconhecido = escrita
    described = describe(data["port"], workspace, [data["toolset"]])
    access = next((d["access"] for d in described if d["tool"] == data["tool"].rsplit(".", 1)[-1]), None)
    if access is None:
        raise StorageError("ferramenta não encontrada nesse toolset")
    if access != "read":
        if data.get("confirm") is not True:
            raise StorageError("ferramenta de escrita: confirme a operação")
        if not (Path(workspace) / ".lia-disposable").is_file():
            raise StorageError("escrita via Unreal MCP só em fixture descartável (.lia-disposable); Relatos permanece R0")
    started = godot_runs._now()
    ok, error, raw = False, None, ""
    try:
        result = session.tool("call_tool", {"toolset_name": data["toolset"], "tool_name": data["tool"],
                                            "arguments": data.get("arguments", {})})
        raw = _text(result)
        ok = not result.get("isError")
        if not ok:
            error = raw[:200]
    except StorageError as exc:
        error = str(exc)[:200]
    rec = {"id": uuid.uuid4().hex[:12], "started_at": started, "endpoint": session.endpoint,
           "project_name": ident["project_name"], "toolset": data["toolset"], "tool": data["tool"],
           "access": access, "ok": ok, "result_sha256": hashlib.sha256(raw.encode()).hexdigest(),
           "result_bytes": len(raw.encode()), "error": error}
    _record(storage, pid, rec)
    return {**rec, "result_text": raw[:20000] if ok else "", "note": "O retorno não é persistido; só o hash."}


def agent_context(port: int, workspace: str, toolsets: list) -> str:
    """Texto curto para o prompt do agente: só os toolsets escolhidos, nomes e modo (sem schemas)."""
    rows = describe(port, workspace, toolsets)
    lines = [f"- {r['toolset']}.{r['tool']} [{r['access']}]" for r in rows][:60]
    return ("Unreal MCP oficial disponível (descoberta seletiva). Use describe_tools para o schema antes de chamar. "
            "Ferramentas pré-selecionadas pelo Studio:\n" + "\n".join(lines))
