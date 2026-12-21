"""Projeção privada Alethe 68ab9d7. Operações de fila exigem queue_lock do chamador."""
from __future__ import annotations

import json
from pathlib import Path

from .. import agent_accounts, coordination_profiles as studio, godot
from ..storage import Storage
from . import policy, resources

LINK = "coord-accounts.json"
MAP = "accounts.json"
BACKUP = "accounts.pre-studio.json"


def read(path):
    if path.is_symlink():
        raise ValueError("link de contas inválido")
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=policy._unique)
    if type(data) is not dict:
        raise ValueError("mapa de contas inválido")
    return data


def adopted(directory):
    link = directory / LINK
    if link.is_symlink() or not link.exists() and (directory / BACKUP).exists():
        raise ValueError("vínculo ausente ou migração interrompida")
    return link.exists()


def homes(store, contract):
    payload = {k: v for k, v in contract.items() if k != "sha256"}
    if (set(payload) != {"version", "accounts", "preferences"} or type(payload["version"]) is not int
            or payload["version"] != 1 or studio.digest(payload) != contract.get("sha256")):
        raise ValueError("contrato de contas divergente")
    return {aid: str(agent_accounts.profile_path(store, row["profile"]))
            for aid, row in payload["accounts"].items() if row["agent"] == "codex"}


def derive(paths, bindings):
    if (type(bindings) is not dict or not bindings or bindings.keys() - set(policy.LABELS)
            or any(not agent_accounts.valid_id(aid) or aid not in paths for aid in bindings.values())
            or len(set(bindings.values())) != len(bindings)):
        raise ValueError("referência de conta ausente ou repetida")
    return {label: paths[aid] for label, aid in sorted(bindings.items())}


def verify(directory, config, now, *, root=None, refresh=False):
    link = read(directory / LINK)
    if (set(link) != {"version", "root", "bindings", "sha256", "binding_sha256"}
            or type(link["version"]) is not int or link["version"] != 1
            or type(link["root"]) is not str or not Path(link["root"]).is_absolute()
            or link["binding_sha256"] != studio.digest([link["root"], link["bindings"]])):
        raise ValueError("vínculo de contas inválido")
    store = Storage(godot._local_path(Path(link["root"])), create=False)
    if root is not None and godot._local_path(root) != store.projects_dir:
        raise ValueError("armazenamento diferente do adotado")
    ttl = resources.Limits(**config.get("limits", {})).quota_ttl_seconds
    contract = studio.export(store, now, ttl)
    expected = derive(homes(store, contract), link["bindings"])
    actual = read(directory / MAP)
    primary = {k: v for k, v in expected.items() if k in policy.PRIMARY}
    if (studio.digest(actual) != link["sha256"] or (not refresh and actual != primary)
            or "reserve_home" in config and config["reserve_home"] != expected.get(policy.RESERVE)):
        raise ValueError("projeção de contas divergente")
    return contract, link, expected


def migrate(api, queue, config, now, root, *, apply=False, refresh=False):
    """A primeira vinculação traduz caminhos existentes em referências, sem inferir ordem."""
    directory = queue.directory
    if not root or not root.is_absolute() or adopted(directory) != refresh:
        raise ValueError("informe a raiz do Studio e confira o estado de adoção")
    if refresh:
        contract, link, expected = verify(directory, config, now, root=root, refresh=True)
    else:
        store = Storage(godot._local_path(root), create=False)
        contract = studio.export(store, now, resources.Limits(**config.get("limits", {})).quota_ttl_seconds)
        paths = homes(store, contract)
        actual = read(directory / MAP)
        if not actual or actual.keys() - set(policy.PRIMARY):
            raise ValueError("rótulos incompatíveis")
        if "reserve_home" in config:
            actual[policy.RESERVE] = config["reserve_home"]
        by_path = {Path(path): key for key, path in paths.items()}
        if any(type(p) is not str or Path(p) not in by_path for p in actual.values()):
            raise ValueError("perfil sem correspondência no Studio")
        bindings = {label: by_path[Path(home)] for label, home in actual.items()}
        expected = derive(paths, bindings)
        link = {"version": 1, "root": str(store.projects_dir), "bindings": bindings,
                "binding_sha256": studio.digest([str(store.projects_dir), bindings])}
    primary = {k: v for k, v in expected.items() if k in policy.PRIMARY}
    link["sha256"] = studio.digest(primary)
    if apply:
        if any(t["state"] == "running" for t in queue.tasks.values()) or any(
                queue.data.get(key) for key in ("gate_lease", "plan_lease")):
            raise PermissionError("drene a fila antes da adoção")
        if not refresh:
            with (directory / BACKUP).open("xb") as backup:
                backup.write((directory / MAP).read_bytes())
        api.alethe.atomic_write_json(directory / MAP, primary)
        api.alethe.atomic_write_json(directory / LINK, link)
        verify(directory, config, now, root=root)
    return {"version": 1, "labels": sorted(expected), "sha256": link["sha256"],
            "contract_sha256": contract["sha256"], "dry_run": not apply}


def attach(api, queue, config, now):
    contract, link, expected = verify(queue.directory, config, now)
    rows = contract["accounts"]
    resolved = studio.roles(contract)
    observations, labels, blocked, executors = {}, {}, {}, {}
    for label, aid in link["bindings"].items():
        row = rows[aid]
        home = Path(expected[label])
        labels[home] = label
        if row["reason"]:
            blocked[label] = row["reason"]
            continue
        opaque = "codex-" + api.profile_key(home)[:16]
        sample = row["observation"]
        observations[opaque] = {**sample, "collected_at": sample["observed_at"]}
        for item in resolved["executors"]:
            if item["available"] and item["selection"]["account_id"] == aid:
                executors[label] = item["selection"]
    return {**config, "observations": observations, "studio_labels": labels,
            "studio_bindings": link["bindings"],
            "studio_blocked": blocked, "studio_executors": executors,
            "studio_roles": resolved, "contract_sha256": contract["sha256"],
            "accounts_sha256": link["sha256"]}
