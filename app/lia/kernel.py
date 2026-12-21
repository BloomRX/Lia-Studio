"""Ordenação dos efeitos de uma raiz já reservada pelo dono do Studio.

O adaptador de persistência fornece stage_lock, attach() (projeção reconciliada
da C3a) e commit(pid, action, token, request_id) (recibo de replay). Ambos os
métodos rodam sob L1. G é folha e protege apenas os dados em memória.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import nextafter
import threading
from time import monotonic as clock
from typing import Callable, Iterable, Protocol


class Activity(Protocol):
    """Sondas imediatas. busy inclui filas persistidas na revalidação sob L1."""

    def busy(self, pid: str) -> bool: ...
    def drafts(self, pid: str) -> frozenset[str]: ...
    def cancel_drafts(self, pid: str, jobs: frozenset[str]) -> Iterable[Callable]:
        """Sob L1, registra os pedidos e devolve os sinais para envio fora de L1."""
        ...


class KernelError(Exception):
    def __init__(self, code: str, status: int = 409, **details):
        super().__init__(code)
        self.code = code
        self.status = status
        self.payload = {"code": code, **details}
        self.headers = {"X-Lia-Outcome": "unknown"} if code == "commit_unknown" else {}


@dataclass
class _Gate:
    state: str
    lineage: str
    epoch: int
    transition_id: object | None = None
    inflight: int = 0
    # Sob G, permanece registrado quem pode enviar ou ainda está enviando.
    leases: set[Lease] = field(default_factory=set)
    requests: deque[str] = field(default_factory=deque)

    @property
    def token(self):
        return f"{self.lineage}.{self.epoch}"

    def current(self):
        return {"state": self.state, "token": self.token}

    def transmitting(self):
        return any(lease.transmitting for lease in self.leases)

    def drained(self):
        return self.inflight == 0 and not self.transmitting()


class Lease:
    def __init__(self, kernel, gate, kind, cancel):
        self._kernel = kernel
        self._gate = gate
        self.kind = kind
        self.cancel = cancel
        self.transmitting = False
        self.revoked = False

    def _revoke(self):
        """Sob G, impedir novos envios. O envio em curso conserva o cancelamento."""
        self.revoked = True
        if not self.transmitting:
            self._gate.leases.discard(self)

    @contextmanager
    def transmit(self):
        kernel, gate = self._kernel, self._gate
        if kernel.stage_lock.held_by_me():
            raise AssertionError("transmissão sob L1")
        with kernel.G:
            kernel._check_accepting()
            if gate.state != "open" or self.revoked or self.transmitting:
                raise KernelError("refused", transmitted=False)
            self.transmitting = True
        try:
            kernel.hook("between_check_and_send")
            yield
        finally:
            with kernel.G:
                self.transmitting = False
                if self.revoked:
                    gate.leases.discard(self)
                kernel.G.notify_all()


_STATE_ERRORS = {"archived": "project_archived", "closing": "transition_in_progress",
                 "committing": "transition_in_progress", "diverged": "diverged", "deleted": "deleted"}
_SOURCES = {"archive": {"open"}, "reopen": {"archived"}, "delete": {"open", "archived"},
            "accept-index": {"diverged"}}


class Kernel:
    def __init__(self, storage, activity: Activity, *, hook: Callable | None = None):
        self.storage = storage
        self.stage_lock = storage.stage_lock
        self.activity = activity
        self.hook = hook or (lambda name: None)
        self.G = threading.Condition(threading.Lock())
        self.accepting = False
        self.global_inflight = 0
        self._seq = 0
        self._gates: dict[str, _Gate] = {}
        self._replay: dict[str, dict] = {}
        self._pending: dict[str, tuple] = {}

    def attach(self):
        """Uma vez por boot, antes de iniciar o atendimento."""
        with self.stage_lock:
            with self.G:
                if self.accepting or self._gates:
                    raise RuntimeError("kernel já inicializado")
            data = self.storage.attach()
            gates = {pid: _Gate(p["state"], p["lineage"], p["epoch"])
                     for pid, p in data["projects"].items()}
            with self.G:
                self._gates = gates
                for pid, records in data["replay"].items():
                    for record in records:
                        self._remember(gates[pid], record)
                self.accepting = True

    def _remember(self, gate, record):
        # O limite é por projeto, a identidade da requisição é global à raiz.
        if len(gate.requests) == 64:
            del self._replay[gate.requests.popleft()]
        rid = record["request_id"]
        gate.requests.append(rid)
        self._replay[rid] = record

    @property
    def seq(self):
        with self.G:
            return self._seq

    def on_write(self, path, committed: bool):
        if committed:
            with self.G:
                self._seq += 1

    def _gate(self, pid):
        if pid not in self._gates:
            raise KernelError("project_not_found", 404)
        return self._gates[pid]

    def current(self, pid):
        with self.G:
            return self._gate(pid).current()

    def close_admissions(self):
        with self.G:
            self.accepting = False
            self.G.notify_all()

    def cancel_leases(self):
        with self.G:
            leases = [lease for gate in self._gates.values() for lease in gate.leases]
            for lease in leases:
                lease._revoke()
        for lease in leases:
            lease.cancel()

    def _check_accepting(self):
        if not self.accepting:
            raise KernelError("shutting_down", 503)

    @contextmanager
    def request(self):
        """Contador global de requisições, inclusive de leitura."""
        with self.G:
            self._check_accepting()
            self.global_inflight += 1
        try:
            yield
        finally:
            with self.G:
                self.global_inflight -= 1
                self.G.notify_all()

    def _admissible(self, pid, token):
        self._check_accepting()
        gate = self._gate(pid)
        if gate.state != "open":
            raise KernelError(_STATE_ERRORS[gate.state], current=gate.current())
        if token is not None and token != gate.token:
            raise KernelError("lifecycle_stale", current=gate.current())
        return gate

    @contextmanager
    def _admission(self, pid, token):
        with self.G:
            yield self._admissible(pid, token)

    @contextmanager
    def admit(self, pid, kind, token=None):
        with self._admission(pid, token) as gate:
            gate.inflight += 1
        try:
            yield
        finally:
            with self.G:
                gate.inflight -= 1
                self._seq += 1
                self.G.notify_all()

    @contextmanager
    def lease(self, pid, kind, cancel, token=None):
        with self._admission(pid, token) as gate:
            lease = Lease(self, gate, kind, cancel)
            gate.leases.add(lease)
        try:
            yield lease
        finally:
            with self.G:
                lease._revoke()
                self.G.notify_all()

    @contextmanager
    def _stage(self, deadline):
        remaining = deadline - clock()
        if remaining <= 0 or not self.stage_lock.acquire(timeout=remaining):
            raise KernelError("transition_timeout")
        try:
            yield
        finally:
            self.stage_lock.release()

    def _prepare(self, pid, gate, cancel_inflight, deadline, *, had_leases):
        if self.activity.busy(pid):
            raise KernelError("project_busy")
        jobs = self.activity.drafts(pid)
        if not cancel_inflight:
            if jobs or had_leases:
                raise KernelError("inflight")
            return jobs
        # Sinalizar só os leases ainda ativos após as sondas, inclusive os
        # revogados cujo envio segue em outra thread. Callbacks fora de G e L1.
        with self.G:
            leases = tuple(gate.leases)
        for lease in leases:
            lease.cancel()
        if jobs:
            with self._stage(deadline):
                signals = tuple(self.activity.cancel_drafts(pid, jobs))
            for signal in signals:
                signal()
        return jobs

    def _drain(self, gate, deadline):
        if self.stage_lock.held_by_me():
            raise AssertionError("drenagem sob L1")
        with self.G:
            uncertain = gate.transmitting()
            while not gate.drained():
                remaining = deadline - clock()
                if remaining <= 0 or not self.G.wait(remaining):
                    raise KernelError("effect_in_progress", uncertain=uncertain)

    def _revalidate(self, pid, gate, owner, cancelled, cancel_inflight, deadline):
        if self.activity.busy(pid) or self.activity.drafts(pid) - cancelled:
            raise KernelError("project_busy")
        with self.G:
            if gate.state != "closing" or gate.transition_id is not owner:
                raise KernelError("transition_in_progress")
            if not cancel_inflight and gate.leases:
                raise KernelError("inflight")
            if not gate.drained():
                raise KernelError("effect_in_progress", uncertain=gate.transmitting())
            if clock() >= deadline:
                raise KernelError("transition_timeout")
            for lease in tuple(gate.leases):
                lease._revoke()
            gate.state = "committing"

    def _commit(self, gate, pid, action, token, request_id, *, store=None):
        try:
            record = (self.storage if store is None else store).commit(pid, action, token, request_id)
            result = record["result"]
            lineage, epoch = record["to_token"].rsplit(".", 1)
            with self.G:
                gate.state = result["state"]
                gate.lineage, gate.epoch = lineage, int(epoch)
                self._remember(gate, record)
                self._seq += 1
                gate.transition_id = None
                self.G.notify_all()
                return {"result": dict(result), "replayed": False, "current": gate.current()}
        except KernelError:
            # Recusa explícita do adaptador antes da primeira gravação.
            raise
        except Exception as exc:
            with self.G:
                gate.state = "diverged"
                gate.transition_id = None
                self._seq += 1
                self.G.notify_all()
            raise KernelError("commit_unknown", 500) from exc

    def _preflight(self, identity, request_id):
        """Sob G, mesmo replay e CAS para o adaptador local e para a drenagem."""
        pid, action, token = identity
        if not token or not request_id:
            raise KernelError("precondition_required", 428)
        record = self._replay.get(request_id)
        if record:
            if (record["pid"], record["action"], record["from_token"]) != identity:
                raise KernelError("idempotency_conflict")
            return {"result": dict(record["result"]), "replayed": True,
                    "current": self._gate(pid).current()}
        if request_id in self._pending:
            if self._pending[request_id] != identity:
                raise KernelError("idempotency_conflict")
            raise KernelError("transition_in_progress")
        gate = self._gate(pid)
        if token != gate.token:
            raise KernelError("lifecycle_stale", current=gate.current())
        if action not in _SOURCES:
            raise KernelError("invalid_action", 400)
        if gate.state not in _SOURCES[action]:
            raise KernelError(_STATE_ERRORS.get(gate.state, "project_open"), current=gate.current())

    def transition(self, pid, action, token, request_id, cancel_inflight=False, deadline_total=5):
        if self.stage_lock.held_by_me():
            raise KernelError("transition_under_stage_lock", 500)
        start = clock()
        deadline = start + deadline_total
        # Se a soma arredondou para cima, até uma leitura no mesmo tick
        # pediria mais que o orçamento. Corrigir uma vez para todas as etapas.
        if deadline - start > deadline_total:
            deadline = nextafter(deadline, start)
        cancel_inflight = cancel_inflight is True
        owner = object()
        identity = (pid, action, token)
        with self.G:
            self._check_accepting()
            replay = self._preflight(identity, request_id)
            if replay is not None:
                return replay
            gate = self._gate(pid)
            previous = gate.state
            # B3 decide no fechamento, mesmo que o envio termine durante as sondas.
            had_leases = bool(gate.leases)
            self._pending[request_id] = identity
            gate.state, gate.transition_id = "closing", owner
        try:
            cancelled = self._prepare(pid, gate, cancel_inflight, deadline, had_leases=had_leases)
            self._drain(gate, deadline)
            self.hook("after_drain_before_commit")
            with self._stage(deadline):
                self._revalidate(pid, gate, owner, cancelled, cancel_inflight, deadline)
                return self._commit(gate, pid, action, token, request_id)
        finally:
            with self.G:
                del self._pending[request_id]
                if gate.transition_id is owner:
                    gate.state, gate.transition_id = previous, None
                    self.G.notify_all()
