"""Integrações locais para testes com dados exclusivamente sintéticos."""
from p05 import sandbox

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
import os
import socket
import struct
import threading
import time
from unittest.mock import patch

from app.lia import local_model_chat, local_model_discovery, storage

_order = itertools.count(1)


class Clock:
    def __init__(self, start=0):
        self.seconds = start

    def __call__(self):
        return self.seconds

    def advance(self, seconds):
        self.seconds += seconds

    def now(self):
        return datetime.fromtimestamp(self.seconds, timezone.utc).isoformat(timespec="seconds")

    @contextmanager
    def inject(self, *modules):
        with ExitStack() as stack:
            stack.enter_context(patch.object(storage, "_now", self.now))
            for module in modules:
                stack.enter_context(patch.object(module, "clock", self))
            yield self


class Hooks:
    """Injetar como callback ou envolver um ponto de queda em um filho."""
    def __init__(self):
        self.events = []
        self.actions = {}
        self.lock = threading.Lock()

    def __call__(self, name):
        with self.lock:
            number = next(_order)
            self.events.append((number, name))
        if name in self.actions:
            self.actions[name]()
        return number

    def pause(self, name):
        arrived, resume = threading.Event(), threading.Event()

        def wait():
            arrived.set()
            if not resume.wait(15):
                raise TimeoutError(name)
        self.actions[name] = wait
        return arrived, resume

    def crash(self, name, code=83):
        self.actions[name] = lambda: os._exit(code)

    def after(self, module, method, name):
        real = getattr(module, method)

        def wrapped(*args, **kwargs):
            value = real(*args, **kwargs)
            self(name)
            return value
        return patch.object(module, method, wrapped)


@contextmanager
def _http(dispatch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def handle_request(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                response = dispatch(self, data)
                if response is None:
                    fmt = "HH" if os.name == "nt" else "ii"
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(fmt, 1, 0))
                    return
                status, body = response
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                pass

        do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(.02,))
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(5)
            if worker.is_alive():
                raise TimeoutError("servidor falso")


class Model:
    def __init__(self, answer="resposta sintética", hooks=None):
        self.answer = answer
        self.hooks = hooks or Hooks()
        self.received = []

    def dispatch(self, request, data):
        if request.path == "/api/tags" and request.command == "GET":
            self.hooks("probe")
            return 200, b'{"models":[{"name":"fixture"}]}'
        if request.path == "/api/chat" and request.command == "POST":
            # O recebimento pode ocorrer depois de o transmissor retornar.
            number = next(_order)
            self.received.append((number, data))
            self.hooks("received")
            return 200, json.dumps({"message": {"content": self.answer}}).encode()
        return 404, b"{}"

    @contextmanager
    def serve(self):
        with _http(self.dispatch) as number:
            self.port = number
            url = f"http://127.0.0.1:{number}/api/"
            with patch.object(local_model_discovery, "LOCAL_MODEL_TAGS_URL", url + "tags"), \
                    patch.object(local_model_chat, "CHAT_URL", url + "chat"):
                yield self


class FaultProxy:
    """Interpor entre cliente e um servidor registrado. Sem repetição automática."""
    def __init__(self, upstream):
        self.upstream = upstream
        self.fault = None
        self.hooks = Hooks()

    def dispatch(self, request, data):
        self.hooks("request")
        if self.fault in (400, 403, 404, 409, 500):
            return self.fault, b"{}"
        if self.fault == "reset":
            return None
        connection = HTTPConnection("127.0.0.1", self.upstream, timeout=15)
        try:
            headers = {k: v for k, v in request.headers.items()
                       if k.lower() not in ("host", "connection", "content-length")}
            self.hooks("transmit")
            connection.request(request.command, request.path, data, headers)
            response = connection.getresponse()
            payload = response.read()
            self.hooks("response")
            return None if self.fault == "reset_response" else (response.status, payload)
        finally:
            connection.close()

    def serve(self):
        return _http(self.dispatch)


def cli(name, *args):
    if sandbox.SUITE == "test_conversation_flow":
        from p05.test_conversation_flow import codex
        if name != "codex":
            raise SystemExit(2)
        return codex(args)
    if name == "lia-agenthub":
        if args != ("higiene", "--once", "--json"):
            raise SystemExit(2)
        print(json.dumps({"v": 1, "ts": "2026-01-01T00:00:00Z", "host_ok": True, "estado": "ok",
                          "modo": {"limpar": False, "dry_run": False},
                          "recursos": {"ram_livre_gb": 8, "ram_uso_pct": 50, "cpu_pct": 5,
                                       "vram_gb": None, "vram_motivo": None, "disco": []},
                          "contagens": {"processos": 1, "processos_sem_consulta": 0, "candidatos_limpeza": 0},
                          "acoes": [], "recuperado": {"processos": 0, "ram_mb": 0},
                          "anomalias": [], "relatado_apenas": {"temporarios": [], "caches": [], "worktrees": []}}))
    elif args == ("--wait-fixture",):
        time.sleep(30)
    elif name in ("godot", "godot4"):
        print("4.4.1.stable.fixture")
    elif name in ("unity", "UnrealEditor"):
        print("fixture")
    elif args == ("--version",):
        print(f"{name} 0.0.1")
    elif name == "claude":
        print(json.dumps({"type": "result", "session_id": "fixture", "is_error": False, "result": "ok"}))
    elif name == "codex":
        print(json.dumps({"type": "thread.started", "thread_id": "fixture"}))
        print(json.dumps({"type": "turn.completed"}))
    else:
        raise SystemExit(2)
