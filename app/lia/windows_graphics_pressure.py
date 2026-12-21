"""Optional read-only WDDM metrics for admission on Windows.

PDH rates need two collections. Requests never wait for the next interval.
DXGI budgets describe this process, so host-wide available VRAM stays unknown.
"""
from __future__ import annotations

import atexit
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import asdict, dataclass
from math import isfinite
import os
import re
from threading import Lock
from time import monotonic
from uuid import UUID

_SYSTEM32 = 0x800
_GPU_ENGINE = r"\GPU Engine(*)\Utilization Percentage"
_DEDICATED_MEMORY = r"\GPU Adapter Memory(*)\Dedicated Usage"
_MORE_DATA = 0x800007D2
_FMT_DOUBLE = 0x200
_FMT_LARGE = 0x400
_FMT_NOSCALE = 0x1000
_MAX_COUNTER_BUFFER = 2 * 1024 * 1024
_INTERVAL_SECONDS = 1
_NOT_FOUND = 0x887A0002
_FACTORY_1 = UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le
_ADAPTER_3 = UUID("645967a4-1392-4310-a798-8053ce3e93fd").bytes_le
_LUID = r"luid_0x([0-9a-f]{1,8})_0x([0-9a-f]{1,8})"
_ENGINE_INSTANCE = re.compile(r"pid_(\d+)_" + _LUID + r"_phys_(\d+)_eng_(\d+)_engtype_([a-z0-9_]+)(?:#\d+)?\Z", re.I)
_MEMORY_INSTANCE = re.compile(_LUID + r"_phys_(\d+)(?:#\d+)?\Z", re.I)


@dataclass(frozen=True)
class EngineUsage:
    physical_index: int
    engine_index: int
    kind: str | None
    busy_percent: float


@dataclass(frozen=True)
class NodeMemory:
    physical_index: int
    dedicated_usage_bytes: int


@dataclass(frozen=True)
class AdapterUsage:
    luid: str
    description: str | None
    dedicated_total_bytes: int | None
    dedicated_usage: tuple[NodeMemory, ...]
    engines: tuple[EngineUsage, ...]
    process_local_node0_budget_bytes: int | None
    process_local_node0_usage_bytes: int | None


@dataclass(frozen=True)
class GraphicsSample:
    gpu_busy_percent: float | None = None
    vram_available_bytes: int | None = None
    vram_available_reason: str = "orçamento DXGI de memória local é por processo, não disponibilidade global"
    gpu_busy_reason: str | None = None
    adapters: tuple[AdapterUsage, ...] = ()

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class _Inventory:
    description: str
    dedicated_total_bytes: int
    process_local_budget_bytes: int | None = None
    process_local_usage_bytes: int | None = None


def _luid(high, low):
    return f"{high & 0xFFFFFFFF:08x}:{low & 0xFFFFFFFF:08x}"


def _assemble(engine_rows, memory_rows, inventory, *, reason):
    per_process = {}
    for name, value in engine_rows:
        match = _ENGINE_INSTANCE.fullmatch(name)
        if not match or not isfinite(value) or not 0 <= value <= 100:
            continue
        pid, high, low, physical, index, kind = match.groups()
        engine = (_luid(int(high, 16), int(low, 16)), int(physical), int(index))
        key = (*engine, int(pid))
        # A duplicated instance must not count the same process/engine twice.
        if key not in per_process or value > per_process[key][1]:
            per_process[key] = kind, value
    grouped = {}
    for (luid, physical, index, _), (kind, value) in per_process.items():
        key = (luid, physical, index)
        kinds, total = grouped.get(key, (set(), 0.0))
        kinds.add(kind)
        grouped[key] = kinds, total + value
    engines = {}
    for (luid, physical, index), (kinds, total) in sorted(grouped.items()):
        kind = next(iter(kinds)) if len(kinds) == 1 else None
        engines.setdefault(luid, []).append(EngineUsage(physical, index, kind, round(min(total, 100), 1)))

    nodes = {}
    for name, value in memory_rows:
        match = _MEMORY_INSTANCE.fullmatch(name)
        if not match or type(value) is not int or value < 0:
            continue
        high, low, physical = match.groups()
        key = (_luid(int(high, 16), int(low, 16)), int(physical))
        nodes.setdefault(key, set()).add(value)
    memory = {}
    for (luid, physical), values in sorted(nodes.items()):
        if len(values) == 1:
            memory.setdefault(luid, []).append(NodeMemory(physical, next(iter(values))))

    adapters = []
    for luid in sorted(inventory.keys() | engines.keys() | memory.keys()):
        item = inventory.get(luid)
        adapters.append(AdapterUsage(luid, item.description if item else None, item.dedicated_total_bytes if item else None,
                                     tuple(memory.get(luid, ())), tuple(engines.get(luid, ())),
                                     item.process_local_budget_bytes if item else None, item.process_local_usage_bytes if item else None))
    busiest = max((item.busy_percent for row in adapters if row.luid in inventory for item in row.engines), default=None)
    if busiest is None and engines:
        reason = "contadores WDDM sem correspondência com adaptador DXGI local"
    return GraphicsSample(gpu_busy_percent=busiest, gpu_busy_reason=reason if busiest is None else None,
                          adapters=tuple(adapters))


class _PdhValue(ct.Union):
    _fields_ = [("large", ct.c_longlong), ("double", ct.c_double)]


class _PdhFormatted(ct.Structure):
    _fields_ = [("status", wt.DWORD), ("value", _PdhValue)]


class _PdhCounterItem(ct.Structure):
    _fields_ = [("name", ct.c_void_p), ("formatted", _PdhFormatted)]


def _signature(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


class _PdhQuery:
    def __init__(self):
        pdh = ct.WinDLL("pdh", winmode=_SYSTEM32)
        ptr = ct.POINTER(wt.HANDLE)
        dword_ptr = ct.POINTER(wt.DWORD)
        open_query = _signature(pdh, "PdhOpenQueryW", wt.DWORD, wt.LPCWSTR, ct.c_size_t, ptr)
        add = _signature(pdh, "PdhAddEnglishCounterW", wt.DWORD, wt.HANDLE, wt.LPCWSTR, ct.c_size_t, ptr)
        self._close = _signature(pdh, "PdhCloseQuery", wt.DWORD, wt.HANDLE)
        self._collect = _signature(pdh, "PdhCollectQueryData", wt.DWORD, wt.HANDLE)
        self._format = _signature(pdh, "PdhGetFormattedCounterArrayW", wt.DWORD, wt.HANDLE, wt.DWORD,
                                  dword_ptr, dword_ptr, ct.c_void_p)
        self.query = wt.HANDLE()
        self.counters = {}
        self.collections = 0
        if open_query(None, 0, ct.byref(self.query)):
            raise OSError("consulta PDH indisponível")
        for path in (_GPU_ENGINE, _DEDICATED_MEMORY):
            counter = wt.HANDLE()
            if not add(self.query, path, 0, ct.byref(counter)):
                self.counters[path] = counter
        if not self.counters:
            self.close()
            raise OSError("contadores WDDM indisponíveis")

    def close(self):
        if self.query:
            self._close(self.query)
            self.query = wt.HANDLE()

    def _read(self, path, fmt, field):
        handle = self.counters.get(path)
        if not handle:
            return ()
        size, count = wt.DWORD(), wt.DWORD()
        format_flags = fmt | _FMT_NOSCALE
        if self._format(handle, format_flags, ct.byref(size), ct.byref(count), None) != _MORE_DATA:
            return ()
        for _ in range(2):
            if not 0 < size.value <= _MAX_COUNTER_BUFFER:
                return ()
            buffer = ct.create_string_buffer(size.value)
            result = self._format(handle, format_flags, ct.byref(size), ct.byref(count), buffer)
            if result == _MORE_DATA:
                continue  # The process/engine instance set can change between the two calls.
            if result or count.value * ct.sizeof(_PdhCounterItem) > ct.sizeof(buffer):
                return ()
            items = (_PdhCounterItem * count.value).from_buffer(buffer)
            begin = ct.addressof(buffer)
            end = begin + ct.sizeof(buffer)
            rows = []
            for item in items:
                if item.formatted.status not in (0, 1) or not item.name or not begin <= item.name < end:
                    continue
                size_in_characters = min((end - item.name) // ct.sizeof(wt.WCHAR), 256)
                name, end_marker, _ = ct.wstring_at(item.name, size_in_characters).partition("\0")
                if name and end_marker:
                    rows.append((name, getattr(item.formatted.value, field)))
            return tuple(rows)
        return ()

    def read(self):
        if self._collect(self.query):
            self.collections = 0
            return (), (), "amostra WDDM indisponível"
        self.collections += 1
        memory = self._read(_DEDICATED_MEMORY, _FMT_LARGE, "large")
        engines = self._read(_GPU_ENGINE, _FMT_DOUBLE, "double") if self.collections > 1 else ()
        reason = "coletando segunda amostra WDDM" if self.collections == 1 and _GPU_ENGINE in self.counters else "contador GPU Engine sem amostra válida"
        return engines, memory, reason


class _Luid(ct.Structure):
    _fields_ = [("low", wt.DWORD), ("high", wt.LONG)]


class _AdapterDesc(ct.Structure):
    _fields_ = [("description", wt.WCHAR * 128), ("vendor", wt.UINT), ("device", wt.UINT),
                ("subsystem", wt.UINT), ("revision", wt.UINT), ("dedicated", ct.c_size_t),
                ("dedicated_system", ct.c_size_t), ("shared_system", ct.c_size_t), ("luid", _Luid), ("flags", wt.UINT)]


class _VideoMemoryInfo(ct.Structure):
    _fields_ = [("budget", ct.c_uint64), ("current_usage", ct.c_uint64),
                ("available_for_reservation", ct.c_uint64), ("current_reservation", ct.c_uint64)]


_Pointer = ct.c_void_p
_Result = ct.c_long


def _method(instance, slot, result, *args):
    vtable = ct.cast(instance, ct.POINTER(ct.POINTER(_Pointer))).contents
    return ct.WINFUNCTYPE(result, _Pointer, *args)(vtable[slot])


def _release(instance):
    if instance:
        _method(instance, 2, wt.ULONG)(instance)


def _process_memory(adapter):
    query_interface = _method(adapter, 0, _Result, ct.c_char_p, ct.POINTER(_Pointer))
    advanced = _Pointer()
    if query_interface(adapter, _ADAPTER_3, ct.byref(advanced)) < 0:
        return None, None
    try:
        # IDXGIAdapter3::QueryVideoMemoryInfo, node zero, DXGI_MEMORY_SEGMENT_GROUP_LOCAL.
        info = _VideoMemoryInfo()
        query = _method(advanced, 14, _Result, wt.UINT, wt.UINT, ct.POINTER(_VideoMemoryInfo))
        if query(advanced, 0, 0, ct.byref(info)) >= 0:
            return info.budget, info.current_usage
        return None, None
    finally:
        _release(advanced)


def _adapter_inventory():
    dxgi = ct.WinDLL("dxgi", winmode=_SYSTEM32)
    create = _signature(dxgi, "CreateDXGIFactory1", _Result, ct.c_char_p, ct.POINTER(_Pointer))
    factory = _Pointer()
    if create(_FACTORY_1, ct.byref(factory)) < 0:
        return {}
    result = {}
    try:
        enumerate_adapter = _method(factory, 12, _Result, wt.UINT, ct.POINTER(_Pointer))
        index = 0
        while True:
            adapter = _Pointer()
            status = enumerate_adapter(factory, index, ct.byref(adapter))
            if (status & 0xFFFFFFFF) == _NOT_FOUND or status < 0:
                break
            index += 1
            try:
                desc = _AdapterDesc()
                get_desc = _method(adapter, 10, _Result, ct.POINTER(_AdapterDesc))
                if get_desc(adapter, ct.byref(desc)) < 0 or desc.flags & 0x3:
                    continue  # Software/remote adapters are not local hardware for admission.
                budget, usage = _process_memory(adapter)
                result[_luid(desc.luid.high, desc.luid.low)] = _Inventory(desc.description, desc.dedicated, budget, usage)
            finally:
                _release(adapter)
        return result
    finally:
        _release(factory)


_lock = Lock()
_query = None
_last_read = None
_previous = GraphicsSample()


def sample(*, fresh=False):
    """Return measurements, with a nonblocking first PDH sample and no PID exposure."""
    global _query, _last_read, _previous
    if os.name != "nt":
        return GraphicsSample(gpu_busy_reason="telemetria WDDM disponível apenas no Windows",
                              vram_available_reason="telemetria DXGI disponível apenas no Windows")
    with _lock:
        now = monotonic()
        if not fresh and _last_read is not None and now - _last_read < _INTERVAL_SECONDS:
            return _previous
        _last_read = now
        try:
            if _query is None:
                _query = _PdhQuery()
                atexit.register(_query.close)
            engines, memory, reason = _query.read()
        except (OSError, AttributeError):
            engines, memory, reason = (), (), "contadores WDDM indisponíveis"
        try:
            inventory = _adapter_inventory()
        except (OSError, AttributeError):
            inventory = {}
        _previous = _assemble(engines, memory, inventory, reason=reason)
        return _previous
