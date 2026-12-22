"""Observação local do pedido do Windows. Nenhuma ação sobre o broker."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
from threading import Event, Lock
from time import monotonic, time_ns


def consent_windows(*, include_hidden=False):
    """Somente identidades efêmeras de janelas do broker na sessão atual."""
    from ctypes import wintypes
    from . import engine_process
    from .coord.windows_processes import Windows

    brokers = {pid: row["birth"] for pid, row in Windows().snapshot().items()
               if not row["foreign"] and row["image"] == "credentialuibroker.exe"}
    callback, enumerate_windows, visible, _, _, _, owner = engine_process._dialog_api()
    found = set()

    @callback
    def inspect(hwnd, _):
        pid = wintypes.DWORD()
        if owner(hwnd, ctypes.byref(pid)) and pid.value in brokers and (include_hidden or visible(hwnd)):
            found.add((pid.value, brokers[pid.value], hwnd))
        return True

    if not enumerate_windows(inspect, 0):
        raise OSError("inventário de janelas indisponível")
    return found


TRACE_FILE = "consentimento.jsonl"
_EVENTS = frozenset("""
    inicio thread_inicio pedido criado falha_pedido consulta status dona_ausente
    fechamento revogado cancel cancel_retorno estado_final close close_retorno close_omitido
    janela_visivel janela_ausente inventario_indisponivel thread_fim prazo aviso
    aviso_confirmado fechamento_adiado falha_preparacao saida
""".split())


def valid_record(row):
    return (type(row) is dict and {"evento", "ms", "utc_ms"} <= row.keys()
            and row.keys() <= {"evento", "ms", "utc_ms", "status", "hr"}
            and type(row["evento"]) is str and row["evento"] in _EVENTS
            and all(type(value) is int and 0 <= value <= 2**63 - 1
                    for key, value in row.items() if key != "evento")
            and row.get("status", 0) in (0, 1, 2, 3) and row.get("hr", 0) <= 0xffffffff)


class Trace:
    """Os únicos destinos são a memória da sonda e o perfil descartável da bancada."""

    def __init__(self, stream=None, *, capture=False):
        self._start = monotonic()
        self._lock = Lock()
        self._stream = stream
        self.events = [] if capture else None

    @classmethod
    def package(cls):
        if os.environ.get("LIA_CONSENT_TRACE") == "1":
            try:
                root = Path.cwd()
                if (root.name == "perfil" and (root / "bancada").is_file()
                        and Path(os.environ.get("LIA_PROJECTS_DIR", "")) == root / "store"):
                    return cls((root / TRACE_FILE).open("x", encoding="ascii", buffering=1))
            except OSError:
                pass
        return cls()

    def log(self, event, *, status=None, hr=None):
        with self._lock:
            if self._stream is None and self.events is None:
                return
            row = dict(evento=event, ms=int((monotonic() - self._start) * 1000), utc_ms=time_ns() // 10**6)
            if status is not None:
                row["status"] = status
            if hr is not None:
                row["hr"] = hr & 0xffffffff
            if not valid_record(row):
                return
            if self.events is not None:
                self.events.append(row)
            if self._stream is not None:
                try:
                    self._stream.write(json.dumps(row) + "\n")
                except OSError:
                    pass

    def finish(self):
        self.log("saida")
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.close()
                except OSError:
                    pass
                self._stream = None


class ConsentRequest(Event):
    """A revogação não depende da criação da operação nem de uma leitura do desktop."""

    def __init__(self, trace):
        super().__init__()
        self.trace = trace
        self._sampling = Lock()
        self._revoking = Lock()
        self._before = None
        self._sample_at = 0
        self.requested = False
        self.terminal_at = None
        self.visible = None
        self.seen_at = None
        self.absent_since = None
        self.cancelled_at = None

    def set(self):
        with self._revoking:
            if not self.is_set():
                self.cancelled_at = monotonic()
                super().set()
                self.trace.log("revogado")

    def prepare(self, foreground):
        try:
            self._before = consent_windows(include_hidden=True)
        except (OSError, ctypes.ArgumentError, ValueError):
            self.trace.log("inventario_indisponivel")

    def requesting(self):
        self.requested = True
        self.trace.log("pedido")

    def created(self, hr):
        self.trace.log("criado" if hr >= 0 else "falha_pedido", hr=hr)
        if hr < 0:
            self.terminal_at = monotonic()  # Nenhuma operação para cancelar.

    @property
    def terminal(self):
        return self.terminal_at is not None

    @property
    def seen(self):
        return self.seen_at is not None

    def observe(self):
        if not self.requested or self._before is None:
            return
        with self._sampling:
            now = monotonic()
            if now < self._sample_at:
                return
            first = not self._sample_at
            self._sample_at = now + .1
            try:
                visible = bool(consent_windows() - self._before)
            except (OSError, ctypes.ArgumentError, ValueError):
                visible = None
            if first or visible != self.visible:
                self.visible = visible
                self.absent_since = monotonic() if visible is False else None
                if visible and not self.seen:
                    self.seen_at = monotonic()
                self.trace.log({True: "janela_visivel", False: "janela_ausente",
                                None: "inventario_indisponivel"}[visible])

    def cancel_ready(self, start):
        self.observe()
        if self.seen:
            return monotonic() >= self.seen_at + .15
        return monotonic() >= start + 3

    def settled(self, since):
        """Janela tardia e transição entre janelas exigem ausência estável."""
        if not self.requested:
            return True
        self.observe()
        # O tempo gasto dentro de Request não conta como ausência depois de Cancel.
        with self._sampling:
            return (self.terminal and self.visible is False
                    and monotonic() - max(since, self.absent_since, self.terminal_at) >= (.5 if self.seen else 2))
