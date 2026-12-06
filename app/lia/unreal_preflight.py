"""Verifica se há um Unreal Editor aberto antes de compilar/testar/empacotar.

O UnrealBuildTool recusa compilar enquanto o Live Coding está ativo em qualquer editor da
máquina (exit 6, "Unable to build while Live Coding is active"). O Studio não consegue ver o
estado do Live Coding, então trata qualquer UnrealEditor aberto como impedimento provável e
orienta o Dev antes de gastar uma execução. Falha aberta: se a listagem não funcionar, não bloqueia.
"""
from __future__ import annotations

import json
import os
import subprocess

from .storage import StorageError

GUARDED_ACTIONS = ("build", "test", "package")


def _editors() -> list[dict]:
    if os.name != "nt":
        return []
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                       "WindowsPowerShell", "v1.0", "powershell.exe")
    script = ("Get-CimInstance Win32_Process -Filter \"Name='UnrealEditor.exe'\" | "
              "ForEach-Object { [pscustomobject]@{pid=$_.ProcessId; cmd=$_.CommandLine} } | ConvertTo-Json -Compress")
    try:
        out = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=15, check=False).stdout.strip()
        rows = json.loads(out) if out else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [rows] if isinstance(rows, dict) else [r for r in rows if isinstance(r, dict)]


def check(action: str) -> None:
    """Levanta StorageError com orientação se um editor Unreal estiver aberto."""
    if action not in GUARDED_ACTIONS:
        return
    editors = _editors()
    if not editors:
        return
    pids = ", ".join(str(item.get("pid")) for item in editors[:3])
    raise StorageError(
        f"Há um Unreal Editor aberto (PID {pids}). Com o Live Coding ativo o UnrealBuildTool recusa compilar "
        "(exit 6). Feche o editor (pelo painel Unreal ou pela janela) e tente de novo; ou desative o Live Coding "
        "(Editor Preferences → Live Coding, ou Ctrl+Alt+F11) e confirme que nenhum editor o usa. "
        "Nada foi iniciado.")
