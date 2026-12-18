"""Controles históricos de CA-1. Cada par revisão/caso tem um processo e raiz.

python tests/p05/history.py [--revision 80e9b54|bef100b] [--case B1|B7|B10|B12|U1|U3|U9]

RED exige observar a regressão no fluxo legado. Erro de preparação, teste
ausente, timeout ou resultado inesperado falham o comando. Esses recortes
não substituem as matrizes de aceitação das próximas fatias.
"""
import sys
from pathlib import Path

CASES = ("B1", "B7", "B10", "B12", "U1", "U3", "U9")


def main():
    import argparse
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", choices=verify_alpha.bench.HISTORY)
    parser.add_argument("--case", choices=CASES)
    args = parser.parse_args()
    ok = True
    for ref in ([args.revision] if args.revision else verify_alpha.bench.HISTORY):
        for case in ([args.case] if args.case else CASES):
            result = verify_alpha.check(f"CA-1 {ref} {case}", [sys.executable, "--history", ref, case])
            ok &= result
    return 0 if ok else 1


def _snapshot(ref):
    from p05 import sandbox
    from io import BytesIO
    from zipfile import ZipFile
    import subprocess

    sha = sandbox.bench.HISTORY[ref]
    source = sandbox.ROOT / "source"
    source.mkdir()
    archive = subprocess.run(["git", "-C", str(sandbox.bench.REPO), "archive", "--format=zip", sha, "app"],
                             cwd=sandbox.ROOT, timeout=20, check=True, capture_output=True)
    with ZipFile(BytesIO(archive.stdout)) as files:
        if files.comment != sha.encode("ascii"):
            raise RuntimeError("revisão do arquivo divergente")
        for entry in files.infolist():
            path = source / entry.filename
            if not path.is_relative_to(source / "app") or ".." in path.parts:
                raise RuntimeError("entrada inesperada no arquivo histórico")
            if not entry.is_dir():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(files.read(entry))
    if "app" in sys.modules or not (source / "app/__init__.py").is_file():
        raise RuntimeError("snapshot não isolado")
    sys.path.insert(0, str(source))
    return source


def _post(port, path, body):
    from http.client import HTTPConnection
    import json
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _backend(ref, case, source):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from app import server
    from app.lia.storage import Storage, INDEX_FILE
    from p05 import fakes

    if Path(server.__file__) != source / "app/server.py":
        raise RuntimeError("servidor de outra revisão")
    store = server.storage
    pid = store.create_project("Controle")["id"]
    if case == "B12":
        store.archive_project(pid)
        if not store.get_entry(pid)["archived"]:
            raise RuntimeError("arquivamento não confirmado")
        (store.projects_dir / INDEX_FILE).write_bytes(b"{")
        store.recover_json(INDEX_FILE, confirm=True)
        reopened = Storage(store.projects_dir).get_entry(pid)
        return reopened["archived"] is False, "backup ativo reativou o projeto (a)"

    with server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, args=(.02,))
        worker.start()
        try:
            port = httpd.server_port
            base = f"/api/projects/{pid}"
            if case == "B10":
                status, _ = _post(port, base + "/archive", {})
                return status == 200 and store.get_entry(pid)["archived"], "archive sem cabeçalhos retornou 200"

            # As duas revisões só expõem o POST legado. Em B7 observar a
            # ausência da reserva e o envio tardio sem inferir um fence de 404.
            data = {"prompt": "fixture", "model": "fixture", "confirm": True}
            if ref == "bef100b":
                data["project_id"] = pid
            with fakes.Model().serve() as model, ThreadPoolExecutor(1) as pool:
                proxy = fakes.FaultProxy(port)
                with proxy.serve() as through:
                    if case == "B1":
                        arrived, release = model.hooks.pause("probe")
                    else:
                        arrived, release = proxy.hooks.pause("request")
                    future = pool.submit(_post, through, "/api/providers/local-model/chat", data)
                    try:
                        if not arrived.wait(5) or model.received:
                            raise RuntimeError("barreira histórica não confirmada")
                        if case == "B1":
                            status, _ = _post(port, base + "/archive", {"cancel_inflight": True})
                            if status != 200 or not store.get_entry(pid)["archived"]:
                                raise RuntimeError("arquivamento não confirmado")
                        else:
                            status, reservation = _post(port, base + "/chat/reservations", {})
                    finally:
                        release.set()
                    chat, reply = future.result(10)
                    count = len(model.received)
                    if case == "B7":
                        return (status == 400 and reservation.get("error") == "rota não encontrada"
                                and chat == 200 and count == 1,
                                "sem rota de reserva, POST retido chegou ao modelo")
                    if chat == 409 and count == 0:
                        return (reply.get("transmitted") is not False,
                                "revalidação recusou sem transmitted:false")
                    return chat == 200 and count == 1, "transmissão após arquivamento"
        finally:
            httpd.shutdown()
            worker.join(5)
            if worker.is_alive():
                raise RuntimeError("servidor histórico não encerrou")


def reproduce(ref, case):
    from p05 import sandbox
    import subprocess

    if case not in CASES:
        raise ValueError("controle desconhecido")
    source = _snapshot(ref)
    if case.startswith("U"):
        script = sandbox.bench.TESTS / "p05/history_ui.cjs"
        result = subprocess.run([sandbox.policy.node, str(script), case], cwd=source,
                                capture_output=True, timeout=10)
        if result.returncode:
            raise SystemExit(f"falha no controle Node {case} (exit {result.returncode})")
        red = result.stdout.strip() == b"RED"
        detail = {"U1": "GET antigo montou o compositor ativo em outra aba",
                  "U3": "Y preservado, X sem estado not_sent",
                  "U9": "queda sem GET nem fence"}[case]
    else:
        red, detail = _backend(ref, case, source)
    if not red:
        raise SystemExit(f"{ref} {case} não reproduzido")
    print(f"{ref} {case} RED (recorte histórico) — {detail}")


if __name__ == "__main__":
    raise SystemExit(main())
