"""Um único pedido do Windows Hello, sem abrir o Studio nem autorizar uma operação.

Execute em um terminal Windows em primeiro plano. Escolha uma variante por ensaio.
Saída 0 para janela vista e retirada após Cancel, 1 para inconclusivo, 4 se restou janela.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
from threading import Thread
from time import monotonic, sleep

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import windows_consent
from app.lia.consent_monitor import ConsentRequest, Trace
from app.lia.coord.windows_processes import Windows

WINDOW_LEFT = 4


class Probe(ConsentRequest):
    def __init__(self, early):
        super().__init__(Trace(capture=True))
        self.early = early
        self.reason = None

    def prepare(self, foreground):
        # Não vincule a sonda a um aplicativo arbitrário se o foco mudou.
        pid = wintypes.DWORD()
        user = ctypes.WinDLL("user32", winmode=0x800)
        owner = windows_consent._signature(user, "GetWindowThreadProcessId", wintypes.DWORD,
                                           wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        owner(foreground, ctypes.byref(pid))
        row = Windows().snapshot().get(pid.value)
        if not row or row["foreign"] or row["image"] not in (
                "windowsterminal.exe", "windowsterminalpreview.exe", "conhost.exe", "openconsole.exe"):
            self.reason = "O terminal precisa estar em primeiro plano. Traga-o para a frente e repita a sonda."
            raise OSError(self.reason)
        super().prepare(foreground)
        if self._before is None:
            self.reason = "Inventário de janelas indisponível."
            raise OSError("inventário indisponível")

    def cancel_ready(self, start):
        # Só a variante diagnóstica precoce força Cancel antes do desenho.
        return self.early or super().cancel_ready(start)

    def created(self, hr):
        super().created(hr)
        if self.early and hr >= 0:
            self.set()

    def observe(self):
        super().observe()
        if not self.early and self.visible:
            self.set()


def measure(early):
    start = monotonic()
    request = Probe(early)
    trace = request.trace
    trace.log("inicio")

    def run():
        trace.log("thread_inicio")
        try:
            # Uma API de presença, sem resumo, sessão, armazenamento ou repetição.
            # Até uma verificação bem-sucedida é descartada.
            windows_consent.verify_at_desktop(
                "Lia Studio — teste de cancelamento. Nenhuma operação será autorizada.",
                deadline=start + 10, cancel=request)
        except Exception:
            if not request.requested:
                trace.log("falha_preparacao")
        finally:
            trace.log("thread_fim")

    worker = Thread(target=run, name="LiaConsent", daemon=True)
    worker.start()
    # O limite externo também cobre Request, Cancel ou Close nativo bloqueado.
    while monotonic() - start < 16:
        request.observe()
        if not worker.is_alive():
            if not request.requested or request.settled(request.cancelled_at or start):
                break
            sleep(.05)
        else:
            worker.join(.05)
    else:
        request.set()
        trace.log("prazo")
    trace.finish()
    events = trace.events.copy()
    names = [event["evento"] for event in events]
    gone = not request.visible if request.seen and request.visible is not None else None
    elapsed = None
    if gone and "cancel" in names:
        first = names.index("cancel")
        last = max((i for i, name in enumerate(names) if name == "janela_ausente"), default=-1)
        if last > first and (early or names.index("janela_visivel") < first):
            elapsed = events[last]["ms"] - events[first]["ms"]
    withdrawn = (elapsed is not None and request.terminal and not worker.is_alive() and "prazo" not in names
                 and any(e["evento"] == "cancel_retorno" and e["hr"] < 0x80000000 for e in events))
    code = WINDOW_LEFT if request.visible else (0 if withdrawn else 1)
    return code, dict(modo="cedo" if early else "visivel", vista=request.seen,
                      restou=request.visible, sumiu=gone, cancel_ate_ausencia_ms=elapsed,
                      duracao_ms=int((monotonic() - start) * 1000),
                      codigo=code, motivo=request.reason, eventos=events)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    variant = parser.add_mutually_exclusive_group(required=True)
    variant.add_argument("--cancelar-cedo", action="store_true", help="assim que a operação for criada")
    variant.add_argument("--cancelar-depois-de-visivel", action="store_true", help="após observar a janela")
    options = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("é necessário o Windows")
    code, report = measure(options.cancelar_cedo)
    print(json.dumps(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
