"""Host pressure and startup reservations for the existing process supervisors."""
from __future__ import annotations

import json
import logging
import os
from collections import Counter
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .storage import StorageError

MIB = 1024 ** 2
# Provisional startup reservations, in MiB. Steady-state use is reflected in the
# host's available memory. These estimates are neither measurements nor limits.
STARTUP_MIB = {"read_only": 192, "edit": 320, "build": 1536, "test": 1536, "package": 2048,
               "editor": 2048, "playtest": 1024, "game": 768, "archive": 512}
ENGINE_WORK = frozenset(STARTUP_MIB) - {"read_only", "edit"}
SETTLE_SECONDS = 12
# A média dá 25% de peso ao último pico e começa no piso de cada tipo.
# O teto de 16 GiB evita extrapolar demais a reserva de partida por uma amostra atípica.
MAX_STARTUP_MIB = 16 * 1024
ESTIMATES_FILE = "resource_admission_mib.json"
_lock = Lock()
_leases = {}
_cpu_previous = None
_cpu_percent = None
_default_storage = None


def configure(storage):
    """Usa o armazenamento do servidor também nas chamadas dos adapters de engine."""
    global _default_storage
    with _lock:
        _default_storage = storage


def _read_estimates(storage):
    storage._check_root()
    path = storage.projects_dir / ESTIMATES_FILE
    if path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if type(data) is not dict:
        return {}
    return {kind: value for kind, value in data.items()
            if kind in STARTUP_MIB and type(value) is int and STARTUP_MIB[kind] <= value <= MAX_STARTUP_MIB}


def _estimate_bytes(kind, storage):
    store = storage if storage is not None else _default_storage
    estimates = _read_estimates(store) if store is not None else {}
    return estimates.get(kind, STARTUP_MIB[kind]) * MIB


def learn(storage, kind, peak_bytes):
    if kind not in STARTUP_MIB or type(peak_bytes) is not int or peak_bytes <= 0:
        return
    # check/reserve já podem chegar sob L1. Nunca esperar por L1 sob _lock.
    with storage.stage_lock, _lock:
        estimates = _read_estimates(storage)
        previous = estimates.get(kind, STARTUP_MIB[kind])
        peak = min(MAX_STARTUP_MIB, (peak_bytes + MIB - 1) // MIB)
        estimates[kind] = max(STARTUP_MIB[kind], (3 * previous + peak + 3) // 4)
        try:
            storage._atomic_write(storage.projects_dir / ESTIMATES_FILE, json.dumps(estimates, sort_keys=True))
        except OSError:
            logging.getLogger(__name__).warning("Não foi possível gravar as estimativas de admissão.")


@dataclass(frozen=True)
class Sample:
    total_bytes: int | None = None
    available_bytes: int | None = None
    cpu_busy_percent: float | None = None
    gpu_busy_percent: float | None = None
    vram_available_bytes: int | None = None
    graphics: dict | None = None


class Busy(StorageError):
    def __init__(self, reason, pressure):
        super().__init__(reason)
        self.pressure = pressure


def cpu_times():
    """Ponto inicial opcional para uma janela de admissão independente do cache."""
    if os.name != "nt":
        return None
    import ctypes as ct
    kernel = ct.WinDLL("kernel32", winmode=0x800)
    idle, system, user = ct.c_uint64(), ct.c_uint64(), ct.c_uint64()
    if kernel.GetSystemTimes(ct.byref(idle), ct.byref(system), ct.byref(user)):
        return monotonic(), idle.value, system.value + user.value
    return None


def _sample(*, cpu_since=None):
    global _cpu_previous, _cpu_percent
    if os.name != "nt":
        return Sample()
    import ctypes as ct
    from ctypes import wintypes as wt

    class MemoryStatus(ct.Structure):
        _fields_ = [("length", wt.DWORD), ("load", wt.DWORD), ("total", ct.c_uint64), ("available", ct.c_uint64),
                    ("total_page", ct.c_uint64), ("available_page", ct.c_uint64), ("total_virtual", ct.c_uint64),
                    ("available_virtual", ct.c_uint64), ("extended", ct.c_uint64)]

    kernel = ct.WinDLL("kernel32", winmode=0x800)
    memory = MemoryStatus(length=ct.sizeof(MemoryStatus))
    memory_status = kernel.GlobalMemoryStatusEx(ct.byref(memory))
    now = cpu_times()
    fresh = cpu_since is not None
    previous = cpu_since if fresh else _cpu_previous
    percent = None if fresh else _cpu_percent
    if not now or not previous:
        percent = None
    elif now[0] - previous[0] >= .5:
        total = now[2] - previous[2]
        inactive = now[1] - previous[1]
        percent = round(100 * (total - inactive) / total, 1) if total > 0 and 0 <= inactive <= total else None
    else:
        now = previous
    if not fresh:
        _cpu_previous, _cpu_percent = now, percent
    from . import windows_graphics_pressure
    graphics = windows_graphics_pressure.sample(fresh=fresh)
    return Sample(memory.total if memory_status else None, memory.available if memory_status else None, percent,
                  graphics.gpu_busy_percent, graphics.vram_available_bytes, graphics.as_dict())


def _pressure(sample, now):
    reserve = sum(size for _, started, size in _leases.values() if now - started < SETTLE_SECONDS)
    return {"memory_total_bytes": sample.total_bytes, "memory_available_bytes": sample.available_bytes,
            "memory_startup_reserved_bytes": reserve,
            "memory_headroom_bytes": max(512 * MIB, sample.total_bytes // 12) if sample.total_bytes else None,
            "cpu_busy_percent": sample.cpu_busy_percent, "gpu_busy_percent": sample.gpu_busy_percent,
            "vram_available_bytes": sample.vram_available_bytes,
            "graphics": sample.graphics,
            "active_by_kind": dict(Counter(kind for kind, _, _ in _leases.values()))}


def status(*, cpu_since=None):
    with _lock:
        return _pressure(_sample(cpu_since=cpu_since), monotonic())


def _denial(kind, pressure, estimate):
    free, headroom = pressure["memory_available_bytes"], pressure["memory_headroom_bytes"]
    if free is not None and headroom is not None:
        required = headroom + estimate + pressure["memory_startup_reserved_bytes"]
        if free < required:
            available_gb = f"{free / 10**9:.1f}".replace(".", ",")
            required_gb = f"{required / 10**9:.1f}".replace(".", ",")
            return (f"Há {available_gb} GB de memória disponíveis e são necessários {required_gb} GB livres "
                    "para iniciar esta operação. Feche aplicativos pesados ou aguarde o fim de outra execução do Studio.")
    elif os.name == "nt":
        return "a disponibilidade de memória está desconhecida"
    cpu = pressure["cpu_busy_percent"]
    if cpu is not None and cpu >= (98 if kind == "read_only" else 95):
        return "CPU sob pressão para iniciar esta operação"
    if kind in ("editor", "game", "playtest"):
        gpu, vram = pressure["gpu_busy_percent"], pressure["vram_available_bytes"]
        if gpu is not None and gpu >= 95 or vram is not None and vram < 512 * MIB:
            return "GPU sob pressão ou memória gráfica insuficiente para iniciar esta operação"
    return None


def check(kind, *, storage=None):
    with _lock:
        pressure = _pressure(_sample(), monotonic())
        if reason := _denial(kind, pressure, _estimate_bytes(kind, storage)):
            raise Busy(reason, pressure)


def can_wait(kind, pressure):
    total, headroom = pressure.get("memory_total_bytes"), pressure.get("memory_headroom_bytes")
    with _lock:
        estimate = _estimate_bytes(kind, None)
    return (pressure.get("memory_available_bytes") is not None and total is not None and headroom is not None
            and total >= headroom + estimate)


class _Reservation:
    def __init__(self, memory_budget_bytes):
        self.retained = False
        self.memory_budget_bytes = memory_budget_bytes

    def __enter__(self):
        return self

    def __exit__(self, *error):
        if not self.retained:
            self.release()

    def retain(self):
        self.retained = True

    def release(self):
        with _lock:
            _leases.pop(self, None)


def reserve(kind, *, storage=None):
    with _lock:
        sample = _sample()
        now = monotonic()
        pressure = _pressure(sample, now)
        estimate = _estimate_bytes(kind, storage)
        if reason := _denial(kind, pressure, estimate):
            raise Busy(reason, pressure)
        free, headroom = pressure["memory_available_bytes"], pressure["memory_headroom_bytes"]
        budget = None
        if free is not None and headroom is not None:
            budget = free - headroom - pressure["memory_startup_reserved_bytes"]
        lease = _Reservation(budget)
        _leases[lease] = (kind, now, estimate)
        return lease
