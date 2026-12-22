"""Dono exclusivo do armazenamento durante uma execução do Studio."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from . import draft_jobs, engine_process, local_server, resource_admission
from .storage import Storage, StorageError, default_projects_dir

SHUTDOWN_SECONDS = 15


class StorageProxy:
    """O import do servidor não escolhe nem abre um armazenamento."""

    def __init__(self):
        self._store = None
        self._lock = threading.Lock()

    @property
    def projects_dir(self):
        return self._store.projects_dir if self._store is not None else default_projects_dir()

    @contextmanager
    def bind(self, store):
        with self._lock:
            if self._store is not None:
                raise StorageError("o processo já está atendendo outro armazenamento")
            self._store = store
        try:
            yield
        finally:
            with self._lock:
                self._store = None

    def __getattr__(self, name):
        if self._store is None:
            raise AttributeError(name)
        return getattr(self._store, name)


class Lifecycle:
    """Projeção conservadora enquanto o Storage ainda não tem o kernel de C3.

    Sem autoridade para refazer uma transição, sua presença bloqueia a
    preparação. O kernel assume attach, efeitos e finalização ao ser ligado.
    """

    def __init__(self, store):
        self.store = store
        self.path = store.projects_dir / "lia_lifecycle.json"

    @staticmethod
    def _initial_timeout():
        # Sem registro prévio e com L1 possivelmente ocupada, não há projeção
        # dos projetos. Distinguir o aviso de um registro vazio autoritativo.
        return {"unclean_shutdown": True, "uninitialized": True, "projects": {},
                "seq": 0, "sha_prev": None, "replay": {}, "tombstones": {}}

    def attach(self):
        with self.store.stage_lock:
            if self.path.is_symlink():
                raise StorageError("registro de ciclo de vida inválido")
            self.projects = None
            if self.path.exists():
                data = self.store._read_json(self.path)
                if data == self._initial_timeout() and not self.store._backup_path(self.path).exists():
                    return
                self.projects = data.get("projects")
                if not isinstance(self.projects, dict):
                    raise StorageError("registro de ciclo de vida inválido")
            elif self.store._backup_path(self.path).exists():
                raise StorageError("recupere o registro de ciclo de vida antes de continuar")

    def check_preparation(self, pid):
        entry = self.store.get_entry(pid)
        if not entry:
            raise StorageError("projeto ausente no índice")
        if entry.get("archived") or entry.get("status") == "arquivado":
            raise StorageError("projeto arquivado")
        record = self.projects.get(pid) if self.projects is not None else {"state": "open"}
        if not isinstance(record, dict):
            raise StorageError("diverged")
        for item in (entry, record):
            if item.get("delete_blocked"):
                raise StorageError("delete_blocked")
            if item.get("transition") is not None or item.get("state") in ("pending", "closing", "committing"):
                raise StorageError("transição pendente")
        if (record.get("state") != "open" or entry.get("status", "ativo") != "ativo"
                or entry.get("state", "open") != "open"):
            raise StorageError("diverged")
        folder = self.store._project_folder(entry).resolve()
        for other in self.store.list_projects():
            if other["id"] != pid and self.store._project_folder(other).resolve().is_relative_to(folder):
                raise StorageError("delete_blocked")

    def unclean_shutdown(self):
        # O prazo pode ter vencido com L1 ocupada. Não chamar _write_json,
        # que espera por L1, nem substituir dados corrompidos por um registro vazio.
        self.store._check_root()
        path = self.path
        if path.is_symlink():
            raise StorageError("registro de ciclo de vida inválido")
        if path.exists():
            raw = path.read_bytes()
            previous = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            record = json.loads(previous)
            data = record.get("data", record)
            if data == self._initial_timeout():
                return
            # Uma mudança de bytes com o mesmo seq pareceria uma bifurcação.
            data["seq"] = data.get("seq", 0) + 1
            data["sha_prev"] = hashlib.sha256(raw).hexdigest()
        else:
            previous = None
            record = data = self._initial_timeout()
        data["unclean_shutdown"] = True
        self.store._write_shutdown_marker(json.dumps(record, ensure_ascii=False), expected=previous)


class Admissions:
    def __init__(self, *, accepting):
        self.condition = threading.Condition(threading.Lock())
        self.accepting = accepting
        self.global_inflight = 0

    @contextmanager
    def request(self):
        with self.condition:
            admitted = self.accepting
            if admitted:
                self.global_inflight += 1
        try:
            yield admitted
        finally:
            if admitted:
                with self.condition:
                    self.global_inflight -= 1
                    self.condition.notify_all()


class Runtime(Admissions):
    def __init__(self, store, httpd):
        super().__init__(accepting=False)
        self.storage = store
        self.httpd = httpd
        self.kernel = getattr(store, "kernel", None) or Lifecycle(store)
        self._owner_thread = threading.current_thread()
        self._worker = None
        self._http_error = None
        self._stop = threading.Event()
        self._activities = set()

    def attach(self):
        self.kernel.attach()
        if self.httpd is not None:
            self.httpd.runtime_owner = self
        with self.condition:
            self.accepting = True

    def close_admissions(self):
        with self.condition:
            self.accepting = False
        self._stop.set()

    def start_http(self):
        def serve():
            try:
                self.httpd.serve_forever()
            except Exception as error:
                self._http_error = error
            finally:
                self._stop.set()

        worker = threading.Thread(target=serve, name="lia-studio-local-api", daemon=True)
        worker.start()
        self._worker = worker

    def wait(self):
        while not self._stop.wait(0.25):
            pass  # espera interrompível por Ctrl+C também no Windows
        if self._http_error is not None:
            raise self._http_error

    def register_activity(self, worker):
        """Registrar a thread já iniciada antes de a requisição ou atividade pai sair."""
        if worker.ident is None:
            raise RuntimeError("atividade ainda não iniciada")
        with self.condition:
            self._activities.add(worker)

    def _join_activities(self):
        # Os adaptadores anteriores a C4b iniciam Thread(target=...) sem
        # devolver o waiter. shutdown fecha o Job, não espera a gravação do
        # histórico. Incluí-los sem esperar por threads da GUI ou por clientes.
        def activity(thread):
            target = getattr(thread, "_target", None)
            module = getattr(target, "__module__", None)
            return isinstance(module, str) and module.startswith("app.lia.")

        exclude = {self._owner_thread, threading.current_thread()}
        while True:
            before = set(threading.enumerate())
            legacy = {t for t in before - exclude if activity(t)}
            with self.condition:
                workers = self._activities | legacy
                self._activities.clear()
            if not workers and set(threading.enumerate()) <= before:
                return
            for worker in workers:
                if worker.ident is not None:
                    worker.join()
            # Um waiter pode ter iniciado outro (fila ou cadeia) durante o join.

    def _drain(self):
        self.close_admissions()
        # A GUI pode sair sem emitir closed. Revogue antes de aguardar o HTTP
        # e antes de um possível encerramento forçado por prazo de desligamento.
        session = getattr(self.httpd, "desktop_session", None)
        if session is not None:
            session.close()
        if hasattr(self.kernel, "close_admissions"):
            self.kernel.close_admissions()
        if self._worker is not None:
            if self._worker.is_alive():
                self.httpd.shutdown()
            self._worker.join()
        with self.condition:
            self.condition.wait_for(lambda: self.global_inflight == 0)

        if hasattr(self.kernel, "cancel_leases"):
            self.kernel.cancel_leases()
        with draft_jobs._lock:
            handles = [handle for key, handle in draft_jobs._active.items()
                       if key[0] == str(self.storage.projects_dir)]
        for handle in handles:
            handle.cancel()
        # shutdown pode retirar o Job do registro enquanto o callback de
        # wait ainda está ativo. Guardar as referências antes de cancelá-lo.
        with engine_process._jobs_lock:
            jobs = tuple(engine_process._active_jobs)
        engine_process.shutdown()
        for job in jobs:
            with job._wait_lock:
                pass
        self._join_activities()
        if hasattr(self.kernel, "mark_uncertain"):
            self.kernel.mark_uncertain()
        resource_admission.configure(None)

    def shutdown(self):
        # O orçamento inclui até as chamadas bloqueantes sem argumento timeout.
        # Só a thread proprietária pode sair do contexto de local_server.claim.
        deadline = time.monotonic() + SHUTDOWN_SECONDS
        complete = threading.Event()

        def finish():
            try:
                self._drain()
            except BaseException:
                # Não expor exceções das atividades. Falha na drenagem também
                # impede devolver a raiz enquanto houver escritores possíveis.
                return
            complete.set()

        try:
            drain = threading.Thread(target=finish, name="lia-studio-shutdown", daemon=True)
            drain.start()
            drain.join(max(0, deadline - time.monotonic()))
            if complete.is_set() and not drain.is_alive() and time.monotonic() < deadline:
                return
        except BaseException:
            # Inclusive um segundo Ctrl+C não pode desempilhar o claim.
            pass
        try:
            self.kernel.unclean_shutdown()
        finally:
            os._exit(3)


@contextmanager
def owned_runtime(root: Path, httpd, mode: str, *, host: str | None = None):
    """Um único ciclo de vida para o servidor, a janela e a preparação CLI."""
    from .. import server

    if mode not in ("server", "desktop", "cli") or (httpd is None) != (mode == "cli"):
        raise ValueError("modo de execução inválido")
    address = httpd.server_address if httpd is not None else ("127.0.0.1", 0)
    with local_server.claim(root, address):
        proxy = server.storage
        if isinstance(proxy, StorageProxy):
            store = server._ServerStorage(root)
            binding = proxy.bind(store)
        else:
            # Uma shell embutida pode fornecer Storage diretamente.
            if proxy.projects_dir != root:
                raise StorageError("armazenamento diferente da raiz reservada")
            store = proxy if isinstance(proxy, Storage) else Storage(root)
            binding = nullcontext()
        owner = Runtime(store, httpd)
        with binding:
            try:
                server.configure_local_runtime(httpd, address[0] if host is None else host)
                owner.attach()
                yield owner
            finally:
                owner.shutdown()
