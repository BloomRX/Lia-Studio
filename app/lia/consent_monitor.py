"""Observação local do pedido do Windows. Nenhuma ação sobre o broker."""
from __future__ import annotations

import ctypes
from threading import Event, Lock


WINDOW_NOTICE = 'Cancele o pedido "Segurança do Windows" que ficou aberto. A operação já foi negada.'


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


class ConsentRequest(Event):
    """Só observe janelas novas durante o pedido. Cancelar nunca depende do inventário."""

    def __init__(self):
        super().__init__()
        self._before = None
        self._remaining = None
        self._sampling = Lock()

    def prepare(self):
        try:
            self._before = consent_windows(include_hidden=True)
        except (OSError, ctypes.ArgumentError, ValueError):
            pass

    def visible(self):
        if self._before is None:
            return False
        with self._sampling:
            try:
                current = consent_windows()
            except (OSError, ctypes.ArgumentError, ValueError):
                return None  # Uma falha de leitura não confirma o fim da janela.
            # Um novo pedido de outro aplicativo não deve prolongar o aviso.
            if self._remaining is None:
                self._remaining = (current - self._before) or None
            else:
                self._remaining.intersection_update(current)
            return bool(self._remaining)
