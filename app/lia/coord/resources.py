"""Pressão local. Todos os limites são para novas partidas."""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
import datetime as dt
import os
import shutil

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
    vram_mib: int | None = None

    def __post_init__(self):
        if (any(type(n) is not int or n <= 0 for k, n in vars(self).items()
                if k not in ("max_processes", "vram_mib") or n is not None)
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


def sample(directory, *, queue=None, config=None, source=None, inventory=None, pid=None):
    from . import processes

    # A janela dos processos também fornece o intervalo para GetSystemTimes.
    since = host.cpu_times()
    view = None
    if os.name == "nt" or source is not None:
        try:
            view = processes.observe(queue=queue, config=config, source=source, pid=pid)
        except OSError:
            if inventory is not None:
                raise
    if inventory is not None and view:
        inventory.update(view)
    top = processes.consumers(view["rows"]) if view else None
    measured = dt.datetime.fromisoformat(view["observed_at"]) if view else dt.datetime.now(dt.timezone.utc)
    pressure = host.status(cpu_since=since or ())
    commit, count = _performance()
    ram = pressure["memory_available_bytes"]
    graphics = pressure.get("graphics") or {}
    vram = pressure.get("vram_available_bytes")
    adapters = [{"id": adapter["luid"], "total_bytes": adapter["dedicated_total_bytes"],
                 "dedicated_usage": adapter["dedicated_usage"]} for adapter in graphics.get("adapters", ())]
    disk = shutil.disk_usage(directory).free // host.MIB
    return {
        "observed_at": measured.isoformat(),
        "age_seconds": (dt.datetime.now(dt.timezone.utc) - measured).total_seconds(),
        "sample_seconds": view["sample_seconds"] if view else None, "consumers": top,
        "ram_mib": None if ram is None else ram // host.MIB,
        "reserved_mib": pressure["memory_startup_reserved_bytes"] // host.MIB,
        "commit_mib": commit, "cpu_percent": pressure["cpu_busy_percent"],
        "disk_mib": disk, "vram_adapters": adapters,
        "vram_mib": vram // host.MIB if vram is not None else None,
        "vram_reason": graphics.get("vram_available_reason") if vram is None else None,
        "processes": count, "cores": os.cpu_count(),
    }


def check(name, snapshot, result):
    fields = ("observed_at", "age_seconds", "ram_mib", "commit_mib", "disk_mib",
              "cpu_percent", "vram_mib", "vram_adapters")
    return {"task": name, "decision": result, **{k: snapshot.get(k) for k in fields}}


def decision(snapshot, limits, memory_mib=0):
    if "observed_at" in snapshot:
        observed = dt.datetime.fromisoformat(snapshot["observed_at"])
        snapshot["age_seconds"] = (dt.datetime.now(dt.timezone.utc) - observed).total_seconds()
    if (not 0 <= snapshot.get("age_seconds", 0) <= 2
            or "consumers" in snapshot and snapshot["consumers"] is None
            or limits.vram_mib is not None and (snapshot.get("vram_mib") or 0) < limits.vram_mib):
        return "segurar"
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
