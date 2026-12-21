"""Pressão local. Todos os limites são para novas partidas."""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
import os
import shutil
import time

from .. import resource_admission as host


@dataclass(frozen=True)
class Limits:
    ram_mib: int = 3072
    commit_mib: int = 3072
    disk_mib: int = 3072
    cpu_percent: int = 95
    max_processes: int | None = None
    margin_mib: int = 1024
    quota_ttl_seconds: int = 600

    def __post_init__(self):
        if (any(type(n) is not int or n <= 0 for k, n in vars(self).items()
                if k != "max_processes" or n is not None)
                or self.ram_mib < 3072 or self.cpu_percent > 100):
            raise ValueError("limites inválidos")


class _Performance(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("committed", ct.c_size_t),
                ("limit", ct.c_size_t), ("other_pages", ct.c_size_t * 7),
                ("page_size", ct.c_size_t), ("handles", ct.c_uint32),
                ("processes", ct.c_uint32), ("threads", ct.c_uint32)]


def _performance():
    # PERFORMANCE_INFORMATION. Somente contagem de processos, sem linhas de comando.
    data = _Performance()
    if os.name == "nt":
        query = ct.WinDLL("psapi", winmode=0x800).GetPerformanceInfo
        query.argtypes = [ct.POINTER(_Performance), ct.c_uint32]
        if query(ct.byref(data), ct.sizeof(data)):
            return ((data.limit - data.committed) * data.page_size // host.MIB,
                    data.processes)
    return None, None


def sample(directory):
    pressure = host.status()
    if os.name == "nt" and pressure["cpu_busy_percent"] is None:
        time.sleep(.51)  # GetSystemTimes precisa de duas leituras separadas por 500 ms.
        pressure = host.status()
    commit, processes = _performance()
    ram = pressure["memory_available_bytes"]
    return {
        "ram_mib": None if ram is None else ram // host.MIB,
        "reserved_mib": pressure["memory_startup_reserved_bytes"] // host.MIB,
        "commit_mib": commit, "cpu_percent": pressure["cpu_busy_percent"],
        "disk_mib": shutil.disk_usage(directory).free // host.MIB,
        "processes": processes, "cores": os.cpu_count(),
    }


def decision(snapshot, limits, memory_mib=0):
    if any(snapshot.get(k) is None for k in
           ("ram_mib", "commit_mib", "cpu_percent", "disk_mib", "cores")):
        return "segurar"
    if limits.max_processes is not None and (
            snapshot.get("processes") is None or snapshot["processes"] >= limits.max_processes):
        return "segurar"
    available = min(snapshot["ram_mib"] - limits.ram_mib,
                    snapshot["commit_mib"] - limits.commit_mib)
    margin = available - snapshot.get("reserved_mib", 0) - memory_mib
    cpu = snapshot["cpu_percent"]
    if margin < 0 or snapshot["disk_mib"] < limits.disk_mib or cpu >= limits.cpu_percent:
        return "segurar"
    if margin < limits.margin_mib or cpu >= limits.cpu_percent * .85:
        return "reduzir"
    return "admitir"
