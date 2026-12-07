#!/usr/bin/env python3
"""Launcher da Lia Studio.

Inicia o servidor local (stdlib puro). Para abrir a interface, acesse o endereço
impresso no terminal. Para empacotar no destino Windows, envolva este script com
Tauri/Electron ou gere um executável (PyInstaller/Nuitka) — a camada visual é a
mesma servida aqui.

Uso:
    python run.py            # porta 8080 (ou env PORT)
    HOST=0.0.0.0 PORT=8080 python run.py  # somente para preview/rede confiável
"""
import argparse
import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.lia import engine_process
from app.lia.local_server import active, enroll_owner, reset_owner
from app.lia.storage import StorageError, default_projects_dir, storage_id  # noqa: E402


def _instance(port, expected_store):
    # On Windows, a connection to a vacant loopback port can time out.
    with socket.socket() as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            pass
        else:
            return False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        connection.connect()
    except ConnectionRefusedError:
        return False
    try:
        connection.request("GET", "/api/headless/status")
        response = connection.getresponse()
        payload = json.loads(response.read(4097))
    except (OSError, ValueError, http.client.HTTPException):
        raise ValueError("a porta está em uso por um serviço incompatível") from None
    finally:
        connection.close()
    identity = {"api": "lia-studio-headless", "version": 1, "store": expected_store}
    if response.status != 200 or not isinstance(payload, dict) or any(payload.get(key) != value for key, value in identity.items()):
        raise ValueError("a porta está em uso por outro serviço ou por outro armazenamento do Studio")
    if payload.get("mode") != "coordinator":
        raise ValueError("o modo do proprietário está ativo nesta porta; encerre-o antes de iniciar o coordenador")
    return True


def _service_port(root, fallback):
    busy, info = active(root)
    if not busy:
        return fallback
    if info is None:
        raise TimeoutError("aguarde a descoberta da instância do Studio")
    if info["host"] != "127.0.0.1" or not 1 <= info["port"] <= 65535:
        raise ValueError("o armazenamento já está em uso por um Studio fora de loopback")
    return info["port"]


def ensure(port):
    root = default_projects_dir().resolve()
    expected_store = storage_id(root)
    port = _service_port(root, port)
    if _instance(port, expected_store):
        return {"url": f"http://127.0.0.1:{port}", "state": "reused"}
    env = dict(os.environ, HOST="127.0.0.1", PORT=str(port))
    script = Path(__file__).resolve()
    command = [sys.executable, str(script), "--coordinator"]
    bootstrap = engine_process.start(command, script.parent, env, handoff=True) if os.name == "nt" else None
    launcher = None if bootstrap else subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                        start_new_session=True)
    handed_off = False
    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            try:
                listening_port = _service_port(root, port)
                if _instance(listening_port, expected_store):
                    if bootstrap:
                        bootstrap.handoff()
                    handed_off = True
                    return {"url": f"http://127.0.0.1:{listening_port}", "state": "ready"}
            except TimeoutError:
                pass  # A competing startup can own the port before it answers.
            time.sleep(0.15)
        raise ValueError("o Studio não respondeu dentro do prazo")
    finally:
        if bootstrap:
            bootstrap.close()
        elif not handed_off and launcher.poll() is None:
            try:
                launcher.terminate()
            except ProcessLookupError:
                pass
            try:
                launcher.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    launcher.kill()
                except ProcessLookupError:
                    pass
                try:
                    launcher.wait(timeout=4)
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("o encerramento do servidor recém-iniciado não foi confirmado") from exc


def stop(port):
    root = default_projects_dir().resolve()
    expected_store = storage_id(root)
    port = _service_port(root, port)
    if not _instance(port, expected_store):
        return {"state": "stopped"}, 0
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("POST", "/api/headless/stop", '{"confirm":true}', {"Content-Type": "application/json"})
        response = connection.getresponse()
        payload = json.loads(response.read(8192))
        if response.status != 202:
            return payload, 1
    finally:
        connection.close()
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        busy, _ = active(root)
        if not busy:
            return {"state": "stopped"}, 0
        time.sleep(0.15)
    return {"error": "o serviço ainda está encerrando"}, 1


def _confirm_owner_reset(root):
    print(f"Armazenamento: {root}")
    print("A credencial anterior será invalidada e as autorizações emitidas antes da redefinição serão suspensas.")
    try:
        return input("Digite REDEFINIR CREDENCIAL para continuar com o Windows Hello: ") == "REDEFINIR CREDENCIAL"
    except (EOFError, KeyboardInterrupt):
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Servidor local do Lia Studio")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ensure", action="store_true", help="reutiliza ou inicia o serviço do coordenador")
    modes.add_argument("--coordinator", action="store_true", help="roda somente a API do coordenador em primeiro plano")
    modes.add_argument("--stop", action="store_true", help="encerra o serviço do coordenador quando ocioso")
    modes.add_argument("--init-owner", action="store_true", help="gera a credencial local do proprietário antes de iniciar o serviço")
    modes.add_argument("--reset-owner", action="store_true", help="redefine a credencial local com confirmação e Windows Hello")
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8080"))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("porta deve estar entre 1 e 65535")
    if args.init_owner or args.reset_owner:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("execute a operação no terminal privado do proprietário")
        try:
            root = default_projects_dir().resolve()
            token = reset_owner(root, confirm=lambda: _confirm_owner_reset(root)) if args.reset_owner else enroll_owner(root)
        except (OSError, StorageError) as error:
            print(str(error), file=sys.stderr)
            return 1
        print("Guarde a credencial do proprietário em local privado. Ela é exibida uma única vez.")
        print(token)
        return 0
    if args.ensure or args.stop:
        try:
            result, code = stop(args.port) if args.stop else (ensure(args.port), 0)
            print(json.dumps(result))
        except (OSError, StorageError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=True))
            return 1
        return code

    from app import server
    try:
        server.run(host=os.environ.get("HOST", "127.0.0.1"), port=args.port, coordinator_only=args.coordinator)
    except (OSError, StorageError, ValueError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
