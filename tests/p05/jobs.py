"""Contabilidade adicional exclusiva da bancada Windows."""
import _winapi
import time

from . import bench

_QUIESCENCE_TIMEOUT = .25


def install(deny):
    global _deny
    _deny = deny


def measure(process, active):
    remaining = active()
    if not remaining or (getattr(process, "_cancel_requested", False) is not True
                         and _winapi.WaitForSingleObject(process._process, 0) != _winapi.WAIT_OBJECT_0):
        return remaining

    # Após a saída do pai, o PID do conhost pode desaparecer entre a leitura
    # do contador e a consulta da lista de membros. Só o contador zero confirma
    # o fim da árvore. Preservar o último valor positivo se esgotar o prazo.
    deadline = time.monotonic() + _QUIESCENCE_TIMEOUT
    delay = .001
    while time.monotonic() < deadline:
        remaining = active()
        if not remaining:
            break
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(delay * 2, .01)
    return remaining


def check(process, usage):
    try:
        bench.check_usage(usage)
    except bench.Violation as error:
        if (getattr(process, "_expect_descendant", False) is True and
                usage.get("job_active_processes") == 0 and usage.get("active_before_terminate", 0) > 0):
            return
        _deny(str(error))
    if getattr(process, "_expect_descendant", False) is True:
        _deny("a prova negativa não deixou descendente vivo")
