"""Troca explícita de autoridade de gates, sempre sob queue_lock do Alethe."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET

from . import history

OLD = "Lia-Alethe-Gates"
NEW = "Lia-Coord-Gates"
FILE = "coord-dispatcher.json"
ROOT = Path(__file__).resolve().parents[3]

# Somente nomes constantes. GetInstances também detecta uma tarefa desabilitada
# cujo processo antigo ainda aguarda a trava da fila.
_QUERY = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$s=New-Object -ComObject Schedule.Service
$s.Connect()
$folder=$s.GetFolder('\')
$rows=@{}
foreach ($name in 'Lia-Alethe-Gates','Lia-Coord-Gates') {
    try { $t=$folder.GetTask($name) }
    catch {
        if ($_.Exception.GetBaseException().HResult -eq -2147024894) { continue }
        throw
    }
    $rows[$name]=@{xml=$t.Xml;enabled=[bool]$t.Enabled;instances=$t.GetInstances(0).Count;
                   state=$t.State;last=$t.LastRunTime.ToUniversalTime().Ticks;result=$t.LastTaskResult}
}
$rows | ConvertTo-Json -Compress
"""


def inspect_tasks(api):
    result = api.system_tool(r"WindowsPowerShell\v1.0\powershell.exe",
                             "-NoProfile", "-NonInteractive", "-Command", _QUERY)
    if result.returncode:
        raise PermissionError("agendador indisponível")
    return json.loads(result.stdout.decode("utf-8-sig"))


def definition(api, directory, path, allowlist):
    api.require_base_python(None)
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        raise ValueError("Python base necessário")
    args = ["-E", "-s", "-B", "-m", "app.lia.coord", "admit", "--apply",
            "--queue-py", str(api.SCRIPT), "--dir", str(directory),
            "--policy", str(path.resolve()), "--gate-allowlist", str(allowlist.resolve())]
    marker = "Lia Coord Gates v1 " + history._hash([str(python), str(ROOT), args])
    root = api.schedule_xml(directory, marker, "CURRENT_USER_SID", python, allowlist)
    action = root.find("Actions/Exec")
    action.find("Arguments").text = subprocess.list2cmdline(args)
    action.find("WorkingDirectory").text = str(ROOT)
    return root


def verify(api, row, *, expected=None, legacy=None):
    root = api.parse_schedule_xml(row["xml"])
    for node in root.iter():
        node.tag = node.tag.removeprefix("{" + api.NS + "}")
    actions = root.findall("Actions")
    if (len(actions) != 1 or len(actions[0]) != 1 or actions[0][0].tag != "Exec"
            or len(root.findall("Triggers/*")) != 1
            or root.findtext("Triggers/*/Repetition/Interval") != "PT5M"):
        raise PermissionError("agendamento inesperado")
    action = actions[0][0]
    if expected is not None:
        if (root.findtext("RegistrationInfo/Description") != expected.findtext("RegistrationInfo/Description")
                or root.findtext("Settings/MultipleInstancesPolicy") != "IgnoreNew"
                or root.findtext("Principals/Principal/RunLevel") != "LeastPrivilege"
                or root.findtext("Principals/Principal/LogonType") != "InteractiveToken"
                or any(action.findtext(key) != expected.findtext("Actions/Exec/" + key)
                       for key in ("Command", "Arguments", "WorkingDirectory"))):
            raise PermissionError("agendamento do passe divergente")
    else:
        directory, allowlist = legacy
        # Aceita aspas de caminhos do Windows, sem aceitar opções extras.
        args = [s.strip('"') for s in re.findall(r'"[^"]*"|[^\s"]+', action.findtext("Arguments"))]
        while args and args[0] in ("-B", "-I"):
            args.pop(0)
        if (Path(action.findtext("Command")).name.lower() not in ("pythonw.exe", "python.exe")
                or len(args) != 7 or Path(args[0]) != api.SCRIPT
                or args[1] != "--dir" or Path(args[2]) != directory
                or args[3] != "--gate-allowlist" or Path(args[4]) != allowlist
                or args[5:] != ["tick", "--gates-only"]):
            raise PermissionError("gatilho antigo de outra fila ou ação")


def authority(api, directory, path, allowlist, mode):
    root = definition(api, directory, path, allowlist)
    tasks = inspect_tasks(api)
    old = tasks[OLD]
    verify(api, old, legacy=(directory, allowlist))
    new = tasks.get(NEW)
    if new is not None:
        verify(api, new, expected=root)
    if (old["enabled"] is not (mode == "shadow") or old["instances"] != 0
            or old["state"] != (3 if mode == "shadow" else 1)):
        raise PermissionError("verifique o gatilho antigo e as instâncias em curso")
    if mode == "active":
        if new is None or new["enabled"] is not True or new["state"] not in (3, 4):
            raise PermissionError("passe desativado")
    elif new is not None and (new["enabled"] is not False or new["instances"] != 0 or new["state"] != 1):
        raise PermissionError("passe já ativo ou em curso")
    return root, old, new


def guard(api, directory, path, allowlist):
    lease = api.read_record(directory / FILE)
    if not lease or lease.get("owner") != NEW:
        raise PermissionError("sem lease de despacho")
    root, _, _ = authority(api, directory, path, allowlist, "active")
    if lease["marker"] != root.findtext("RegistrationInfo/Description"):
        raise PermissionError("lease de outro passe")


def shadow(api, queue, path, allowlist, projection, reset=False):
    directory = queue.directory
    root, old, _ = authority(api, directory, path, allowlist, "shadow")
    marker = root.findtext("RegistrationInfo/Description")
    fingerprint = history._hash([marker, hashlib.sha256(path.read_bytes()).hexdigest(),
                               hashlib.sha256(allowlist.read_bytes()).hexdigest()])
    prior = api.read_record(directory / FILE)
    if prior and prior.get("owner") != OLD:
        raise PermissionError("lease já concedido")
    if reset:
        prior = None
    state = {"owner": OLD, "marker": marker, "config": fingerprint, "run": old["last"],
             "sequence": queue.event_sequence, "expected": list(projection["dispatch"]),
             "cycles": 0, "matches": 0, "differences": 0}
    if not prior:
        return state, {"pending": True, "expected": state["expected"]}
    if prior["config"] != fingerprint or prior["sequence"] > queue.event_sequence:
        raise ValueError("reinicie a sombra após mudança de configuração ou histórico")
    if old["last"] == prior["run"]:
        return prior, {"pending": True, "expected": prior["expected"]}
    observed = sorted((e["sequence"], name) for name, task in queue.tasks.items()
                      if task.get("kind") == "gate" for e in task["history"]
                      if e["event"] == "dispatch" and e.get("sequence", 0) > prior["sequence"])
    actual = [name for _, name in observed]
    # LastRunTime é medido em ticks de 100 ns. Uma lacuna não conta como concordância.
    gap = not 0 < old["last"] - prior["run"] < 2 * 300 * 10**7
    different = gap or old["result"] != 0 or actual != prior["expected"]
    state.update(cycles=prior["cycles"] + 1,
                 matches=prior["matches"] + int(bool(actual) and not different),
                 differences=prior["differences"] + int(different))
    return state, {"expected": prior["expected"], "observed": actual, "divergent": different,
                   "gap": gap, "result": old["result"], "next": state["expected"]}


def change(api, name, enabled):
    result = api.system_tool("schtasks.exe", "/Change", "/TN", name, "/Enable" if enabled else "/Disable")
    if result.returncode:
        raise PermissionError("falha ao mudar gatilho")


def register(api, directory, root):
    identity = api.system_tool("whoami.exe", "/user", "/fo", "csv", "/nh")
    sid = re.search(rb'"(S-1-[0-9-]+)"', identity.stdout)
    if identity.returncode or not sid:
        raise PermissionError("identidade indisponível")
    root.find("Principals/Principal/UserId").text = sid[1].decode("ascii")
    temp = directory / (".coord-" + uuid.uuid4().hex + ".xml")
    try:
        with temp.open("xb") as stream:
            ET.ElementTree(root).write(stream, encoding="utf-16", xml_declaration=True)
        if api.system_tool("schtasks.exe", "/Create", "/TN", NEW, "/XML", str(temp)).returncode:
            raise PermissionError("falha ao instalar passe")
    finally:
        temp.unlink(missing_ok=True)


def switch(api, queue, path, allowlist, *, rollback=False, cycles=1):
    directory = queue.directory
    lease = directory / FILE
    if rollback:
        tasks = inspect_tasks(api)
        verify(api, tasks[OLD], legacy=(directory, allowlist))
        if NEW in tasks:
            verify(api, tasks[NEW], expected=definition(api, directory, path, allowlist))
            if tasks[NEW]["enabled"]:
                change(api, NEW, False)
        authority(api, directory, path, allowlist, "disabled")
        lease.unlink(missing_ok=True)
        change(api, OLD, True)
        authority(api, directory, path, allowlist, "shadow")
        return {"owner": OLD}

    root, old, new = authority(api, directory, path, allowlist, "disabled")
    marker = root.findtext("RegistrationInfo/Description")
    prior = api.read_record(lease)
    fingerprint = history._hash([marker, hashlib.sha256(path.read_bytes()).hexdigest(),
                               hashlib.sha256(allowlist.read_bytes()).hexdigest()])
    if (not prior or prior.get("owner") != OLD or cycles < 1 or prior["cycles"] < cycles
            or not prior["matches"] or prior["differences"] or prior["config"] != fingerprint
            or prior["run"] != old["last"] or prior["sequence"] != queue.event_sequence):
        raise PermissionError("sombra incompleta, divergente ou desatualizada")
    if new is None:
        register(api, directory, root)
    else:
        change(api, NEW, True)
    authority(api, directory, path, allowlist, "active")
    api.alethe.atomic_write_json(lease, {"owner": NEW, "marker": marker})
    return {"owner": NEW}
