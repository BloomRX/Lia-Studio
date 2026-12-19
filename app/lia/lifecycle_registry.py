"""Registro de ciclo de vida do Studio. O chamador detém o claim e L1.

Não descobre projetos, não abre o índice e não adquire travas. A integração
fornece o índice, o instante do claim (relógio de parede, ns) e, quando há
chat, a operação idempotente que marca tentativas em aberto como incertas.
Falhas de E/S propagam para o chamador. Antes de voltar a admitir efeitos,
ele deve executar attach novamente.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Callable, Protocol
import uuid


class Index(Protocol):
    def list_projects(self) -> list[dict]: ...
    def update_entry(self, project_id: str, **fields) -> dict: ...


class RegistryError(Exception):
    """Estado não reconciliado ou operação incompatível com o ciclo de vida."""


_PROJECTIONS = {
    "open": {"archived": False, "status": "ativo"},
    "archived": {"archived": True, "status": "arquivado"},
}
_TARGET = {"archive": "archived", "reopen": "open"}
_STATES = {*_PROJECTIONS, "diverged", "deleted"}
_SHA = re.compile("[a-f0-9]{64}")
_LOG = logging.getLogger(__name__)


def monotonic_updated(previous: str | None, now: str) -> str:
    """Recebe o _now() do chamador. Preserva frações de entradas antigas."""
    current = datetime.fromisoformat(now)
    if previous:
        current = max(current, datetime.fromisoformat(previous) + timedelta(seconds=1))
    if current.tzinfo is None:
        raise ValueError("updated sem fuso horário")
    return current.astimezone(timezone.utc).isoformat()


def reference_path(root: Path, local_app_data: Path) -> Path:
    """D13. Mesma identidade de storage.storage_id, sem ler o conteúdo da raiz."""
    normalized = os.path.normcase(str(root.resolve()))
    storage_id = sha256(normalized.encode("utf-8")).hexdigest()
    return local_app_data / "Lia" / "Studio" / "cache" / "lifecycle-ref" / f"{storage_id}.json"


@dataclass(frozen=True)
class Version:
    seq: int
    sha: str
    # P1 conserva seq até P3. O vínculo com a versão confirmada só vale
    # quando os bytes de P1 passam pela verificação de integridade.
    pending_base: str | None = None


# None significa ausência. Uma sequência negativa nunca é válida no disco.
CORRUPT = Version(-1, "")
INVALID_PENDING = "invalid"


@dataclass(frozen=True)
class Recovery:
    action: str
    use_backup: bool = False
    stale_reference: bool = False


def decide_recovery(registry: Version | None, backup: Version | None,
                    reference: Version | None) -> Recovery:
    """Decisão total sobre as três versões, sem E/S, relógio ou geração de IDs."""
    candidate = registry
    restore = False
    stale = False
    if reference == CORRUPT:
        action = "reject"
    elif registry is None and backup is None and reference is None:
        action = "create"
    else:
        if registry in (None, CORRUPT):
            restore = (reference is not None and backup not in (None, CORRUPT)
                       and backup.seq == reference.seq)
            candidate = backup if restore else None
        if candidate is None:
            action = "diverge"
        else:
            committed_sha = candidate.pending_base or candidate.sha
            stale = (reference is not None and candidate.seq > reference.seq + 1
                     and candidate.pending_base != INVALID_PENDING)
            if reference is not None and (
                candidate.seq < reference.seq or
                (candidate.seq == reference.seq and committed_sha != reference.sha)
            ):
                action = "regression"
            elif candidate.pending_base == INVALID_PENDING:
                action = "diverge"
            elif candidate.pending_base is not None:
                action = "finish"
            elif reference is None or candidate.seq > reference.seq:
                action = "refresh"
            else:
                action = "keep"
    return Recovery(action, restore, stale)


def decide_projection(state: str | None, indexed: str | None,
                      target: str | None = None) -> str:
    """Cruza estado confirmado, índice e eventual alvo de P1."""
    if target is not None:
        if indexed == target:
            action = "confirm"
        elif indexed == state and state in _PROJECTIONS:
            action = "apply"
        else:
            action = "reject"
    elif state == "diverged" or state == (indexed or "deleted"):
        action = "keep"
    else:
        action = "diverge"
    return action


@dataclass(frozen=True)
class AttachResult:
    """Decisão de projeção por PID e estado observado no índice sob L1."""
    decision: str
    indexed: str | None


def _attach_result(state: str, indexed: str | None, target: str | None = None) -> AttachResult:
    return AttachResult(decide_projection(state, indexed, target), indexed)


def decide_transition(state: str | None, tombstone: str | None,
                      attached: AttachResult, action: str) -> str | None:
    """Alvo permitido na admissão ou retomada de P1. None recusa a transição.

    O attach pode marcar um PID excluído como diverged. O tombstone continua
    vinculante. Só C3c resolve exclusões em curso ou inicia delete.
    """
    target = None
    if tombstone is None:
        if action == "accept-index" and state == "diverged":
            if attached.decision in ("keep", "confirm") and attached.indexed in _PROJECTIONS:
                target = attached.indexed
        elif action in _TARGET and state in _PROJECTIONS and state != _TARGET[action]:
            # Após uma queda, P2 pode já ter projetado o alvo no índice.
            if ((attached.decision in ("keep", "apply") and attached.indexed == state)
                    or (attached.decision == "confirm" and attached.indexed == _TARGET[action])):
                target = _TARGET[action]
    return target


def decide_tombstone(phase: str, *, indexed: bool, original_exists: bool,
                     staged_exists: bool, identity_matches: bool, safe_tree: bool) -> str:
    """§5.8. C3c verifica sobreposição, reparse points e dev/ino e executa a ação."""
    action = "blocked"
    if phase == "done":
        action = "done"
    elif phase == "staged" and indexed:
        if original_exists and not staged_exists:
            action = "discard"
        elif staged_exists and not original_exists and identity_matches and safe_tree:
            action = "undo"
    elif not indexed and not original_exists:
        if phase == "staged" and staged_exists:
            action = "index_removed"
        elif phase == "index_removed":
            if not staged_exists:
                action = "done"
            elif safe_tree and identity_matches:
                action = "remove"
    return action


def token(project: dict) -> str:
    return f"{project['lineage']}.{project['epoch']}"


def _project(state: str, epoch: int = 0) -> dict:
    return {"lineage": uuid.uuid4().hex, "epoch": epoch, "state": state}


def _tombstone_phase(data: dict, pid: str) -> str | None:
    # A referência conserva a exclusão em diverged, sem replicar caminhos
    # ou identidade de diretórios. Após um reset pode restar só esse sinal.
    phase = data["tombstones"].get(pid, {}).get("phase")
    if phase is None and data["projects"][pid].get("was_deleted"):
        phase = "deleted"
    return phase


def _state(entry: dict) -> str:
    for state, projection in _PROJECTIONS.items():
        if (entry.get("archived") is projection["archived"]
                and entry.get("status") == projection["status"]):
            return state
    return "diverged"


def _entries(index: Index) -> dict[str, str]:
    states = {}
    for entry in index.list_projects():
        pid = entry["id"]
        if not isinstance(pid, str) or not pid or pid in states:
            raise RegistryError("identidade de projeto inválida ou repetida")
        states[pid] = _state(entry)
    return states


def _encode(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _number(n) -> bool:
    return type(n) is int and n >= 0


def _require(condition) -> None:
    if not condition:
        raise ValueError("registro de ciclo de vida inválido")


def _validate(data: dict, *, reference: bool) -> None:
    _require(isinstance(data, dict) and _number(data["seq"]))
    projects = data["projects"]
    _require(isinstance(projects, dict))
    pending = 0
    for pid, project in projects.items():
        _require(pid and isinstance(project, dict) and project["state"] in _STATES)
        _require(project.keys() <= {"lineage", "epoch", "state", "transition", "was_deleted"})
        if "was_deleted" in project:
            _require(project["was_deleted"] is True and project["state"] == "diverged")
        _require(isinstance(project["lineage"], str) and project["lineage"]
                 and "." not in project["lineage"] and _number(project["epoch"]))
        if "transition" in project:
            pending += 1
            t = project["transition"]
            _require(not reference and pending == 1 and t["phase"] == "pending"
                     and _SHA.fullmatch(data["sha_prev"]) and _SHA.fullmatch(t["sha256"])
                     and t["pid"] == pid and t["from_token"] == token(project)
                     and isinstance(t["request_id"], str) and t["request_id"])
            if t["action"] == "accept-index":
                _require(project["state"] == "diverged" and t["target"] in _PROJECTIONS
                         and isinstance(t["lineage"], str) and t["lineage"]
                         and t["lineage"] != project["lineage"] and "." not in t["lineage"])
            else:
                _require(project["state"] in _PROJECTIONS and t["target"] != project["state"]
                         and _TARGET[t["action"]] == t["target"]
                         and t["lineage"] == project["lineage"])
    if reference:
        _require(_SHA.fullmatch(data["sha256"]) and isinstance(data["ledgers"], dict))
        for ledger in data["ledgers"].values():
            _require(_number(ledger["seq"]) and _number(ledger["next_n"]) and _SHA.fullmatch(ledger["sha"]))
    else:
        _require(data["sha_prev"] is None or _SHA.fullmatch(data["sha_prev"]))
        _require(isinstance(data["replay"], dict) and isinstance(data["tombstones"], dict))
        seen = set()
        for pid, records in data["replay"].items():
            _require(pid in projects and isinstance(records, list) and len(records) <= 64)
            for record in records:
                _require(isinstance(record, dict) and record["pid"] == pid and
                         all(isinstance(record[k], str) and record[k]
                             for k in ("request_id", "action", "from_token", "to_token"))
                         and "result" in record and record["request_id"] not in seen)
                seen.add(record["request_id"])
        for pid, stone in data["tombstones"].items():
            _require(pid in projects and stone["pid"] == pid
                     and stone["phase"] in ("staged", "index_removed", "blocked", "done")
                     and _number(stone["dev"]) and _number(stone["ino"])
                     and all(isinstance(stone[k], str) and stone[k] for k in ("original", "staged")))


def _unique(pairs: list) -> dict:
    mapping = dict(pairs)
    _require(len(pairs) == len(mapping))
    return mapping


@dataclass(frozen=True)
class _File:
    version: Version | None
    raw: bytes | None = None
    data: dict | None = None


def _plain_file(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RegistryError(f"arquivo irregular em {path.name}")
    return info


def _read(path: Path, *, reference: bool = False) -> _File:
    try:
        _plain_file(path)
    except FileNotFoundError:
        return _File(None)
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _validate(data, reference=reference)
        base = None
        for project in data["projects"].values():
            if "transition" in project:
                # sha_prev é dos bytes exatos de antes de P1. O checksum
                # cobre a decisão inteira, inclusive request_id e sha_prev.
                transition = project["transition"]
                checksum = transition.pop("sha256")
                matches = checksum == _digest(_encode(data))
                transition["sha256"] = checksum
                base = data["sha_prev"] if matches and raw == _encode(data) else INVALID_PENDING
        digest = data["sha256"] if reference else _digest(raw)
        return _File(Version(data["seq"], digest, base), raw, data)
    except (ValueError, TypeError, KeyError, RecursionError):
        return _File(CORRUPT, raw)


def _atomic(path: Path, raw: bytes, *, exclusive_hook: Callable | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive_hook is None:
            os.replace(tmp, path)
        else:
            exclusive_hook("before_rename")
            # rename no POSIX sobrescreveria o vencedor de uma corrida.
            install = os.rename if os.name == "nt" else os.link
            install(tmp, path)
            exclusive_hook("after_rename")
    finally:
        tmp.unlink(missing_ok=True)


def _clean_orphans(path: Path, claim_ns: int) -> None:
    pattern = re.compile(rf"\.{re.escape(path.name)}\.[a-z0-9_]{{8}}\.tmp")
    for tmp in path.parent.glob(f".{path.name}.*.tmp"):
        if pattern.fullmatch(tmp.name) and _plain_file(tmp).st_mtime_ns < claim_ns:
            tmp.unlink()


class LifecycleRegistry:
    """Persistência sem cache. Chamadas da mesma raiz são serializadas por L1."""

    def __init__(self, root: Path, *, local_app_data: Path | None = None,
                 hook: Callable[[str], None] = lambda name: None,
                 mark_uncertain: Callable[[str], None] | None = None):
        if local_app_data is None:
            local_app_data = Path(os.environ["LOCALAPPDATA"])
        if not root.is_absolute() or not local_app_data.is_absolute():
            raise ValueError("raiz e LOCALAPPDATA devem ser absolutos")
        self.path = root / "lia_lifecycle.json"
        self.backup = root / "lia_lifecycle.json.bak"
        self.reference = reference_path(root, local_app_data)
        if self.reference.resolve().is_relative_to(root.resolve()):
            raise RegistryError("a referência precisa ficar fora da raiz de projetos")
        self.hook = hook
        self.mark_uncertain = mark_uncertain

    def _write_json(self, data: dict, previous: _File) -> _File:
        _validate(data, reference=False)
        raw = _encode(data)
        if previous.version is None:
            _atomic(self.path, raw, exclusive_hook=self.hook)
            _atomic(self.backup, raw)
        else:
            if previous.version != CORRUPT:
                _atomic(self.backup, previous.raw)
            _atomic(self.path, raw)
        return _File(Version(data["seq"], _digest(raw)), raw, data)

    def _publish(self, registry: _File) -> None:
        # O callback de incerteza pode ter avançado os livros-razão sob L1.
        # Nunca repor o mapa capturado antes dele nem retroceder a referência.
        reference = _read(self.reference, reference=True)
        data = registry.data
        if reference.version == CORRUPT or (reference.version is not None and
                data["seq"] <= reference.version.seq and registry.version != reference.version):
            raise RegistryError("a referência mudou durante a recuperação")
        snapshot = {"seq": data["seq"], "sha256": registry.version.sha,
                    "projects": data["projects"], "ledgers": (reference.data or {}).get("ledgers", {})}
        _validate(snapshot, reference=True)
        _atomic(self.reference, _encode(snapshot))

    def _reset(self, index: Index, states: dict, registry: _File, reference: _File,
               action: str) -> _File:
        ref = reference.data or {}
        trusted = ref.get("projects", {})
        projects = {}
        if action == "create":
            projects = {pid: _project(state) for pid, state in states.items()}
        else:
            # A projeção precede a troca do registro. Se cair, a próxima
            # abertura ainda detecta a regressão e só repete o que falta.
            if self.mark_uncertain is not None:
                for pid in sorted(trusted.keys() | ref.get("ledgers", {}).keys() | states.keys()):
                    self.mark_uncertain(pid)
            for pid in sorted(trusted.keys() | states.keys()):
                prior = trusted.get(pid, {})
                state = prior.get("state", "diverged") if action == "regression" else "diverged"
                if state in _PROJECTIONS and pid in states and states[pid] != state:
                    self._project_index(index, pid, state)
                elif (state == "deleted" and pid in states) or (state != "deleted" and pid not in states):
                    state = "diverged"
                projects[pid] = _project(state, prior.get("epoch", 0))
                if state == "diverged" and (prior.get("state") == "deleted" or prior.get("was_deleted")):
                    projects[pid]["was_deleted"] = True
        data = {"seq": ref.get("seq", -1) + 1, "sha_prev": ref.get("sha256"),
                "projects": projects, "replay": {}, "tombstones": {}}
        current = self._write_json(data, registry)
        self._publish(current)
        return current

    @staticmethod
    def _project_index(index: Index, pid: str, target: str) -> None:
        updated = index.update_entry(pid, **_PROJECTIONS[target])
        if updated.get("id") != pid or _state(updated) != target:
            raise RegistryError("índice não confirmou a projeção")

    def _finish(self, index: Index, pid: str, pending: _File) -> _File:
        data = pending.data
        project = data["projects"][pid]
        t = project["transition"]
        attached = _attach_result(project["state"], _entries(index).get(pid), t["target"])
        target = decide_transition(project["state"], _tombstone_phase(data, pid), attached, t["action"])
        if target != t["target"]:
            raise RegistryError("índice incompatível com a transição pendente")
        if attached.decision == "apply":
            self._project_index(index, pid, t["target"])
        self.hook("P2")
        after = {"lineage": t["lineage"], "epoch": project["epoch"] + 1, "state": t["target"]}
        result = {"pid": pid, "state": after["state"], "token": token(after)}
        replay = {"pid": pid, "request_id": t["request_id"], "action": t["action"],
                  "from_token": t["from_token"], "to_token": token(after), "result": result}
        data["projects"][pid] = after
        data["replay"][pid] = [*data["replay"].get(pid, []), replay][-64:]
        data.update(seq=data["seq"] + 1, sha_prev=_digest(pending.raw))
        current = self._write_json(data, pending)
        self.hook("P3")
        self._publish(current)
        self.hook("P4")
        return current

    def attach(self, index: Index, *, claim_ns: int) -> dict:
        """Repara sob o claim antes da admissão. Pode ser repetido após outra queda."""
        for path in (self.path, self.backup, self.reference):
            _clean_orphans(path, claim_ns)
        registry = _read(self.path)
        reference = _read(self.reference, reference=True)
        backup = _read(self.backup) if registry.version in (None, CORRUPT) else _File(None)
        plan = decide_recovery(registry.version, backup.version, reference.version)
        if plan.action == "reject":
            raise RegistryError("referência corrompida")
        if plan.action in ("create", "regression", "diverge"):
            registry = self._reset(index, _entries(index), registry, reference, plan.action)
        else:
            if plan.use_backup:
                _atomic(self.path, backup.raw)
                registry = backup
            if plan.stale_reference:
                _LOG.warning("Referência de ciclo de vida antiga, seq %d → %d",
                             reference.version.seq, registry.version.seq)
            if plan.action == "finish":
                pid = next(pid for pid, p in registry.data["projects"].items() if "transition" in p)
                registry = self._finish(index, pid, registry)
            elif plan.action == "refresh":
                self._publish(registry)
            elif registry.data["projects"] != reference.data["projects"]:
                raise RegistryError("projeção da referência inválida")
        # Queda entre o rename exclusivo e o primeiro backup.
        if not self.backup.exists():
            _atomic(self.backup, registry.raw)
        return self._reconcile(registry, _entries(index))

    def _reconcile(self, registry: _File, states: dict) -> dict:
        data = registry.data
        projects = data["projects"]
        changed = False
        for pid in sorted(projects.keys() | states.keys()):
            if pid not in projects:
                projects[pid] = _project("diverged")
                changed = True
            else:
                project = projects[pid]
                state = project["state"]
                attached = _attach_result(state, states.get(pid))
                terminal = state == "deleted" or _tombstone_phase(data, pid) == "done"
                # Inclui arquivos da versão anterior com open/archived + done,
                # mesmo quando o índice restaurado coincide com essa projeção.
                if attached.decision == "diverge" or (terminal and state in _PROJECTIONS):
                    project.update(state="diverged", epoch=project["epoch"] + 1)
                    changed = True
                if terminal and project["state"] == "diverged" and not project.get("was_deleted"):
                    project["was_deleted"] = True
                    changed = True
        if changed:
            data.update(seq=data["seq"] + 1, sha_prev=_digest(registry.raw))
            self._publish(self._write_json(data, registry))
        return data

    def transition(self, index: Index, pid: str, action: str, from_token: str,
                   request_id: str) -> dict:
        """CAS já admitido pelo kernel. Persiste a decisão e o resultado para replay."""
        registry = _read(self.path)
        reference = _read(self.reference, reference=True)
        if decide_recovery(registry.version, None, reference.version).action != "keep":
            raise RegistryError("reconciliação necessária")
        data = registry.data
        if data["projects"] != reference.data["projects"]:
            raise RegistryError("projeção da referência inválida")
        for records in data["replay"].values():
            for record in records:
                if record["request_id"] == request_id:
                    if (record["pid"], record["action"], record["from_token"]) != (pid, action, from_token):
                        raise RegistryError("idempotency_conflict")
                    return record
        project = data["projects"].get(pid)
        if not project or token(project) != from_token:
            raise RegistryError("lifecycle_stale")
        attached = _attach_result(project["state"], _entries(index).get(pid))
        target = decide_transition(project["state"], _tombstone_phase(data, pid), attached, action)
        if target is None:
            raise RegistryError("transição incompatível")
        lineage = uuid.uuid4().hex if action == "accept-index" else project["lineage"]
        data["sha_prev"] = registry.version.sha
        project["transition"] = {"phase": "pending", "request_id": request_id, "pid": pid,
                                 "action": action, "from_token": from_token,
                                 "target": target, "lineage": lineage}
        project["transition"]["sha256"] = _digest(_encode(data))
        pending = self._write_json(data, registry)
        self.hook("P1")
        committed = self._finish(index, pid, pending)
        return committed.data["replay"][pid][-1]
