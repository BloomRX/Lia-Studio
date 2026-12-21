"""Registro de ciclo de vida do Studio. O chamador detém o claim e L1.

Não descobre projetos, não abre o índice e não adquire travas. A integração
fornece o índice, o instante do claim (relógio de parede, ns) e, quando há
chat, a operação idempotente que marca tentativas em aberto como incertas.
O Storage fornece a revisão do índice para retomar uma troca interrompida.
Em caso de incerteza, o chamador precisa executar attach novamente.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Callable, Iterable, NamedTuple, Protocol
import uuid


class Index(Protocol):
    def list_projects(self) -> list[dict]: ...
    def update_entry(self, project_id: str, **fields) -> dict: ...


class RegistryError(Exception):
    """Estado não reconciliado ou operação incompatível com o ciclo de vida."""


class RegistryWriteError(RegistryError):
    """Falha persistente ou alteração concorrente durante a retomada."""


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
    # Na recuperação de P1, seq identifica a base confirmada. A seq física
    # do journal v2 continua em data["seq"] para a guarda de escrita.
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


def collect_terminal(sources: Iterable[dict | None]) -> dict[str, dict]:
    """União por PID das fontes validadas. Conserva a primeira evidência conhecida."""
    terminal = {}
    for source in sources:
        if source is None:
            continue
        deleted = source.get("deleted", {})
        pids = set(deleted)
        for pid, project in source["projects"].items():
            if project["state"] == "deleted" or project.get("was_deleted"):
                pids.add(pid)
        for pid, stone in source.get("tombstones", {}).items():
            if stone["phase"] == "done":
                pids.add(pid)
        for pid in pids:
            seq = deleted.get(pid, source)["seq"]
            if pid not in terminal or seq < terminal[pid]["seq"]:
                terminal[pid] = {"seq": seq}
    return terminal


class View(NamedTuple):
    terminal: bool
    base_state: str | None
    indexed: str | None
    pending_target: str | None = None


class Outcome(NamedTuple):
    state: str | None
    projection_action: str | None
    target: str | None


def decide(op: str, view: View) -> Outcome:
    """Decide a admissão, a projeção ou a retomada de um único projeto."""
    terminal, state, indexed, pending = view
    target = projection = None
    if terminal or state == "deleted":
        state = "deleted"
    elif op == "attach":
        # Na regressão, a referência impõe a reprojeção do estado confirmado.
        if state == pending and state in _PROJECTIONS and indexed not in (None, state):
            projection, target = "apply", state
        elif state == "diverged" or (state is not None and state == indexed):
            projection = "keep"
        else:
            state, projection = "diverged", "diverge"
    elif op in _TARGET:
        if state in _PROJECTIONS and indexed == state and state != _TARGET[op]:
            target = _TARGET[op]
    elif op == "accept-index":
        if state == "diverged" and indexed in _PROJECTIONS:
            target = indexed
    elif op in ("finish-archive", "finish-reopen", "finish-accept"):
        projection = "reject"
        if op == "finish-accept":
            if state == "diverged" and indexed in _PROJECTIONS and pending == indexed:
                projection, target = "confirm", pending
        elif (state in _PROJECTIONS and pending == _TARGET[op.removeprefix("finish-")]
              and pending != state and indexed in (state, pending)):
            projection, target = ("confirm" if indexed == pending else "apply"), pending
        if target is not None:
            state = target
    return Outcome(state, projection, target)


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


def _set_deleted(project: dict) -> None:
    if project["state"] != "deleted":
        project.update(state="deleted", epoch=project["epoch"] + 1)
    project.pop("transition", None)
    project.pop("was_deleted", None)


def mark_deleted(data: dict, pid: str) -> dict:
    """Devolve uma cópia com T5 na seq fornecida, sem tocar no índice ou nas pastas."""
    result = deepcopy(data)
    stone = result["tombstones"].get(pid)
    if stone and stone["phase"] != "blocked":
        stone["phase"] = "done"
    result.setdefault("deleted", {}).setdefault(pid, {"seq": result["seq"]})
    result["schema_version"] = 2
    result["deleted"] = collect_terminal([result])
    for other in result["deleted"]:
        _set_deleted(result["projects"][other])
    return result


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
    schema = data.get("schema_version", 1)
    _require(_number(schema) and schema in (1, 2))
    projects = data["projects"]
    _require(isinstance(projects, dict))
    if "anchor" in data:
        anchor = data["anchor"]
        _require(isinstance(anchor, dict) and _SHA.fullmatch(anchor["index"])
                 and ("confirmed" not in anchor or _SHA.fullmatch(anchor["confirmed"]))
                 and re.fullmatch("[0-9a-f]{32}", anchor["generation"])
                 and isinstance(anchor["root"], list) and len(anchor["root"]) == 2
                 and all(_number(n) for n in anchor["root"]) and isinstance(anchor["entries"], dict))
        for key, item in anchor["entries"].items():
            _require(key in projects and isinstance(item, dict) and _SHA.fullmatch(item["fields"])
                     and type(item["internal"]) is bool and isinstance(item["disk"], list)
                     and len(item["disk"]) == 2 and all(_number(n) for n in item["disk"]))
    if "recovery_log" in data:
        _require(isinstance(data["recovery_log"], list) and len(data["recovery_log"]) <= 64)
    if "quarantined" in data:
        _require(isinstance(data["quarantined"], list) and
                 all(isinstance(pid, str) and pid in projects for pid in data["quarantined"]))
    if "tombstones" in data:
        _require(not reference and isinstance(data["tombstones"], dict))
        for pid, stone in data["tombstones"].items():
            _require(pid in projects and stone["pid"] == pid
                     and stone["phase"] in ("staged", "index_removed", "blocked", "done")
                     and _number(stone["dev"]) and _number(stone["ino"])
                     and all(isinstance(stone[k], str) and stone[k] for k in ("original", "staged")))
    deleted = data["deleted"] if schema == 2 else data.get("deleted", {})
    _require(isinstance(deleted, dict))
    for pid, fact in deleted.items():
        _require(isinstance(fact, dict) and _number(fact["seq"]) and fact["seq"] <= data["seq"]
                 and projects[pid]["state"] == "deleted" and "transition" not in projects[pid])
    pending = 0
    for pid, project in projects.items():
        _require(pid and isinstance(project, dict) and project["state"] in _STATES)
        _require(project.keys() <= {"lineage", "epoch", "state", "transition", "was_deleted"})
        if "was_deleted" in project:
            _require(schema == 1 and project["was_deleted"] is True and project["state"] == "diverged")
        _require(isinstance(project["lineage"], str) and project["lineage"]
                 and "." not in project["lineage"] and _number(project["epoch"]))
        if "transition" in project:
            pending += 1
            t = project["transition"]
            if schema == 2:
                _require(_number(t["base_seq"]) and t["base_seq"] < data["seq"])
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


def _unique(pairs: list) -> dict:
    mapping = dict(pairs)
    _require(len(pairs) == len(mapping))
    return mapping


@dataclass(frozen=True)
class _File:
    version: Version | None
    raw: bytes | None = None
    data: dict | None = None
    retries: int = 0  # Só entre P1 e P3, fora do checksum do journal.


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
        seq = data["seq"]
        for project in data["projects"].values():
            if "transition" in project:
                # sha_prev é dos bytes exatos de antes de P1. O checksum
                # cobre a decisão inteira, inclusive request_id e sha_prev.
                transition = project["transition"]
                checksum = transition.pop("sha256")
                matches = checksum == _digest(_encode(data))
                transition["sha256"] = checksum
                base = data["sha_prev"] if matches and raw == _encode(data) else INVALID_PENDING
                if data.get("schema_version") == 2:
                    seq = transition["base_seq"]
        digest = data["sha256"] if reference else _digest(raw)
        return _File(Version(seq, digest, base), raw, data)
    except (ValueError, TypeError, KeyError, RecursionError):
        return _File(CORRUPT, raw)


def _atomic(path: Path, raw: bytes, *, check_root: Callable, exclusive_hook: Callable | None = None) -> None:
    check_root()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive_hook is None:
            check_root()
            os.replace(tmp, path)
        else:
            exclusive_hook("before_rename")
            check_root()
            # rename no POSIX sobrescreveria o vencedor de uma corrida.
            install = os.rename if os.name == "nt" else os.link
            install(tmp, path)
            exclusive_hook("after_rename")
    finally:
        check_root()
        tmp.unlink(missing_ok=True)


def _clean_orphans(path: Path, claim_ns: int) -> None:
    pattern = re.compile(rf"\.{re.escape(path.name)}\.[a-z0-9_]{{8}}\.tmp")
    for tmp in path.parent.glob(f".{path.name}.*.tmp"):
        if pattern.fullmatch(tmp.name) and _plain_file(tmp).st_mtime_ns < claim_ns:
            tmp.unlink()


_PHASE = {"staged": 0, "index_removed": 1, "done": 2, "blocked": 3}
_FINISH = {"archive": "finish-archive", "reopen": "finish-reopen", "accept-index": "finish-accept"}


def _stones(sources: Iterable[dict | None]) -> dict:
    """Um bloqueio exige intervenção manual, mesmo se outra fonte avançou."""
    stones = {}
    for source in sources:
        for pid, stone in (source or {}).get("tombstones", {}).items():
            if pid not in stones or _PHASE[stone["phase"]] > _PHASE[stones[pid]["phase"]]:
                stones[pid] = stone
    return stones


@dataclass(frozen=True)
class _Facts:
    registry: _File
    backup: _File
    reference: _File
    terminal: dict
    tombstones: dict
    max_seq: int

    @property
    def next_seq(self) -> int:
        return self.max_seq + 1


def _audit(data, action, **details):
    event = dict(seq=data["seq"], at=datetime.now(timezone.utc).isoformat(), action=action, **details)
    data["recovery_log"] = [*data.get("recovery_log", []), event][-64:]


class _CommitWrites:
    """Repete só a troca interrompida. Nunca repete P2, uma exclusão ou um aceite."""

    def __init__(self, registry, facts):
        self.registry = registry
        self.expected = self._contents(facts)
        self.index = registry.index_revision() if registry.index_revision else None
        self.retries = 0

    def _contents(self, facts):
        r = self.registry
        return {r.path: facts.registry.raw, r.backup: facts.backup.raw, r.reference: facts.reference.raw}

    def verify(self, pending=None):
        r = self.registry
        try:
            facts = r._facts()
            actual = self._contents(facts)
            if r.index_revision(refresh=True) != self.index:
                raise RegistryWriteError("índice alterado durante a retomada")
            if actual != self.expected and actual != pending:
                raise RegistryWriteError("registro alterado durante a retomada")
            return facts
        except (RegistryError, OSError) as error:
            _LOG.warning("Retomada do registro interrompida na revalidação.")
            raise RegistryWriteError("não foi possível revalidar a gravação") from error

    def write(self, path, raw, *, exclusive_hook=None):
        # As exceções dos pontos de queda não são falhas de gravação.
        in_hook = False

        def observe(point):
            nonlocal in_hook
            in_hook = True
            exclusive_hook(point)
            in_hook = False

        after = {**self.expected, path: raw}
        for delay in (0.02, 0.05, None):
            try:
                if exclusive_hook is None:
                    self.registry._atomic(path, raw)
                else:
                    self.registry._atomic(path, raw, exclusive_hook=observe)
                self.expected = after
                return
            except OSError as error:
                if in_hook or not self.registry.index_revision:
                    raise
                if delay is None:
                    _LOG.warning("Gravação do registro bloqueada após três tentativas.")
                    raise RegistryWriteError("falha persistente ao gravar o registro") from error
                self.retries += 1
                _LOG.warning("Revalidando a gravação do registro após falha de E/S.")
                time.sleep(delay)
                current = self.verify(after)
                if self._contents(current) == after:
                    # A substituição já ocorreu. Nunca trocar de novo às cegas.
                    self.expected = after
                    return


def accept_revision(pid, evidence, registry_sha):
    return _digest(_encode([pid, registry_sha, evidence["root"], evidence["index"], evidence["entries"].get(pid)]))


def _restored_projects(facts, observed):
    """Só uma geração conhecida pode explicar uma cópia anterior ou sem registro."""
    ref = facts.reference.data or {}
    anchor = ref.get("anchor")
    current = facts.registry.data
    if not anchor or not observed:
        return set()
    replaced = observed["root"] != anchor["root"]
    empty = facts.registry.version is None and facts.backup.version is None
    initial = empty and observed["index"] == anchor["index"]
    previous = (current and current["seq"] < ref["seq"]
                and current.get("anchor", {}).get("generation") == anchor["generation"]
                and all("transition" not in p for p in current["projects"].values()))
    if not (initial or replaced and (previous or empty and observed["index"] == anchor.get("confirmed"))):
        return set()
    known = current["anchor"]["entries"] if previous else anchor["entries"]
    result = set()
    for pid, evidence in observed["entries"].items():
        prior = known.get(pid)
        if (prior and prior["fields"] == evidence["fields"]
                and (prior["disk"] == evidence["disk"]
                     or (initial or replaced) and prior["internal"] and evidence["internal"])
                and ref["projects"].get(pid, {}).get("state") in _PROJECTIONS
                and pid not in ref.get("quarantined", ())
                and pid not in facts.terminal and pid not in facts.tombstones):
            result.add(pid)
    return result


class LifecycleRegistry:
    """Persistência sem cache. Chamadas da mesma raiz são serializadas por L1."""

    def __init__(self, root: Path, *, local_app_data: Path | None = None,
                 hook: Callable[[str], None] = lambda name: None,
                 mark_uncertain: Callable[[str], None] | None = None, index_revision=None):
        if local_app_data is None:
            local_app_data = Path(os.environ["LOCALAPPDATA"])
        if not root.is_absolute() or not local_app_data.is_absolute():
            raise ValueError("raiz e LOCALAPPDATA devem ser absolutos")
        # A C3a também funciona só com o claim e um Index, sem Storage.
        self._root_info = root.stat()
        self.path = root / "lia_lifecycle.json"
        self.backup = root / "lia_lifecycle.json.bak"
        self.reference = reference_path(root, local_app_data)
        if self.reference.resolve().is_relative_to(root.resolve()):
            raise RegistryError("a referência precisa ficar fora da raiz de projetos")
        self.hook = hook
        self.mark_uncertain = mark_uncertain
        self.index_revision = index_revision

    def _check_root(self):
        try:
            if os.path.samestat(self._root_info, self.path.parent.stat()):
                return
        except OSError:
            pass
        raise RegistryError("storage_root_changed")

    def _atomic(self, path, raw, *, exclusive_hook=None):
        _atomic(path, raw, check_root=self._check_root, exclusive_hook=exclusive_hook)

    def _facts(self) -> _Facts:
        self._check_root()
        registry = _read(self.path)
        backup = _read(self.backup)
        reference = _read(self.reference, reference=True)
        sources = (registry.data, backup.data, reference.data)
        terminal = collect_terminal(sources)
        maximum = max((s["seq"] for s in sources if s is not None), default=-1)
        return _Facts(registry, backup, reference, terminal, _stones(sources), maximum)

    def _preserve(self, facts):
        """Cópias exatas fora da raiz, exclusivas e completas antes da decisão P1."""
        self._check_root()
        key = uuid.uuid4().hex
        directory = self.reference.parent / f"{self.reference.stem}.recovery-{key}"
        if directory.resolve().is_relative_to(self.path.parent.resolve()):
            raise RegistryError("backup de recuperação dentro da raiz")
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, source in (("registry.json", facts.registry), ("reference.json", facts.reference),
                             ("registry.json.bak", facts.backup)):
            if source.raw is not None:
                self._atomic(directory / name, source.raw)
        if self._facts() != facts:
            raise RegistryError("registro alterado durante o backup")
        return key

    def _write_json(self, data: dict, facts: _Facts, writes: _CommitWrites) -> _File:
        previous = facts.registry
        _validate(data, reference=False)
        raw = _encode(data)
        if previous.version is None:
            writes.write(self.path, raw, exclusive_hook=self.hook)
            writes.write(self.backup, raw)
        elif previous.version == CORRUPT:
            writes.write(self.path, raw)
        else:
            # Se só o .bak guarda um fato, não o substituir antes que a
            # união esteja durável. Uma queda entre as trocas deve ser segura.
            defer = (facts.backup.data is not None and
                     (facts.backup.data["seq"] > previous.data["seq"]
                      or facts.tombstones != previous.data["tombstones"]
                      or facts.terminal != collect_terminal([previous.data])))
            if not defer:
                writes.write(self.backup, previous.raw)
            writes.write(self.path, raw)
            if defer:
                writes.write(self.backup, previous.raw)
        return _File(Version(data["seq"], _digest(raw)), raw, data)

    def _publish(self, registry: _File, writes: _CommitWrites) -> _File:
        # O callback de incerteza pode ter avançado os livros-razão sob L1.
        reference = _read(self.reference, reference=True)
        data = registry.data
        if reference.version == CORRUPT or (reference.version is not None and
                data["seq"] <= reference.version.seq and registry.version != reference.version):
            raise RegistryError("a referência mudou durante a recuperação")
        deleted = collect_terminal([data, reference.data])
        if deleted != data["deleted"]:
            # Uma testemunha nova entre P3 e P4 também precisa entrar nos
            # bytes cobertos pelo hash. Repetir só a gravação, sem repetir P2.
            facts = self._facts()
            corrected = {**deepcopy(data), "deleted": deleted, "seq": facts.next_seq,
                         "sha_prev": registry.version.sha}
            return self._commit(corrected, facts)
        snapshot = {"schema_version": 2, "seq": data["seq"], "sha256": registry.version.sha,
                    "projects": data["projects"], "deleted": deleted,
                    "ledgers": (reference.data or {}).get("ledgers", {})}
        for key in ("anchor", "recovery_log"):
            if key in data:
                snapshot[key] = data[key]
        # A referência nunca fornece caminhos para remover ou restaurar pastas.
        blocked = set(data.get("quarantined", ()))
        blocked.update(pid for pid, stone in data["tombstones"].items() if stone["phase"] != "done")
        if blocked:
            snapshot["quarantined"] = sorted(blocked)
        _validate(snapshot, reference=True)
        if writes.retries and reference.raw != writes.expected[self.reference]:
            raise RegistryWriteError("referência alterada durante a retomada")
        writes.expected[self.reference] = reference.raw
        writes.write(self.reference, _encode(snapshot))
        return registry

    def _commit(self, data: dict | None, facts: _Facts, *, phase: str = "",
                discard_staged: str | None = None, auditing=False) -> _File:
        """Única saída para o disco. Sem dados novos, só repõe cópias do confirmado."""
        if facts.reference.version == CORRUPT:
            raise RegistryError("referência corrompida")
        current = facts.registry
        writes = _CommitWrites(self, facts)
        if data is not None:
            if data["seq"] != facts.max_seq + 1:
                raise RegistryError("sequência diferente do máximo mais um")
            data.pop("indexed_after_delete", None)
            projects = data["projects"]
            previous = (current.data or {}).get("deleted", {})
            for pid in previous:
                if (pid not in data.get("deleted", {}) or pid not in projects
                        or projects[pid]["state"] != "deleted" or "transition" in projects[pid]):
                    raise RegistryError("tentativa de remover exclusão terminal")
            data["schema_version"] = 2
            data["tombstones"] = _stones([data, {"tombstones": facts.tombstones}])
            if discard_staged is not None:
                if data["tombstones"][discard_staged]["phase"] != "staged" or discard_staged in facts.terminal:
                    raise RegistryError("descarte de exclusão já confirmada")
                del data["tombstones"][discard_staged]
            data["deleted"] = collect_terminal([data]) | facts.terminal
            for pid in data["deleted"]:
                if pid not in projects:
                    projects[pid] = _project("deleted")
                _set_deleted(projects[pid])
            for pid in data["tombstones"].keys() - projects.keys():
                projects[pid] = _project("diverged")
            if phase == "P1":
                pending = next(p["transition"] for p in projects.values() if "transition" in p)
                pending["sha256"] = _digest(_encode(data))
            current = self._write_json(data, facts, writes)
            if discard_staged is not None:
                # Só após a restauração física. Uma queda entre as trocas
                # reencontra staged no backup e repete o descarte por identidade.
                writes.write(self.backup, current.raw)
        elif current.data is None or current.data.get("deleted") != facts.terminal:
            raise RegistryError("registro não reconciliado")
        if phase in ("P1", "P3"):
            self.hook(phase)
        if phase not in ("P1", "keep"):
            current = self._publish(current, writes)
            if phase == "P3":
                self.hook("P4")
        # Queda entre o rename exclusivo e o primeiro backup.
        if not self.backup.exists():
            writes.write(self.backup, current.raw)
        if writes.retries or auditing:
            verified = writes.verify()
            if phase == "P1":
                return replace(current, retries=writes.retries)
            if not auditing:
                audited = {**current.data, "seq": verified.next_seq, "sha_prev": current.version.sha}
                _audit(audited, "registry-retry", retries=writes.retries)
                return self._commit(audited, verified, auditing=True)
        return current

    def _reset(self, index: Index, states: dict, facts: _Facts, action: str,
               initial_lineages: dict | None = None) -> _File:
        ref = facts.reference.data or {}
        trusted = ref.get("projects", {})
        if action != "create" and self.mark_uncertain is not None:
            for pid in sorted(trusted.keys() | ref.get("ledgers", {}).keys() | states.keys()):
                self.mark_uncertain(pid)
            # Conferir a referência antes da projeção, pois o callback pode
            # ter publicado uma exclusão junto com os livros-razão.
            latest = self._facts()
            if latest.reference.version != facts.reference.version:
                raise RegistryError("a referência mudou durante a recuperação")
            facts = latest
        observed = index.evidence(facts.tombstones) if hasattr(index, "evidence") else None
        restored_pids = _restored_projects(facts, observed)
        projects = {}
        for pid in sorted(trusted.keys() | states.keys() | facts.terminal.keys() | facts.tombstones.keys()):
            prior = trusted.get(pid, {})
            base = "diverged"
            target = None
            if action == "create" or pid in restored_pids:
                base = states[pid]
            elif action == "regression":
                base = prior.get("state", "diverged")
                if base in _PROJECTIONS:
                    target = base
            outcome = decide("attach", View(pid in facts.terminal, base, states.get(pid), target))
            if outcome.projection_action == "apply":
                self._project_index(index, pid, outcome.target)
            projects[pid] = _project(outcome.state, prior.get("epoch", 0))
            if action == "create" and initial_lineages and pid in initial_lineages:
                projects[pid]["lineage"] = initial_lineages[pid]
        data = {"seq": facts.next_seq, "sha_prev": ref.get("sha256"), "projects": projects,
                "deleted": facts.terminal.copy(), "replay": {}, "tombstones": facts.tombstones}
        if observed:
            data["anchor"] = dict(observed, generation=uuid.uuid4().hex)
            if action != "create":
                orphaned = set(ref.get("quarantined", ())) - facts.tombstones.keys() - facts.terminal.keys()
                if orphaned:
                    data["quarantined"] = sorted(orphaned)
                    for pid in orphaned:
                        projects[pid]["state"] = "diverged"
                data["recovery_log"] = ref.get("recovery_log", [])
                key = self._preserve(facts)
                _audit(data, "restore-root" if restored_pids else action,
                       recovered=len(restored_pids), backup=key)
        return self._commit(data, facts)

    @staticmethod
    def _project_index(index: Index, pid: str, target: str) -> None:
        updated = index.update_entry(pid, **_PROJECTIONS[target])
        if updated.get("id") != pid or _state(updated) != target:
            raise RegistryError("índice não confirmou a projeção")

    def _finish(self, index: Index, pid: str, pending: _File, facts: _Facts) -> _File:
        if facts.reference.version == CORRUPT:
            raise RegistryError("referência corrompida")
        data = deepcopy(pending.data)
        if pending.retries:
            _audit(data, "registry-retry", retries=pending.retries)
        project = data["projects"][pid]
        t = project["transition"]
        states = _entries(index)
        if t["action"] == "accept-index" and "revision" in t:
            observed = index.evidence(facts.tombstones, only=pid, manual=True)
            if accept_revision(pid, observed, data["sha_prev"]) != t["revision"]:
                # Após uma queda em P1, a confirmação não vale para outra versão.
                del project["transition"]
                data.update(seq=facts.next_seq, sha_prev=_digest(pending.raw))
                _audit(data, "accept-stale", pid=pid, backup=t["backup"])
                return self._commit(data, facts)
        view = View(pid in facts.terminal, project["state"], states.get(pid), t["target"])
        outcome = decide(_FINISH[t["action"]], view)
        if outcome.state == "deleted":
            # Uma pendência legada pode anteceder a descoberta de T5 no .bak.
            # Não há P2 nem recibo de sucesso para essa operação.
            return self._reconcile(pending, states, facts)
        if outcome.target != t["target"] or pid in facts.tombstones:
            raise RegistryError("índice incompatível com a transição pendente")
        if outcome.projection_action == "apply":
            self._project_index(index, pid, outcome.target)
        self.hook("P2")
        after = {"lineage": t["lineage"], "epoch": project["epoch"] + 1, "state": outcome.state}
        result = {"pid": pid, "state": after["state"], "token": token(after)}
        replay = {"pid": pid, "request_id": t["request_id"], "action": t["action"],
                  "from_token": t["from_token"], "to_token": token(after), "result": result}
        data["projects"][pid] = after
        data["replay"][pid] = [*data["replay"].get(pid, []), replay][-64:]
        data.update(seq=facts.next_seq, sha_prev=_digest(pending.raw))
        if t["action"] == "accept-index":
            _audit(data, "accept-index", pid=pid, target=outcome.state, backup=t.get("backup"))
        if "anchor" in data and hasattr(index, "evidence"):
            observed = index.evidence(facts.tombstones, only=pid)
            witness = observed["entries"].get(pid)
            data["anchor"]["confirmed"] = observed["index"]
            if witness:
                data["anchor"]["entries"][pid] = witness
        return self._commit(data, facts, phase="P3")

    @staticmethod
    def _check_reference(registry: _File, facts: _Facts) -> None:
        left = registry.data["projects"]
        right = facts.reference.data["projects"]
        for pid in (left.keys() | right.keys()) - facts.terminal.keys():
            if left.get(pid) != right.get(pid):
                raise RegistryError("projeção da referência inválida")

    def attach(self, index: Index, *, claim_ns: int, restored=False,
               initial_lineages=None, initialize=True, initial_timeout=None) -> dict | None:
        """Repara sob o claim. A anomalia do índice é transitória e não vai ao disco."""
        for path in (self.path, self.backup, self.reference):
            self._check_root()
            _clean_orphans(path, claim_ns)
        facts = self._facts()
        registry, backup, reference = facts.registry, facts.backup, facts.reference
        plan = decide_recovery(registry.version, backup.version, reference.version)
        if (initial_timeout is not None and registry.data == initial_timeout
                and backup.version is None and reference.version is None):
            plan = Recovery("create")
        # O envelope genérico da preparação C1 não é um registro C3a.
        # Sem testemunha nativa, manter a leitura conservadora da C1.
        if (not initialize and registry.version == CORRUPT and backup.data is None
                and reference.version is None):
            try:
                legacy = json.loads(registry.raw)
            except (ValueError, RecursionError):
                legacy = None
            if isinstance(legacy, dict) and set(legacy) == {"schema_version", "data"}:
                return None
        if plan.action == "reject":
            raise RegistryError("referência corrompida")
        if plan.action == "create" and not initialize:
            return None  # O primeiro arquivamento materializa as raízes antigas.
        states = _entries(index)
        if plan.action in ("create", "regression", "diverge"):
            registry = self._reset(index, states, facts, plan.action, initial_lineages)
        else:
            if plan.use_backup:
                registry = backup
            if plan.stale_reference:
                _LOG.warning("Referência de ciclo de vida antiga, seq %d → %d",
                             reference.version.seq, registry.version.seq)
            if plan.action == "finish":
                pid = next(pid for pid, p in registry.data["projects"].items() if "transition" in p)
                self._finish(index, pid, registry, facts)
                facts = self._facts()
                registry = facts.registry
                states = _entries(index)
            elif plan.action == "keep":
                self._check_reference(registry, facts)
            # Só a restauração explícita de um backup autoriza reprojetar.
            # Na abertura normal a mesma diferença denuncia um escritor antigo.
            if restored:
                for pid, project in registry.data["projects"].items():
                    state = project["state"]
                    view = View(pid in facts.terminal, state, states.get(pid), state)
                    outcome = decide("attach", view)
                    if outcome.projection_action == "apply":
                        self._project_index(index, pid, state)
                        states[pid] = state
            moved = registry.data.get("anchor", {}).get("root") != [self._root_info.st_dev, self._root_info.st_ino]
            observed = (index.evidence(facts.tombstones, moved=moved) if hasattr(index, "evidence") else None)
            registry = self._reconcile(registry, states, facts, refresh=plan.action == "refresh",
                                       observed=observed, legacy=plan.action == "keep" and not restored)
        data = registry.data
        indexed = sorted(data["deleted"].keys() & states.keys())
        return {**data, "indexed_after_delete": indexed} if indexed else data

    def register(self, pid: str, lineage: str, *, index=None) -> None:
        """Só para o PID recém-criado pelo dono sob L1, nunca para descoberta."""
        facts = self._facts()
        registry = facts.registry
        if decide_recovery(registry.version, None, facts.reference.version).action != "keep":
            raise RegistryError("reconciliação necessária")
        self._check_reference(registry, facts)
        data = deepcopy(registry.data)
        if pid in data["projects"] or pid in facts.terminal:
            raise RegistryError("identidade já reservada")
        data["projects"][pid] = {"state": "open", "lineage": lineage, "epoch": 0}
        if "anchor" in data and index is not None:
            witness = index.evidence(facts.tombstones, only=pid)["entries"].get(pid)
            if witness:
                data["anchor"]["entries"][pid] = witness
        data.update(seq=facts.next_seq, sha_prev=registry.version.sha)
        self._commit(data, facts)

    def advance_delete(self, stone: dict, action: str, *, indexed_state=None) -> dict:
        """T0, T3, T5 ou resolução de uma pendência. O Storage detém L1."""
        facts = self._facts()
        registry = facts.registry
        if decide_recovery(registry.version, None, facts.reference.version).action != "keep":
            raise RegistryError("reconciliação necessária")
        self._check_reference(registry, facts)
        data = deepcopy(registry.data)
        pid = stone["pid"]
        project = data["projects"].get(pid)
        previous = facts.tombstones.get(pid)
        if not project or pid in facts.terminal or previous != data["tombstones"].get(pid):
            raise RegistryError("exclusão incompatível com o registro")
        data.update(seq=facts.next_seq, sha_prev=registry.version.sha)
        if action == "staged":
            if (previous is not None or stone["phase"] != "staged" or project["state"] not in _PROJECTIONS
                    or project["state"] != indexed_state or token(project) != stone["from_token"]):
                raise RegistryError("exclusão incompatível com o projeto")
            data["tombstones"][pid] = dict(stone)
        elif previous != stone or previous["phase"] not in ("staged", "index_removed"):
            raise RegistryError("a exclusão pendente mudou")
        elif action == "discard":
            return self._commit(data, facts, discard_staged=pid).data
        elif action == "done" and previous["phase"] == "index_removed":
            data = mark_deleted(data, pid)
            if "request_id" in stone:
                target = token(data["projects"][pid])
                record = dict(pid=pid, action="delete", request_id=stone["request_id"],
                              from_token=stone["from_token"], to_token=target,
                              result=dict(pid=pid, state="deleted", token=target))
                data["replay"][pid] = [*data["replay"].get(pid, []), record][-64:]
        elif action == "blocked" or (action == "index_removed" and previous["phase"] == "staged"):
            data["tombstones"][pid]["phase"] = action
        else:
            raise RegistryError("fase de exclusão incompatível")
        return self._commit(data, facts).data

    def _reconcile(self, registry: _File, states: dict, facts: _Facts, *, refresh: bool = False,
                   observed=None, legacy=False) -> _File:
        data = deepcopy(registry.data)
        projects = data["projects"]
        anchor = data.get("anchor")
        trusted = (legacy and observed and anchor and anchor == (facts.reference.data or {}).get("anchor")
                   and registry is facts.registry and facts.max_seq == data["seq"] and not data.get("unclean_shutdown"))
        moved = (trusted and anchor["root"] != observed["root"] and "confirmed" in anchor
                 and anchor["confirmed"] in (observed["index"], observed.get("previous")))
        accepted = []
        for pid in sorted(projects.keys() | states.keys() | facts.terminal.keys() | facts.tombstones.keys()):
            project = projects.get(pid)
            # T2 já retirou a entrada. Só T5 avança a época dessa transição.
            if (project and pid not in states and pid not in facts.terminal
                    and facts.tombstones.get(pid, {}).get("phase") in ("staged", "index_removed", "blocked")):
                continue
            base = project["state"] if project else None
            if (trusted and base in _PROJECTIONS and states.get(pid) in _PROJECTIONS
                    and states[pid] != base and pid not in facts.terminal and pid not in facts.tombstones
                    and pid in anchor["entries"] and pid in observed["entries"]
                    and ((anchor["root"] == observed["root"] and anchor["entries"][pid] == observed["entries"][pid])
                         or (moved and anchor["entries"][pid]["internal"] and observed["entries"][pid]["internal"]
                             and anchor["entries"][pid]["fields"] == observed["entries"][pid]["fields"]))):
                projects[pid] = _project(states[pid], project["epoch"] + 1)
                accepted.append((pid, base, states[pid]))
                continue
            outcome = decide("attach", View(pid in facts.terminal, base, states.get(pid)))
            if project is None:
                projects[pid] = _project(outcome.state)
            elif outcome.state != base:
                project.update(state=outcome.state, epoch=project["epoch"] + 1)
        if moved:
            data["anchor"] = dict(root=observed["root"], generation=uuid.uuid4().hex, entries=observed["entries"],
                                  index=anchor["index"], confirmed=observed["index"])
        elif observed and not anchor:
            data["anchor"] = dict(observed, generation=uuid.uuid4().hex)
        if (registry is not facts.registry or data["seq"] < facts.max_seq
                or data.get("schema_version") != 2 or data.get("deleted") != facts.terminal
                or data["tombstones"] != facts.tombstones or data != registry.data):
            data.update(seq=facts.next_seq, sha_prev=_digest(registry.raw))
            if moved:
                _audit(data, "restore-pair")
            for pid, prior, target in accepted:
                # Uma reversão isolada do índice deixa a mesma prova que um
                # escritor antigo. Registrar o que foi observado, sem atribuir autoria.
                _audit(data, "legacy-index", pid=pid, prior=prior, target=target,
                       evidence="restored-pair" if moved else "same-directory", origin="unknown")
            return self._commit(data, facts)
        ref = facts.reference.data or {}
        if (refresh or ref.get("deleted") != facts.terminal or ref.get("schema_version") != 2
                or ref.get("projects") != projects):
            return self._commit(None, facts)
        if facts.backup.version is None:
            return self._commit(None, facts, phase="keep")
        return registry

    def transition(self, index: Index, pid: str, action: str, from_token: str,
                   request_id: str) -> dict:
        """CAS já admitido pelo kernel. Persiste a decisão e o resultado para replay."""
        facts = self._facts()
        registry, reference = facts.registry, facts.reference
        if decide_recovery(registry.version, None, reference.version).action != "keep":
            raise RegistryError("reconciliação necessária")
        self._check_reference(registry, facts)
        data = deepcopy(registry.data)
        for records in data["replay"].values():
            for record in records:
                if record["request_id"] == request_id:
                    if (record["pid"], record["action"], record["from_token"]) != (pid, action, from_token):
                        raise RegistryError("idempotency_conflict")
                    return record
        project = data["projects"].get(pid)
        if not project or token(project) != from_token:
            raise RegistryError("lifecycle_stale")
        view = View(pid in facts.terminal, project["state"], _entries(index).get(pid))
        target = decide(action, view).target
        if target is None or action not in _FINISH or pid in facts.tombstones:
            raise RegistryError("transição incompatível")
        lineage = uuid.uuid4().hex if action == "accept-index" else project["lineage"]
        data["sha_prev"] = registry.version.sha
        project["transition"] = {"phase": "pending", "request_id": request_id, "pid": pid,
                                 "action": action, "from_token": from_token,
                                 "base_seq": data["seq"], "target": target, "lineage": lineage}
        if action == "accept-index":
            project["transition"]["backup"] = self._preserve(facts)
            if hasattr(index, "evidence"):
                observed = index.evidence(facts.tombstones, only=pid, manual=True)
                revision = accept_revision(pid, observed, registry.version.sha)
                if (pid not in observed["entries"] or
                        request_id.startswith("accept-index-") and request_id != "accept-index-" + revision):
                    raise RegistryError("índice alterado antes do aceite")
                project["transition"]["revision"] = revision
        data["seq"] = facts.next_seq
        pending = self._commit(data, facts, phase="P1")
        committed = self._finish(index, pid, pending, self._facts())
        if pid in committed.data["deleted"] or committed.data["projects"][pid]["state"] == "diverged":
            raise RegistryError("transição incompatível")
        return committed.data["replay"][pid][-1]
