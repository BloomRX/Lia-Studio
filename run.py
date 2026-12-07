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

from app.lia.storage import default_projects_dir, storage_id  # noqa: E402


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
        if response.status == 200 and payload == {"api": "lia-studio-headless", "version": 1, "store": expected_store}:
            return True
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    raise ValueError("a porta está em uso por outro serviço ou por outro armazenamento do Studio")


def ensure(port):
    expected_store = storage_id(default_projects_dir())
    url = f"http://127.0.0.1:{port}"
    if _instance(port, expected_store):
        return {"url": url, "state": "reused"}
    env = dict(os.environ, HOST="127.0.0.1", PORT=str(port))
    launcher = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve())], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )
    deadline = time.monotonic() + 12
    try:
        while time.monotonic() < deadline:
            try:
                if _instance(port, expected_store):
                    return {"url": url, "state": "ready"}
            except TimeoutError:
                pass  # A competing startup can own the port before it answers.
            time.sleep(0.15)
    except (OSError, ValueError):
        if launcher.poll() is None:
            launcher.terminate()
            launcher.wait(timeout=4)
        raise
    if launcher.poll() is None:
        launcher.terminate()
        launcher.wait(timeout=4)
    raise ValueError("o Studio não respondeu dentro do prazo")


def main() -> int:
    parser = argparse.ArgumentParser(description="Servidor local do Lia Studio")
    parser.add_argument("--ensure", action="store_true", help="reutiliza ou inicia o Studio em loopback")
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8080"))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("porta deve estar entre 1 e 65535")
    if args.ensure:
        try:
            print(json.dumps(ensure(args.port)))
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=True))
            return 1
        return 0

    from app import server
    server.run(host=os.environ.get("HOST", "127.0.0.1"), port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
