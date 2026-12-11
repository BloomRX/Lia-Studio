"""Consult the Live Coding mutex of an identified Editor build target on Windows."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path

from .storage import StorageError


class LiveCodingActive(StorageError):
    pass


def _active(executable):
    # HotReload.IsLiveCodingSessionActive in UBT uses the full executable path.
    # Opening a handle for observation never acquires or releases the UE mutex.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    from .windows_process_launch import bind
    open_mutex = bind(kernel, "OpenMutexW", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    close = bind(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    name = "Global\\LiveCoding_" + str(executable).translate(str.maketrans({"/": "+", "\\": "+", ":": "+"}))
    handle = open_mutex(0x00100000, False, name)  # SYNCHRONIZE
    if handle:
        close(handle)
        return True
    return False  # UBT checks the actual makefile at build time.


def check(action, project, target, configuration, installation):
    from . import unreal_adapter
    if (os.name != "nt" or action != "build" or not target.endswith("Editor")
            or not installation or not installation.get("verified")):
        return
    try:
        path = unreal_adapter._editor_receipt(project, target)
        receipt, _ = unreal_adapter._editor_metadata(path)
        if ((receipt.get("TargetName"), receipt.get("Configuration"), receipt.get("TargetType"), receipt.get("Platform"))
                != (target, configuration, "Editor", "Win64")
                or receipt.get("Launch") != "$(EngineDir)/Binaries/Win64/UnrealEditor.exe"
                or not isinstance(receipt.get("Project"), str)
                or Path(receipt["Project"]) != Path(os.path.relpath(project, path.parent))):
            return
        observed = _active(Path(installation["root"]) / unreal_adapter.EDITOR_REL)
    except (OSError, ValueError, RecursionError, StorageError):
        return
    if observed:
        raise LiveCodingActive("Live Coding está ativo para o executável deste target. "
                               "Retome o build quando a sessão de Live Coding terminar.")
