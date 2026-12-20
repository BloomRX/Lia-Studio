"""Observador de aquisições do Studio. Somente registro, inclusive em inversões."""
import linecache
import re
import sys
import threading

_lock = threading.Lock
_rlock = threading.RLock
_guard = _lock()
_local = threading.local()
_edges = set()


def edges():
    with _guard:
        return frozenset(_edges)


def reset():
    with _guard:
        _edges.clear()


class ObservedLock:
    def __init__(self, name, lock):
        self.name, self.lock = name, lock

    def acquire(self, *args, **kwargs):
        acquired = self.lock.acquire(*args, **kwargs)
        if acquired:
            held = getattr(_local, "held", ())
            if self not in held:
                with _guard:
                    _edges.update((other.name, self.name) for other in held if other is not self)
            _local.held = (*held, self)
        return acquired

    def release(self):
        self.lock.release()
        held = getattr(_local, "held", ())
        # A reentrada de L1 sob outra trava libera a aquisição mais recente.
        for i in range(len(held) - 1, -1, -1):
            if held[i] is self:
                _local.held = held[:i] + held[i + 1:]
                break

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()

    def __getattr__(self, attr):
        return getattr(self.lock, attr)


def _factory(make):
    def build(*args, **kwargs):
        lock = make(*args, **kwargs)
        caller = sys._getframe(1)
        module = caller.f_globals.get("__name__", "")
        if module == "app.server" or module.startswith("app.lia."):
            line = linecache.getline(caller.f_code.co_filename, caller.f_lineno)
            match = re.search(r"(\w+)\s*=", line)
            label = match[1] if match else caller.f_code.co_name
            return ObservedLock(f"{module.split('.')[-1]}.{label}", lock)
        return lock
    return build


def install():
    # Antes da primeira importação, inclusive para "from threading import Lock".
    threading.Lock = _factory(_lock)
    threading.RLock = _factory(_rlock)
