"""Armazenamento local-first da Lia Studio.

Tudo é salvo em arquivos legíveis no computador do Dev. Nenhum dado sai da máquina
por padrão. O local dos projetos é configurável (env LIA_PROJECTS_DIR).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
import weakref
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from functools import cached_property, partial, wraps
from pathlib import Path
from typing import Any, Callable, Dict, List, NoReturn, Optional

from . import project_folders
from .env_contract import ContractError, owner_guard, redact
from .export_redaction import redact_document
from .kernel import Kernel, KernelError, _Gate
from .lifecycle_registry import (LifecycleRegistry, RegistryError, RegistryWriteError, _PROJECTIONS, _state, accept_revision,
                                 decide_tombstone, monotonic_updated)

INDEX_FILE = "lia_index.json"
INDEX_VERSION = 2
RECOVERY_ACTION = ("Gravações bloqueadas. Verifique o espaço e as permissões, reinicie o Studio "
                   "e confira a Integridade em Dados locais antes de repetir a ação.")
SCHEMA_VERSION = 2
EXTERNAL_ACCOUNTS_VERSION = 3
PREFERENCES_FILE = "preferences.json"
ROLES_FILE = "coordination_profiles.json"
CAPABILITIES_FILE = "agent_capabilities.json"
PROJECT_TYPES = ("game", "app", "sdk", "research", "art", "other")
_ROOT_STATES = weakref.WeakValueDictionary()
_LOCK_GUARD = threading.Lock()
_EXACT_JSON_FILES = {name + suffix for name in (PREFERENCES_FILE, ROLES_FILE, CAPABILITIES_FILE, INDEX_FILE, "decisions.json",
                                              "conversation.json", "conversation_metadata.json")
                     for suffix in ("", ".bak")}
_EXACT_FILES = _EXACT_JSON_FILES | {
    "PROJECT_BRIEF.md", "EXECUTION_BRIEF.md", "GDD.md", "SCOPE.md", "DECISIONS.md",
    "REFERENCIAS.md", "JOURNAL.md",
}
GLOBAL_FILES = {"lia_settings.json", "runtime_policy.json", "combo_declarations.json", "gateway_connection.json",
                "agent_accounts.json", PREFERENCES_FILE, ROLES_FILE, CAPABILITIES_FILE}

# Documentos em Markdown (editáveis pelo Dev) e dados estruturados (JSON).
MARKDOWN_DOCS = [
    "PROJECT_BRIEF.md",
    "EXECUTION_BRIEF.md",  # snapshot revisável da rota de brief, não altera os gates
    "GDD.md",
    "SCOPE.md",
    "REFERENCIAS.md",
    "RELEASE.md",
    "JOURNAL.md",
    "HANDOFF.md",  # gerado apenas após revisão e confirmação explícitas
    # Estes são renderizados a partir de dados estruturados, mas também editáveis:
    "DECISIONS.md",
    "MODULE_INDEX.md",
    "ASSET_REGISTER.md",
]

STRUCTURED_FILES = [
    "decisions.json",
    "modules.json",
    "qa.json",
    "evidence.json",
    "sessions.json",
    "attempt_events.json",  # histórico opcional de tentativas, sem alterar Sessions simuladas
    "godot_config.json",
    "godot_runs.json",
    "editor_config.json",
    "editor_runs.json",
    "unreal_runs.json",
    "agent_runs.json",
    "agent_chains.json",
    "agent_runtime_config.json",
    "coordinator_requests.json",
    "conversation.json",
    "conversation_context.json",
    "conversation_metadata.json",
    "run_history.json",  # evidências e revisões de execuções
    "validation_sessions.json",  # processos de análise sintática, separados da simulação
    "code_changes.json",  # alterações assistidas após diff e confirmação
    "draft_jobs.json",  # metadados de inferência local cancelável, sem prompts
    "assets.json",
    "gameplay_loop.json",
    "release.json",
    "engine_profile.json",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(name: str) -> str:
    base = "".join(c if c.isalnum() or c in "-_" else "-" for c in name.strip().lower())
    base = base.strip("-") or "projeto"
    return base[:40]


_ROOT_LOCK = threading.Lock()


def resolve_root(projects_dir=None) -> Path:
    """Seleciona a raiz antes de reservar arquivos, portas ou iniciar filhos."""
    from .local_server import owner_verifier

    with _ROOT_LOCK:
        if owner_guard.root is not None:
            if projects_dir is not None and Path(projects_dir) != owner_guard.root:
                raise ContractError("a raiz configurada difere da raiz inicial")
            return owner_guard.root
        source = str(projects_dir) if projects_dir is not None else os.environ.get("LIA_PROJECTS_DIR", "")
        try:
            default = (Path.home() / "LiaStudioProjects").resolve()
            selected = Path(source).expanduser().resolve() if source else default
            verifiers = [owner_verifier(path) for path in {selected, default}]
        except (OSError, StorageError, RuntimeError, ValueError):
            raise ContractError("não foi possível validar a raiz do Studio") from None
        owner_guard.arm(selected, verifiers, os.environ, source)
        return selected


def default_projects_dir() -> Path:
    return owner_guard.root or resolve_root()


def storage_id(path: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()


class StorageError(Exception):
    pass


class _DeleteRefused(KernelError):
    """Sem efeito pendente. A fachada preserva o erro original do Storage."""


class _DeletePending(StorageError):
    """T3 confirmado. A limpeza da quarentena ainda precisa de recuperação."""


class ProjectTransitionError(StorageError):
    def __init__(self, code, pid):
        super().__init__(f"projeto não encontrado: {pid}" if code == "deleted" else code)
        self.code = code
        self.status = 409


class FieldError(StorageError):
    def __init__(self, field, reason, expected, action, *, status=400):
        super().__init__(f"{field}: {reason}")
        self.status = status
        self.payload = {"error": str(self), "validation": {
            "field": field, "reason": reason, "expected": expected, "action": action}}


def validate_project_type(value: Any) -> str:
    if type(value) is not str or value not in PROJECT_TYPES:
        raise StorageError("tipo de projeto inválido")
    return value


class _Index(dict):
    """Os mesmos bytes validados servem à revisão e à troca condicional."""

    def __init__(self, data, original):
        super().__init__(data)
        self.original = original


class _ProjectEntry(dict):
    # O servidor monta a resposta depois de soltar L1. Congelar o contexto
    # desta leitura sem acrescentar campos ao JSON ou reter o Storage.
    __slots__ = ("revision_context",)


def project_revision(entry: dict) -> str:
    # Mesma projeção para índices antigos e para a lista. O relógio sozinho
    # não distingue duas edições no mesmo segundo.
    data = {"project_type": "game", "description": "", **entry}
    context = getattr(entry, "revision_context", None)
    payload = (data, *context) if context else data
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _project_conflict():
    return FieldError("revision", "o projeto mudou", "revisão atual",
                      "revise a versão salva antes de editar novamente", status=409)


def _validate_description(value: str) -> None:
    if (not isinstance(value, str) or len(value) > 2000 or
            any((ord(c) < 32 and c not in "\t\r\n") or "\ud800" <= c <= "\udfff" for c in value)):
        raise StorageError("informe uma descrição de até 2.000 caracteres")


def _external_accounts(name, data):
    return (name == "agent_accounts.json" and isinstance(data, dict) and isinstance(data.get("accounts"), dict)
            and any(isinstance(row, dict) and "external" in row for row in data["accounts"].values()))


def _decode_json(text: str, name: str, *, display_only=False) -> Any:
    """Lê v1 sem envelope e v2 com envelope, sem regravar ao ler."""
    try:
        if name in (ROLES_FILE, CAPABILITIES_FILE, "conversation.json", "conversation_context.json", "conversation_metadata.json"):
            from .coord.policy import _unique
            raw = json.loads(text, object_pairs_hook=_unique)
        else:
            raw = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise StorageError(f"JSON inválido em {name}; restaure o backup após revisão") from exc
    if name == INDEX_FILE:
        if not isinstance(raw, dict) or type(raw.get("version", 1)) is not int or raw.get("version", 1) not in (1, INDEX_VERSION):
            raise StorageError(f"versão ou formato incompatível em {name}")
        if not isinstance(raw.get("projects"), list) or any(
            not isinstance(p, dict) or not isinstance(p.get("id"), str)
            or not isinstance(p.get("folder"), str) for p in raw["projects"]
        ):
            raise StorageError(f"índice de projetos inválido em {name}")
        for entry in raw["projects"]:
            validate_project_type(entry.get("project_type", "game"))
            _validate_description(entry.get("description", ""))
        return _Index(raw, text)
    if name in (ROLES_FILE, CAPABILITIES_FILE) and (
            type(raw) is not dict or set(raw) != {"schema_version", "data"}):
        raise StorageError("estrutura inválida nas preferências de agentes")
    if isinstance(raw, dict) and "schema_version" in raw:
        if name == PREFERENCES_FILE and raw["schema_version"] == SCHEMA_VERSION and set(raw) != {"schema_version", "data"}:
            raise StorageError("estrutura inválida nas preferências gerais")
        version = EXTERNAL_ACCOUNTS_VERSION if _external_accounts(name, raw.get("data")) else SCHEMA_VERSION
        if type(raw.get("schema_version")) is not int or raw["schema_version"] != version or "data" not in raw:
            raise StorageError(f"versão ou formato incompatível em {name}")
        if name in ("conversation.json", "conversation_metadata.json") and set(raw) != {"schema_version", "data"}:
            raise StorageError("Formato de conversa desconhecido. Confira Dados locais.")
        raw = raw["data"]
    elif _external_accounts(name, raw):
        raise StorageError("perfis externos exigem a versão compatível do cadastro de contas")
    expected = list if name in {"decisions.json", "modules.json", "qa.json", "evidence.json", "sessions.json", "attempt_events.json", "validation_sessions.json", "code_changes.json", "draft_jobs.json", "assets.json", "run_history.json", "godot_runs.json", "editor_runs.json", "unreal_runs.json", "agent_runs.json", "agent_chains.json"} else dict
    if not isinstance(raw, expected):
        raise StorageError(f"estrutura inválida em {name} (esperado {expected.__name__})")
    if name == PREFERENCES_FILE:
        from . import preferences
        preferences.validate(raw)
    if name in (ROLES_FILE, CAPABILITIES_FILE):
        from . import coordination_profiles
        coordination_profiles.validate(raw, name)
    if name == "conversation.json" and not display_only:
        from . import conversation_runs
        conversation_runs.validate(raw)
    if name == "conversation_context.json" and (set(raw) != {"share"} or type(raw["share"]) is not bool):
        raise StorageError("Escolha de contexto inválida. Confira os dados do projeto.")
    if name == "conversation_metadata.json":
        from . import conversation_runs
        conversation_runs.validate_metadata(raw)
    return raw


class OwnedRLock:
    """L1 reentrante, com consulta de posse local à thread, sem API privada."""

    def __init__(self, validate: Callable[[], None] | None = None):
        stage_lock = threading.RLock()
        self._lock = stage_lock
        self._local = threading.local()
        self._validate = validate

    # A trava observada e a exposta pelo Storage representam a mesma L1.
    def __eq__(self, other):
        return self is other or self._lock is other

    def __hash__(self):
        return hash(self._lock)

    def held_by_me(self) -> bool:
        return getattr(self._local, "depth", 0) > 0

    def acquire(self, blocking=True, timeout=-1) -> bool:
        if not self._lock.acquire(blocking, timeout):
            return False
        self._local.depth = getattr(self._local, "depth", 0) + 1
        try:
            if self._validate is not None:
                self._validate()
        except BaseException:
            self.release()
            raise
        return True

    def release(self) -> None:
        self._lock.release()
        self._local.depth -= 1

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


class _StorageKernel(Kernel):
    """L1 serializa o disco da raiz. G só protege portões e recibos em memória."""

    recovery_required = False
    registered = None
    recovering = False

    @cached_property
    def registry(self):
        return LifecycleRegistry(self.storage.projects_dir, index_revision=self._index_revision)

    def _index_revision(self, *, refresh=False):
        """Sob L1, vincula a retomada aos bytes validados antes da falha."""
        if refresh:
            try:
                index = self.storage._read_index()
            except StorageError as error:
                raise RegistryError("índice ilegível durante a retomada") from error
            if not isinstance(index, _Index):
                return None
            ids = [p["id"] for p in index["projects"]]
            if not all(ids) or len(set(ids)) != len(ids):
                raise RegistryError("identidade de projeto inválida ou repetida")
        return self.storage._root_state.index_sha

    @contextmanager
    def _admission(self, pid, token):
        # Recusar uma transição já visível mesmo se um escritor ainda detiver L1.
        with self.G:
            self._check_accepting()
            gate = self._gates.get(pid)
            if self.recovering or (gate and gate.state in ("closing", "committing")):
                raise KernelError("transition_in_progress")
        # A primeira admissão pode preceder o primeiro registro durável. L1
        # protege a descoberta e G torna a decisão e a reserva indivisíveis.
        with self.stage_lock:
            self.storage._authorize_write(pid)
            self.current(pid)
            with super()._admission(pid, token) as gate:
                yield gate

    def _preflight(self, identity, request_id):
        if self.recovering:
            raise KernelError("transition_in_progress")
        return super()._preflight(identity, request_id)

    def check_quiescent(self):
        """Com G ou, antes do primeiro portão, sob L1 na primeira escrita."""
        if self.recovering or any(g.state in ("closing", "committing") for g in self._gates.values()):
            raise KernelError("transition_in_progress")

    @contextmanager
    def recovery(self, *, first_write=False):
        """Reservar a raiz sem manter G durante leitura, cópia ou replace."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("recuperação sem L1")
        # L1 serializa as reservas e a publicação do primeiro portão. Até lá
        # não há transição nem drenagem que possa concorrer com a descoberta.
        with self.G if self._gates or not first_write else nullcontext():
            self.check_quiescent()
            self.recovering = True
        try:
            yield
        finally:
            # A reconciliação pode ter publicado portões sob G durante o yield.
            notify = bool(self._gates) or not first_write
            with self.G if notify else nullcontext():
                self.recovering = False
                if notify:
                    self.G.notify_all()

    def reconcile(self, store, *, initialize=False, restored=False):
        """Repor portões e replay apenas do confirmado, inclusive após P1 incompleto."""
        from .runtime_owner import Lifecycle

        if not self.stage_lock.held_by_me() or not self.recovering:
            raise AssertionError("reconciliação sem L1")
        root = store._root_state
        lineages = dict(root.initial_lineages)
        lineages.update((pid, gate.lineage) for pid, gate in self._gates.items())
        self.recovery_required = True
        try:
            data = self.registry.attach(_IndexProjection(store), claim_ns=root.claim_ns,
                                        initial_lineages=lineages, initialize=initialize, restored=restored,
                                        initial_timeout=Lifecycle._initial_timeout())
            data = store._recover_deletes(data)
        except RegistryWriteError as exc:
            raise ProjectTransitionError("recovery_required", None) from exc
        except RegistryError as exc:
            raise StorageError(str(exc)) from exc
        if data is not None:
            with self.G:
                self._replay.clear()
                for pid, project in data["projects"].items():
                    gate = self._gates.get(pid)
                    if gate is None:
                        gate = self._gates[pid] = _Gate(project["state"], project["lineage"], project["epoch"])
                    elif gate.state != "deleted":
                        gate.state = project["state"]
                        gate.lineage, gate.epoch = project["lineage"], project["epoch"]
                    root.initial_lineages.pop(pid, None)
                    gate.requests.clear()
                    for record in data["replay"].get(pid, ()):
                        self._remember(gate, record)
        self.registered = data is not None
        self.recovery_required = False
        return data

    def attach(self):
        from .runtime_owner import Lifecycle

        with self.stage_lock:
            self._lifecycle = Lifecycle(self.storage)
            with self.recovery():
                self.storage._root_state.claim_ns = time.time_ns()
                data = self.reconcile(self.storage)
                if data is None:
                    self._lifecycle.attach()
                else:
                    self._lifecycle.projects = data["projects"]
            self.storage._root_state.renew_nonce()
            with self.G:
                self.accepting = True

    def check_preparation(self, pid):
        with self.stage_lock:
            self.storage._authorize_write(pid)
            if self.registered:
                self._lifecycle.projects = {pid: self.current(pid)}
            self._lifecycle.check_preparation(pid)

    def transition(self, pid, action, token, request_id, cancel_inflight=False, deadline_total=5, *, confirm=False):
        # Com um adaptador de atividades, o kernel coordena sondas e cancelamento.
        # Na fachada local a sonda real e o commit pertencem à mesma posse de L1.
        # Um lease impede a transição, inclusive sem registro durável anterior.
        if self.activity is not None:
            return super().transition(pid, action, token, request_id, cancel_inflight, deadline_total)
        if self.stage_lock.held_by_me():
            raise KernelError("transition_under_stage_lock", 500)
        with self.G:
            self._check_accepting()
        if not token or not request_id:
            raise KernelError("precondition_required", 428)
        if deadline_total <= 0:
            raise KernelError("transition_timeout")
        return self.storage.transition(pid, action, confirm=confirm, token=token, request_id=request_id,
                                       deadline_total=deadline_total)

    @contextmanager
    def transition_lock(self, pid, deadline_total):
        """Drenar antes de passar L1 à fachada que inclui a sonda e o commit."""
        deadline = time.monotonic() + deadline_total
        with self.G:
            self._check_accepting()
            gate = self._gates.get(pid)
            if self.recovering or (gate and gate.state in ("closing", "committing")):
                raise KernelError("transition_in_progress")
            if gate and gate.leases:
                raise KernelError("inflight")
            drain = gate and gate.state == "open" and gate.inflight
            if drain:
                if self.stage_lock.held_by_me():
                    raise KernelError("inflight")
                owner = object()
                gate.state, gate.transition_id = "closing", owner
        if not drain:
            with self._stage(deadline):
                yield
            return

        def restore():
            with self.G:
                if gate.transition_id is owner:
                    gate.state, gate.transition_id = "open", None
                    self.G.notify_all()

        try:
            self._drain(gate, deadline)
            self.hook("after_drain_before_commit")
            with self._stage(deadline):
                # L1 impede novas admissões até a publicação. A primeira
                # transição pode agora inicializar o registro em repouso.
                restore()
                yield
        finally:
            restore()

    def commit_locked(self, store, pid, action, token, request_id):
        """A fachada local já detém L1 desde a sonda da engine. Sem drenagem."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("transição sem L1")
        with self.G:
            if self._pending:
                raise KernelError("transition_in_progress")
            identity = (pid, action, token)
            replay = self._preflight(identity, request_id)
            if replay is not None:
                return replay
            gate = self._gate(pid)
            if gate.leases or gate.inflight:
                raise KernelError("inflight")
            previous = gate.state
            self._pending[request_id] = identity
            gate.state = "committing"
        try:
            return self._commit(gate, pid, action, token, request_id, store=store)
        finally:
            with self.G:
                del self._pending[request_id]
                if gate.state == "committing":
                    gate.state = previous
                    self.G.notify_all()

    def unclean_shutdown(self):
        # O prazo já venceu. Se o escritor travou em L1, o marcador de
        # emergência ainda precisa validar a raiz sem esperar por ele.
        if not self.stage_lock.acquire(blocking=False):
            self.storage._check_root()
            return self._lifecycle.unclean_shutdown()
        try:
            self._lifecycle.unclean_shutdown()
        finally:
            self.stage_lock.release()

    def publish(self, pid, state):
        """Publica sob L1 sem substituir um portão já observado."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("publicação sem L1")
        with self.G:
            gate = self._gates.get(pid)
            if gate is None:
                lineages = self.storage._root_state.initial_lineages
                self._gates[pid] = _Gate(state, lineages[pid], 0)
                del lineages[pid]
            elif gate.state != state:
                gate.state = state
                gate.epoch += 1

    def current(self, pid):
        # Mesmo um portão em memória pertence à raiz validada sob L1.
        with self.stage_lock:
            with self.G:
                if pid in self._gates:
                    return self._gates[pid].current()
            entry = self.storage.get_entry(pid)
            if entry is not None:
                self.publish(pid, _entry_state(entry))
            return super().current(pid)


def _entry_state(entry):
    return "archived" if entry.get("archived") or entry.get("status") == "arquivado" else "open"


class RootState:
    def __init__(self, store):
        self.stage_lock = store.stage_lock
        self.claim_ns = time.time_ns()
        self.nonce = uuid.uuid4().hex
        self.index_sha = None
        # Ler o índice pode reservar a linhagem, mas só o kernel publica
        # o estado. Materializar o primeiro portão conserva o token observado.
        self.initial_lineages = defaultdict(lambda: uuid.uuid4().hex)
        self.pending_deletes = set()
        self.delete_blocked = set()
        # Caminhos já obtidos por escritores podem sobreviver à remoção do índice.
        self.deleted_folders = {}
        # Storage avulso também atende a API. O dono fecha as admissões no
        # encerramento e só as reabre após um novo attach bem-sucedido.
        self.kernel = _StorageKernel(store, activity=None)
        self.kernel.accepting = True

    def renew_nonce(self):
        if not self.stage_lock.held_by_me():
            raise AssertionError("troca de nonce sem L1")
        self.nonce = uuid.uuid4().hex

    def track_index(self, content, *, committed=False, restored=False):
        if not self.stage_lock.held_by_me():
            raise AssertionError("observação do índice sem L1")
        digest = hashlib.sha256(content.encode("utf-8")).digest()
        if restored or (not committed and self.index_sha is not None and self.index_sha != digest):
            self.renew_nonce()
        if restored:
            # Mesmo se o gancho pós-replace falhar, a raiz exige reconciliação.
            self.kernel.recovery_required = True
        self.index_sha = digest

    def entry_view(self, entry):
        if not self.stage_lock.held_by_me():
            raise AssertionError("revisão sem L1")
        view = _ProjectEntry(entry)
        pid = entry["id"]
        # Inserção, linhagem e época só mudam sob L1. Não consultamos o
        # estado transitório (closing), que pode mudar sob G sem L1.
        gate = self.kernel._gates.get(pid)
        token = gate.token if gate else f"{self.initial_lineages[pid]}.0"
        view.revision_context = (token, self.nonce)
        return view


class _IndexProjection:
    """P2 do registro sob L1. O kernel publica o resultado ao concluir o commit."""

    def __init__(self, store):
        self._store = store
        self.list_projects = store.list_projects

    def update_entry(self, project_id, **fields):
        if fields not in _PROJECTIONS.values():
            raise RegistryError("projeção inválida")
        return self._store._update_entry(project_id, fields)

    def evidence(self, stones, *, only=None, moved=False, manual=False):
        """Identidades observadas sob L1. Nunca abrir conteúdo ou seguir uma quarentena."""
        store = self._store
        root = store.projects_dir
        entries = store._read_index()["projects"]
        paths = [root / e["folder"] for e in entries]
        reserved = [Path(s[k]) for s in stones.values() for k in ("original", "staged")]
        witnesses = {}
        for entry, folder in zip(entries, paths):
            pid = entry["id"]
            if (only and pid != only) or pid in stones or _state(entry) not in _PROJECTIONS:
                continue
            try:
                if root.is_relative_to(folder) or any(".pending-delete-" in part.casefold() for part in folder.parts):
                    continue
                if not manual and (not entry.get("created") or not entry.get("updated")
                                   or datetime.fromisoformat(entry["updated"]) < datetime.fromisoformat(entry["created"])):
                    continue
                info = project_folders.directory(store._project_folder(entry))
                if info is None or (reserved and project_folders.overlaps(folder, reserved)):
                    continue
                stable = {"project_type": "game", **entry}
                for key in ("archived", "status", "updated"):
                    stable.pop(key)
                witnesses[pid] = {"disk": [info.st_dev, info.st_ino],
                                  "fields": project_revision(stable), "internal": folder.parent == root}
            except (StorageError, ValueError, TypeError, OSError):
                continue  # Falta de prova não permite aceitar uma diferença.
        if only and only in witnesses:
            folder = next(path for path, e in zip(paths, entries) if e["id"] == only)
            siblings = project_folders.ordinary_children(root) if folder.parent == root else set()
            others = (path for path, e in zip(paths, entries) if e["id"] != only
                      and (e["folder"] not in siblings or path == folder))
            if project_folders.overlaps(folder, others):
                witnesses.clear()
        elif witnesses:
            physical = [project_folders.canonical(path) for path in paths]
            parents = {parent for path in physical for parent in path.parents}
            seen = {}
            for path, entry in zip(physical, entries):
                pid = entry["id"]
                if path in seen:
                    witnesses.pop(seen[path], None)
                    witnesses.pop(pid, None)
                seen[path] = pid
            for path, pid in seen.items():
                if path in parents or any(p in seen for p in path.parents):
                    witnesses.pop(pid, None)
        evidence = {"root": list(store._root_key[2:]), "index": (store._root_state.index_sha or bytes(32)).hex(),
                    "entries": witnesses}
        if moved:
            # A versão antiga grava CRLF e deixa o índice imediatamente anterior no .bak.
            backup = store._backup_path(store._index_path)
            try:
                before = store._read_json(backup).original
                evidence["previous"] = hashlib.sha256(before.replace("\r\n", "\n").encode()).hexdigest()
            except StorageError:
                pass
        return evidence


def _root_key(path: Path):
    info = path.stat()
    return (os.getpid(), os.path.normcase(os.path.realpath(path)), info.st_dev, info.st_ino)


def _validate_root(path: Path, key) -> None:
    try:
        if _root_key(path) == key:
            return
    except OSError:
        pass
    raise StorageError("storage_root_changed")


def _under_stage_lock(operation):
    """Mantém L1 durante leituras que também acessam arquivos fora do índice."""
    @wraps(operation)
    def locked(self, *args, **kwargs):
        with self.stage_lock:
            return operation(self, *args, **kwargs)
    return locked


class Storage:
    def __init__(self, projects_dir: Optional[Path] = None, *, create=True):
        self._projects_dir = (projects_dir or default_projects_dir()).resolve()
        if create:
            self._projects_dir.mkdir(parents=True, exist_ok=True)
        elif not self._projects_dir.is_dir():
            raise StorageError("armazenamento do Studio indisponível")
        # A identidade física distingue uma pasta recriada no mesmo caminho.
        key = self._root_key = _root_key(self._projects_dir)
        with _LOCK_GUARD:
            state = _ROOT_STATES.get(key)
            if state is None:
                self.stage_lock = OwnedRLock(self._check_root)
                state = RootState(self)
                _ROOT_STATES[key] = state
            self._root_state = state
            self.stage_lock = state.stage_lock
            self.kernel = state.kernel
        self.set_write_hook(None)

    def _check_root(self) -> None:
        _validate_root(self._projects_dir, self._root_key)

    @property
    def projects_dir(self) -> Path:
        """Revalida cada acesso, inclusive em leitores que não adquirem L1."""
        self._check_root()
        return self._projects_dir

    @property
    def _index_path(self) -> Path:
        return self.projects_dir / INDEX_FILE

    def _authorize_write(self, pid):
        """L1 cobre a decisão e a escrita. Fechar admissões não revoga o escritor."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("autorização sem L1")
        root = self._root_state
        if self.kernel.recovery_required or pid in root.pending_deletes:
            raise ProjectTransitionError("recovery_required", pid)
        if self.kernel.registered is None:
            with self.kernel.recovery(first_write=True):
                self.kernel.reconcile(self)
        if pid is None:
            return  # criação ainda não tem portão de projeto
        if pid in root.delete_blocked:
            raise ProjectTransitionError("delete_blocked", pid)
        with self.kernel.G:
            gate = self.kernel._gates.get(pid)
            if gate is not None and gate.state in ("deleted", "diverged"):
                raise ProjectTransitionError(gate.state, pid)

    def _authorize_path(self, path):
        # Também há escritores que recebem somente o caminho, sem o id.
        root = self.projects_dir
        if path.parent == root:
            return
        self._authorize_write(None)
        target = Path(os.path.abspath(path))
        for folder, pid in self._root_state.deleted_folders.items():
            if target.is_relative_to(folder):
                self._authorize_write(pid)
        # Num índice legado aninhado, o filho não herda o bloqueio do ancestral.
        parents = set(target.parents) | {target}
        siblings = {p.name.lower() for p in parents if p.parent == root}
        matches = []
        for entry in self._read_index()["projects"]:
            folder = entry["folder"]
            # Um nome simples só alcança um filho direto. Caminhos absolutos,
            # normalizações especiais e aliases mantêm a comparação completa.
            if folder.lower() not in siblings and re.fullmatch("[a-zA-Z0-9_-]+", folder):
                continue
            if root / folder in parents:
                matches.append(entry)
        if matches:
            closest = max(matches, key=lambda entry: len((root / entry["folder"]).parts))
            self._authorize_write(closest["id"])

    def set_write_hook(self, hook: Callable[[Path, bool], None] | None) -> None:
        """Configure antes do uso. False permite vetar a escrita, True confirma a troca."""
        def observe(path, committed):
            if hook is not None:
                hook(path, committed)
            if not committed:
                # O gancho pode ter reentrado em L1 e concluído uma exclusão.
                self._authorize_path(path)

        # Manter a chamada estática dos escritores sem instância e isolar cada raiz.
        self._atomic_write = partial(Storage._atomic_write, hook=observe, stage_lock=self.stage_lock,
                                     validate=self._check_root)

    # ---- índice de projetos ----
    def _read_index(self) -> Dict[str, Any]:
        # No Windows, a leitura pode colidir com a troca atômica do índice.
        with self.stage_lock:
            path = self._index_path
            if path.is_symlink():
                raise StorageError("link simbólico não permitido em lia_index.json")
            if not path.exists():
                if self._backup_path(path).exists():
                    raise StorageError("índice ausente com backup disponível; recupere antes de continuar")
                if any(folder.is_dir() and any((folder / name).exists()
                       for name in ("PROJECT_BRIEF.md", "GDD.md", "modules.json"))
                       for folder in self.projects_dir.iterdir()):
                    raise StorageError("índice ausente mas há pastas de projeto; revise os dados antes de continuar")
                return {"version": INDEX_VERSION, "projects": []}
            index = self._read_json(path)
            self._root_state.track_index(index.original)
            return index

    def _write_index(self, data: Dict[str, Any]) -> None:
        data["version"] = INDEX_VERSION
        self._write_json(self._index_path, data)

    @_under_stage_lock
    def list_projects(self) -> List[Dict[str, Any]]:
        idx = self._read_index()
        # preserva ordem por atualização desc
        # Projeção de leitura para v1 e v2 anteriores aos tipos. Não migrar o índice.
        items = [self._root_state.entry_view({"project_type": "game", **p}) for p in idx["projects"]]
        items.sort(key=lambda p: p.get("updated", ""), reverse=True)
        return items

    @_under_stage_lock
    def get_entry(self, project_id: str) -> Optional[Dict[str, Any]]:
        for p in self._read_index()["projects"]:
            if p["id"] == project_id:
                return self._root_state.entry_view({"project_type": "game", **p})
        return None

    @_under_stage_lock
    def _project_folder(self, entry: Dict[str, Any]) -> Path:
        folder = entry["folder"]
        candidate = Path(folder)
        if (".." in candidate.parts or
            (not candidate.is_absolute() and (not folder or folder in (".", "..")
                                             or folder != candidate.name or "\\" in folder))):
            raise StorageError("pasta do projeto inválida no índice")
        path = self.projects_dir / candidate
        # Também evita confundir duas pastas internas quando o índice foi editado.
        if entry.get("location") != str(path):
            raise StorageError("pasta do projeto diverge do local no índice")
        if any(part.is_symlink() for part in (path, *path.parents)):
            raise StorageError("pasta do projeto ou caminho pai é um link simbólico; revise o índice e a pasta")
        return path

    @_under_stage_lock
    def project_path(self, project_id: str) -> Path:
        entry = self.get_entry(project_id)
        if not entry:
            raise StorageError(f"projeto não encontrado: {project_id}")
        return self._project_folder(entry)

    # ---- criação / atualização / exclusão ----
    def create_project(self, name: str, location: Optional[str] = None,
                       start_route: str = "guided", *, project_type: str = "game",
                       source: dict | None = None) -> Dict[str, Any]:
        from .start_routes import validate_route
        validate_project_type(project_type)
        validate_route(start_route)  # antes de criar diretório ou alterar índice
        if not isinstance(name, str) or not name.strip():
            raise StorageError("nome do projeto é obrigatório")
        with self.stage_lock:
            self._authorize_write(None)
            idx = self._read_index()  # falhar antes de criar qualquer pasta se o índice estiver danificado
            root = self.projects_dir
            base_dir = Path(location).expanduser().resolve() if location else root
            pid = uuid.uuid4().hex[:12]
            reserved = self.kernel._gates.keys() | {p["id"] for p in idx["projects"]}
            while pid in reserved:
                pid = uuid.uuid4().hex[:12]
            folder = f"{_slug(name)}-{pid[:6]}"
            proj_dir = base_dir / folder
            while proj_dir.exists() or proj_dir in self._root_state.deleted_folders:
                folder = f"{_slug(name)}-{uuid.uuid4().hex[:6]}"
                proj_dir = base_dir / folder
            # Só o caso plano e interno tem irmãos disjuntos por construção.
            # Aliases, ausências, subpastas, vínculos e quarentenas seguem o caminho completo.
            siblings = project_folders.ordinary_children(root) if base_dir == root else set()
            reserved_folders = [root / p["folder"] for p in idx["projects"]
                                if p["folder"] not in siblings or p["folder"] == folder]
            reserved_folders.extend(self._root_state.deleted_folders)
            if (project_folders.overlaps(proj_dir, reserved_folders)
                    or project_folders.inside_worktree(proj_dir)
                    or self.projects_dir.is_relative_to(proj_dir)):
                raise StorageError("a pasta se sobrepõe a um projeto ou worktree")
            proj_dir.mkdir(parents=True)
            entry = {
                "id": pid, "name": name.strip(), "project_type": project_type,
                "folder": folder if base_dir == self.projects_dir else str(proj_dir),
                "location": str(proj_dir), "status": "ativo", "archived": False,
                "created": _now(), "updated": _now(),
                "phase": "bootstrap",  # atividade da alpha; não é o estágio do jogo
                "start_route": start_route,  # rota inicial, não é um segundo estágio
                "stage": "preparation", "stage_history": [],
                "next_step": ("Completar a Etapa 0 (preparação do jogo)." if project_type == "game"
                              else "Definir o objetivo e o escopo na Etapa 0."),
            }
            if source is not None:
                entry["source"] = source
            idx["projects"].append(entry)
            try:
                self._write_index(idx)
                if self.kernel.registered:
                    self.kernel.recovery_required = True
                    self.kernel.registry.register(pid, self._root_state.initial_lineages[pid],
                                                  index=_IndexProjection(self))
                    self.kernel.publish(pid, "open")
                    self.kernel.recovery_required = False
            except RegistryWriteError as exc:
                # A entrada já foi publicada no índice. Preservar pasta e ID.
                raise ProjectTransitionError("recovery_required", pid) from exc
            except Exception:
                # O diretório acaba de ser criado. Só remover se o índice
                # legível NÃO o referenciar e ele continuar vazio; nunca apagar
                # dados de outro processo nem pasta possivelmente registrada.
                try:
                    indexed = any(p["id"] == pid for p in self._read_index()["projects"])
                    if not indexed:
                        proj_dir.rmdir()
                except (StorageError, OSError):
                    pass  # estado incerto: preservar a pasta para revisão manual
                raise
            return self._root_state.entry_view(entry)

    def bind_project_source(self, project_id: str, source: dict) -> Dict[str, Any]:
        with self.kernel.admit(project_id, "mutation"), self.stage_lock:
            self._authorize_write(project_id)
            # Um lease pode estar usando a origem anterior. Sob L1 nenhum
            # outro lease entra entre esta conferência e a troca do índice.
            with self.kernel.G:
                if self.kernel._gate(project_id).leases:
                    raise KernelError("inflight")
            idx = self._read_index()
            for entry in idx["projects"]:
                if entry["id"] == project_id:
                    if entry.get("source") and entry["source"] != source:
                        raise StorageError("o projeto já tem um vínculo de origem")
                    entry["source"] = source
                    self._write_index(idx)
                    return self._root_state.entry_view(entry)
            raise StorageError(f"projeto não encontrado: {project_id}")

    def save_general(self, project_id: str, name: str, description: str, revision: str) -> dict:
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or
                any(ord(c) < 32 for c in name)):
            raise StorageError("informe um nome de até 120 caracteres em uma linha")
        _validate_description(description)
        if (not isinstance(revision, str) or len(revision) != 64 or
                any(c not in "0123456789abcdef" for c in revision)):
            raise StorageError("revisão do projeto inválida")
        with self.stage_lock:
            self._authorize_write(project_id)
            index = self._read_index()
            matches = [p for p in index["projects"] if p["id"] == project_id]
            if len(matches) != 1:
                raise StorageError("projeto ausente ou duplicado no índice")
            entry = matches[0]
            if revision != project_revision(self._root_state.entry_view(entry)):
                raise _project_conflict()
            if (entry.get("name"), entry.get("description", "")) != (name.strip(), description):
                entry.update(name=name.strip(), description=description,
                             updated=monotonic_updated(entry.get("updated"), _now()))
                index["version"] = INDEX_VERSION
                self._write_json(self._index_path, index, expected=index.original)
            return self._root_state.entry_view({"project_type": "game", **entry})

    def update_entry(self, project_id: str, **fields) -> Dict[str, Any]:
        with self.stage_lock:
            self._authorize_write(project_id)
            if "archived" in fields or "status" in fields:
                if fields == _PROJECTIONS["archived"]:
                    return self.archive_project(project_id)
                if fields == _PROJECTIONS["open"]:
                    return self.reopen_project(project_id)
                raise StorageError("alteração de ciclo de vida inválida")
            return self._root_state.entry_view(self._update_entry(project_id, fields))

    def _update_entry(self, project_id, fields):
        if not self.stage_lock.held_by_me():
            raise AssertionError("alteração do índice sem L1")
        idx = self._read_index()
        for p in idx["projects"]:
            if p["id"] == project_id:
                for k, v in fields.items():
                    if k in ("name", "status", "archived", "phase", "next_step"):
                        p[k] = v
                p["updated"] = monotonic_updated(p.get("updated"), _now())
                self._write_index(idx)
                return p
        raise StorageError(f"projeto não encontrado: {project_id}")

    def _commit_projection(self, registry, pid, action, token, request_id):
        """Caminho interno do commit já admitido pelo kernel."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("commit sem L1")
        return registry.transition(_IndexProjection(self), pid, action, token, request_id)

    def commit(self, pid, action, token, request_id):
        """Adaptador da C3b. Uma falha pode deixar P1 durável, mesmo antes de P2."""
        if not self.stage_lock.held_by_me():
            raise AssertionError("persistência sem L1")
        k = self.kernel
        with k.G:
            if k._gate(pid).state != "committing" or k._pending.get(request_id) != (pid, action, token):
                raise KernelError("transition_in_progress")
        try:
            if action == "delete":
                return self._commit_delete(pid, token, request_id)
            return self._commit_projection(k.registry, pid, action, token, request_id)
        except _DeleteRefused:
            raise
        except Exception as exc:
            k.recovery_required = True
            if isinstance(exc, (_DeletePending, RegistryWriteError)):
                raise
            # Até um KernelError de gancho após P1 tem desfecho desconhecido.
            raise StorageError("falha ao persistir a transição") from exc

    def record_stage_transition(self, project_id: str, expected: str, target: str,
                                note: str, next_step: str) -> None:
        """Persiste a decisão no índice, fonte de verdade dos estágios.

        Chamado pelo serviço de gates sob `stage_lock`; recusa estado desatualizado.
        """
        with self.stage_lock:
            self._authorize_write(project_id)
            idx = self._read_index()
            for entry in idx["projects"]:
                if entry["id"] == project_id:
                    if entry.get("stage", "preparation") != expected:
                        raise StorageError("estágio mudou; reavalie o gate")
                    entry.setdefault("stage_history", []).append({
                        "from": expected, "to": target, "approved_by": "Dev (ação local)",
                        "note": note, "at": _now(),
                    })
                    entry["stage"] = target
                    entry["next_step"] = next_step
                    entry["updated"] = monotonic_updated(entry.get("updated"), _now())
                    self._write_index(idx)
                    return
            raise StorageError("projeto não encontrado")

    def transition(self, pid: str, action: str, *, confirm: bool = False, token=None, request_id=None,
                   deadline_total=5):
        """Mantém o contrato HTTP da C3c. O aceite do índice é interno e exige CAS."""
        from . import editor_runs, godot_runs, unreal_adapter

        if action == "accept-index":
            return self.accept_index(pid, token, request_id)
        if action == "reopen":
            return self.reopen_project(pid, token=token, request_id=request_id)
        if action not in ("archive", "delete"):
            raise StorageError("ação de projeto inválida")
        # A sonda e a gravação continuam sob a mesma L1. A engine ativa
        # tem precedência até sobre a falta de confirmação da exclusão.
        with self.kernel.transition_lock(pid, deadline_total):
            if (godot_runs.has_active(self, pid) or editor_runs.has_active(self, pid)
                    or unreal_adapter.has_active(self, pid)):
                verb = "arquivar" if action == "archive" else "excluir"
                raise StorageError(f"encerre a engine antes de {verb} este projeto")
            if action == "archive":
                return self.archive_project(pid, token=token, request_id=request_id)
            return self.delete_project(pid, confirm=confirm, token=token, request_id=request_id)

    def _transition(self, pid, action, token, request_id):
        with self.stage_lock:
            k = self.kernel
            if k.recovery_required:
                raise ProjectTransitionError("recovery_required", pid)
            legacy = action != "accept-index" and token is None and request_id is None
            if not legacy and not all(isinstance(v, str) and v for v in (token, request_id)):
                raise KernelError("precondition_required", 428)
            if not k.registered:
                with k.G:
                    gate = k._gates.get(pid)
                    if gate and (gate.inflight or gate.leases):
                        raise KernelError("inflight")
                with k.recovery():
                    k.reconcile(self, initialize=True)
            if action != "accept-index":
                self._authorize_write(pid)
            if legacy:
                current = k.current(pid)
                token, request_id = current["token"], uuid.uuid4().hex
                target = {"archive": "archived", "reopen": "open"}.get(action)
                if current["state"] == target:
                    return self.get_entry(pid)
            if action == "accept-index":
                if pid in self._root_state.pending_deletes or pid in self._root_state.delete_blocked:
                    raise ProjectTransitionError("delete_blocked", pid)
                entry = self.get_entry(pid)
                if entry is None or _state(entry) not in _PROJECTIONS:
                    raise ProjectTransitionError("diverged", pid)
            try:
                outcome = k.commit_locked(self, pid, action, token, request_id)
            except KernelError as exc:
                # O kernel já fechou o portão incerto e liberou a reserva.
                if isinstance(exc.__cause__, RegistryWriteError):
                    raise ProjectTransitionError("recovery_required", pid) from exc
                raise
            if legacy and action == "delete":
                return True
            return self.get_entry(pid) if legacy else outcome

    def archive_project(self, project_id: str, *, token=None, request_id=None) -> Dict[str, Any]:
        return self._transition(project_id, "archive", token, request_id)

    def reopen_project(self, project_id: str, *, token=None, request_id=None) -> Dict[str, Any]:
        return self._transition(project_id, "reopen", token, request_id)

    def accept_index(self, project_id: str, token: str, request_id: str) -> dict:
        return self._transition(project_id, "accept-index", token, request_id)

    @_under_stage_lock
    def lifecycle_issues(self, *, legacy_index_evidence=None):
        """Diagnóstico sem attach, sem retomar exclusões e sem expor caminhos ou tokens."""
        issues = []
        kernel = self.kernel
        facts = kernel.registry._facts()
        data = facts.registry.data or {}
        projects = data.get("projects", {})
        if legacy_index_evidence is not None:
            for event in data.get("recovery_log", []):
                if (isinstance(event, dict) and event.get("action") == "legacy-index"
                        and event.get("evidence") in ("same-directory", "restored-pair")
                        and isinstance(event.get("pid"), str) and event["pid"] in projects
                        and type(event.get("seq")) is int and 0 <= event["seq"] <= data["seq"]
                        and event.get("prior") in ("open", "archived") and event.get("target") in ("open", "archived")):
                    legacy_index_evidence.append(dict(project_id=event["pid"], seq=event["seq"],
                                                      prior=event["prior"], target=event["target"],
                                                      evidence=event["evidence"], origin="unknown"))
        index = self.list_projects()
        entries = {e["id"]: e for e in index}
        if kernel.recovery_required:
            issues.append(dict(name="Ciclo de vida", project_id=None, code="recovery_required",
                               message=RECOVERY_ACTION))
        evidence = None
        for pid, project in projects.items():
            if project["state"] != "diverged":
                continue
            issue = dict(name="Ciclo de vida", project_id=pid, code="diverged",
                         message="Estado divergente (diverged). Confira o índice e a pasta antes de continuar.")
            entry = entries.get(pid)
            if (entry and len(index) == len(entries) and _state(entry) in _PROJECTIONS and not kernel.recovery_required
                    and pid not in facts.terminal and pid not in self._root_state.delete_blocked
                    and pid not in self._root_state.pending_deletes and facts.registry.version == facts.reference.version):
                if evidence is None:
                    evidence = _IndexProjection(self).evidence(facts.tombstones, manual=True)
                if pid in evidence["entries"]:
                    issue.update(target=_state(entry), revision=accept_revision(pid, evidence, facts.registry.version.sha))
            issues.append(issue)
        staged = set()
        for pid in data.get("quarantined", ()):
            issues.append(dict(name="Quarentena", project_id=pid, code="quarantine", phase="blocked",
                               message="Falta o registro da exclusão. Restaure a raiz e a referência em conjunto."))
        for pid, stone in facts.tombstones.items():
            if stone["phase"] != "done":
                staged.add(Path(stone["staged"]))
                issues.append(dict(name="Quarentena", project_id=pid, code="quarantine", phase=stone["phase"],
                                   message=f"Exclusão em quarentena ({stone['phase']}). "
                                           "Feche arquivos em uso e reabra o Studio. Bloqueios exigem revisão."))
        for path in self.projects_dir.iterdir():
            if path not in staged and re.fullmatch(r"\..+\.pending-delete-[a-f0-9]{8}", path.name):
                issues.append(dict(name="Quarentena", project_id=None, code="quarantine", phase="untracked",
                                   message="Quarentena sem registro ativo. Preserve a pasta para revisão."))
        return issues

    def recover_index_state(self, pid, revision, *, confirm):
        """A revisão exibida também identifica uma repetição após perda da resposta."""
        if confirm is not True or not isinstance(pid, str) or not pid:
            raise StorageError("confirme explicitamente o projeto a recuperar")
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise KernelError("precondition_required", 428)
        request_id = "accept-index-" + revision
        with self.kernel.transition_lock(pid, 5):
            if self.kernel.recovery_required:
                raise ProjectTransitionError("recovery_required", pid)
            with self.kernel.G:
                receipt = self.kernel._replay.get(request_id)
            if receipt:
                source = receipt["from_token"]
            else:
                if not any(i["project_id"] == pid and i.get("revision") == revision for i in self.lifecycle_issues()):
                    raise KernelError("lifecycle_stale")
                source = self.kernel.current(pid)["token"]
            result = self.accept_index(pid, source, request_id)
            return {"project_id": pid, "state": result["current"]["state"], "replayed": result["replayed"]}

    def delete_project(self, project_id: str, confirm: bool = False, *, token=None, request_id=None) -> bool | dict:
        if confirm is not True:
            raise StorageError("exclusão requer confirmação explícita (confirm=true)")
        with self.stage_lock:
            self._authorize_write(None)
            with self.kernel.G:
                replay = isinstance(request_id, str) and request_id in self.kernel._replay
            if replay:
                return self.kernel.commit_locked(self, project_id, "delete", token, request_id)
            entries = self._read_index()["projects"]
            if project_id in project_folders.ancestors(entries, self.projects_dir):
                raise ProjectTransitionError("contains_project", project_id)
            self._authorize_write(project_id)
            try:
                return self._transition(project_id, "delete", token, request_id)
            except _DeleteRefused as exc:
                raise exc.__cause__ from None
            except KernelError as exc:
                # O kernel já fechou o portão como divergente. Em T4 é possível
                # explicar o efeito confirmado sem expor o caminho do arquivo.
                if isinstance(exc.__cause__, _DeletePending):
                    raise exc.__cause__ from None
                raise

    def _delete_action(self, stone):
        """Mesma decisão antes de cada troca e na retomada. Ausência não é erro de leitura."""
        pid = stone["pid"]
        root = self.projects_dir
        entries = self._read_index()["projects"]
        indexed = [p for p in entries if p["id"] == pid]
        try:
            original, staged = project_folders.quarantine_paths(stone, root, self.kernel.registry.reference)
            before = project_folders.directory(original)
            after = project_folders.directory(staged)
            if indexed and (len(indexed) != 1 or self._project_folder(indexed[0]) != original):
                return "blocked"
            for entry in entries:
                if entry["id"] != pid:
                    other = project_folders.canonical(root / entry["folder"])
                    if other.is_relative_to(original) or other.is_relative_to(staged):
                        return "blocked"
            info = after or before
            matches = info is not None and info.st_dev == stone["dev"] and info.st_ino == stone["ino"]
            if info is not None and not matches:
                return "blocked"
            if info is not None:
                tree = staged if after else original
                project_folders.check_tree(tree)
                # A varredura pode demorar. Conferir novamente o objeto imediatamente
                # antes de permitir a troca ou a remoção.
                verified = project_folders.directory(tree)
                if verified is None or not os.path.samestat(info, verified):
                    return "blocked"
            return decide_tombstone(stone["phase"], indexed=bool(indexed), original_exists=bool(before),
                                    staged_exists=bool(after), identity_matches=matches, safe_tree=True)
        except (ValueError, OSError, StorageError):
            return "blocked"

    def _retry_readonly(self, stone, operation, name, exc_info):
        error = exc_info[1]
        self._check_root()
        if (operation is not os.unlink or not isinstance(error, PermissionError)
                or not project_folders.readonly_in_quarantine(stone, Path(name))):
            raise error
        os.chmod(name, stat.S_IWRITE)
        operation(name)

    def _resume_delete(self, stone, *, rollback_only=False):
        registry = self.kernel.registry
        action = self._delete_action(stone)
        if rollback_only and action not in ("discard", "undo"):
            # O gancho do índice pode ter falhado *depois* da troca.
            return None
        if action == "undo":
            self._check_root()
            os.replace(stone["staged"], stone["original"])
            action = self._delete_action(stone)
        if action == "index_removed":
            data = registry.advance_delete(stone, action)
            stone = data["tombstones"][stone["pid"]]
            registry.hook("T3")
            action = self._delete_action(stone)
        if action == "remove":
            self._check_root()
            try:
                shutil.rmtree(Path(stone["staged"]), onerror=partial(self._retry_readonly, stone))
            except OSError as exc:
                raise _DeletePending("Projeto removido do índice. A limpeza da quarentena ficou pendente. "
                                     "Verifique as permissões e feche os arquivos antes de reabrir o Studio.") from exc
            registry.hook("T4")
            action = self._delete_action(stone)
        if action not in ("discard", "done"):
            action = "blocked"
        data = registry.advance_delete(stone, action)
        if action == "done":
            registry.hook("T5")
        return data

    def _commit_delete(self, pid, token, request_id):
        registry = self.kernel.registry
        root = self._root_state
        try:
            entry = self.get_entry(pid)
            if entry is None:
                raise StorageError("projeto ausente no índice")
            original = self._project_folder(entry)
            staged = original.with_name(f".{original.name}.pending-delete-{uuid.uuid4().hex[:8]}")
            info = project_folders.directory(original)
            if info is None:
                raise ProjectTransitionError("delete_blocked", pid)
            stone = dict(phase="staged", pid=pid, original=str(original), staged=str(staged),
                         dev=info.st_dev, ino=info.st_ino, from_token=token, request_id=request_id)
            if self._delete_action(stone) != "discard":
                raise ProjectTransitionError("delete_blocked", pid)
        except (OSError, ValueError):
            raise _DeleteRefused("delete_blocked") from ProjectTransitionError("delete_blocked", pid)
        except StorageError as exc:
            raise _DeleteRefused("delete_blocked") from exc
        root.pending_deletes.add(pid)
        root.deleted_folders.update({original: pid, staged: pid})
        registry.advance_delete(stone, "staged", indexed_state=_state(entry))
        registry.hook("T0")
        if self._delete_action(stone) != "discard":
            registry.advance_delete(stone, "blocked")
            raise StorageError("a pasta mudou antes de entrar em quarentena")
        try:
            self._check_root()
            os.replace(original, staged)
            registry.hook("T1")
            if self._delete_action(stone) != "undo":
                raise StorageError("a pasta em quarentena mudou")
            idx = self._read_index()
            idx["projects"] = [p for p in idx["projects"] if p["id"] != pid]
            self._write_index(idx)
        except Exception as exc:
            data = self._resume_delete(stone, rollback_only=True)
            if data is not None and pid not in data["tombstones"]:
                root.pending_deletes.remove(pid)
                del root.deleted_folders[original], root.deleted_folders[staged]
                raise _DeleteRefused("delete_rolled_back") from exc
            raise
        registry.hook("T2")
        data = self._resume_delete(stone)
        if pid not in data["deleted"]:
            raise StorageError("exclusão bloqueada para revisão manual")
        root.pending_deletes.remove(pid)
        return data["replay"][pid][-1]

    def _recover_deletes(self, data):
        """Sob L1 e reserva da raiz, antes de publicar qualquer portão."""
        root = self._root_state
        entries = self._read_index()["projects"]
        blocked = project_folders.ancestors(entries, self.projects_dir)
        folders = {folder: pid for folder, pid in root.deleted_folders.items()
                   if pid in self.kernel._gates and self.kernel._gates[pid].state == "deleted"}
        if data is not None:
            blocked.update(data.get("quarantined", ()))
            for pid, stone in data["tombstones"].items():
                if pid not in data["deleted"] and stone["phase"] in ("staged", "index_removed"):
                    try:
                        data = self._resume_delete(stone)
                    except (OSError, _DeletePending):
                        # Preservar a fase no disco para o próximo attach. Abaixo,
                        # reservar os dois caminhos mesmo se a remoção foi parcial.
                        blocked.add(pid)
                        logging.getLogger(__name__).warning(
                            "Exclusão pendente por falha de E/S. O Studio tentará retomá-la na próxima abertura.")
            for pid, stone in data["tombstones"].items():
                if stone["phase"] == "blocked":
                    blocked.add(pid)
                for key in ("original", "staged"):
                    folders[Path(stone[key])] = pid
        root.pending_deletes.clear()
        root.delete_blocked = blocked
        root.deleted_folders = folders
        return data

    # ---- documentos ----
    def read_doc(self, project_id: str, doc: str) -> str:
        self._check_doc(doc)
        with self.stage_lock:
            path = self.project_path(project_id) / doc
            if path.is_symlink():  # inclusive link quebrado
                raise StorageError(f"link simbólico não permitido em {doc}")
            if not path.exists():
                return ""
            if not path.is_file():
                raise StorageError(f"documento inválido: {doc} não é um arquivo")
            try:
                with path.open(encoding="utf-8", newline="" if doc == "JOURNAL.md" else None) as stream:
                    return stream.read()
            except (OSError, UnicodeError) as exc:
                raise StorageError(f"não foi possível ler {doc}; revise o arquivo") from exc

    def write_doc(self, project_id: str, doc: str, content: str) -> None:
        self._check_doc(doc)
        if not isinstance(content, str):
            raise StorageError("conteúdo do documento deve ser texto")
        with self.stage_lock:
            self._authorize_write(project_id)
            proj_dir = self.project_path(project_id)
            path = proj_dir / doc
            if path.is_symlink():
                raise StorageError(f"link simbólico não permitido em {doc}")
            if path.exists() and not path.is_file():
                raise StorageError(f"documento inválido: {doc} não é um arquivo")
            proj_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write(path, content)
            self._touch(project_id)

    @_under_stage_lock
    def list_docs(self, project_id: str) -> List[str]:
        proj_dir = self.project_path(project_id)
        if not proj_dir.exists():
            return []
        return sorted(p.name for p in proj_dir.glob("*.md") if p.is_file() and not p.is_symlink())

    # ---- dados estruturados ----
    _LIST_FILES = {"decisions.json", "modules.json", "qa.json", "evidence.json", "sessions.json", "attempt_events.json", "validation_sessions.json", "code_changes.json", "draft_jobs.json", "assets.json", "run_history.json", "godot_runs.json", "editor_runs.json", "unreal_runs.json", "agent_runs.json", "agent_chains.json"}

    @_under_stage_lock
    def read_structured(self, project_id: str, name: str) -> Any:
        if name not in STRUCTURED_FILES:
            raise StorageError(f"arquivo estruturado inválido: {name}")
        return self._read_structured_file(self.project_path(project_id) / name)

    @_under_stage_lock
    def conversation_snapshot(self, project_id):
        """Somente exibição. Toda transição, gravação e recuperação continua com validação integral."""
        path = self.project_path(project_id) / "conversation.json"
        if not path.exists():
            return self._read_structured_file(path), None
        original = self._json_text(path)
        return _decode_json(original, path.name, display_only=True), original

    @_under_stage_lock
    def migrate_conversation(self, project_id, history, original):
        self._authorize_write(project_id)
        self._write_json(self.project_path(project_id) / "conversation.json", history, expected=original)

    @_under_stage_lock
    def recover_conversation(self, project_id, revision):
        """Preserva a versão danificada fora do backup rotativo antes de trocar o arquivo ativo."""
        from . import conversation_runs as runs
        self._authorize_write(project_id)
        path = self.project_path(project_id) / runs.NAME
        history, original = self.conversation_snapshot(project_id)
        valid, recovery = runs.readable_rows(history, original)
        if not recovery or recovery["revision"] != revision:
            raise StorageError("O histórico mudou. Reabra a conversa e confira as mensagens.")
        content = json.dumps({"schema_version": SCHEMA_VERSION, "data": valid}, ensure_ascii=False, indent=2)
        _decode_json(content, runs.NAME)
        saved = path.with_name(f"{runs.NAME}.corrupt-{revision}")
        if saved.is_symlink() or self._backup_path(path).is_symlink():
            raise StorageError("Recuperação por link simbólico não permitida.")
        if not saved.exists():
            self._atomic_write(saved, original, newline="")
        if saved.read_bytes() != original.encode("utf-8"):
            raise StorageError("Não foi possível preservar o histórico original.")
        self._atomic_write(path, content, expected=original)
        return {"recovered": True, "preserved": saved.name}

    def iter_optional_structured(self, name: str):
        """Percorre um índice sob L1, ignorando arquivos indisponíveis por projeto."""
        if name not in STRUCTURED_FILES:
            raise StorageError(f"arquivo estruturado inválido: {name}")
        with self.stage_lock:
            try:
                entries = self._read_index()["projects"]
            except (StorageError, OSError):
                return
            seen = set()
            for entry in entries:
                if entry["id"] in seen:  # get_entry só considera a primeira ocorrência.
                    continue
                seen.add(entry["id"])
                try:
                    data = self._read_structured_file(self._project_folder(entry) / name)
                except (StorageError, OSError):
                    continue
                yield data

    def _read_structured_file(self, path: Path) -> Any:
        name = path.name
        if path.is_symlink():
            raise StorageError(f"link simbólico não permitido em {name}")
        if not path.exists():
            if self._backup_path(path).exists():
                raise StorageError(f"{name} ausente com backup disponível; recupere antes de continuar")
            return [] if name in self._LIST_FILES else {}
        return self._read_json(path)

    @_under_stage_lock
    def preflight_structured_write(self, project_id: str, name: str) -> None:
        """Confere corrupção/links/backup antes de outras escritas relacionadas.

        Somente pré-verificação: não reserva o disco nem cria transação multi-arquivo.
        """
        if name not in STRUCTURED_FILES:
            raise StorageError(f"arquivo estruturado inválido: {name}")
        self._authorize_write(project_id)
        path = self.project_path(project_id) / name
        backup = self._backup_path(path)
        if path.is_symlink() or backup.is_symlink():
            raise StorageError(f"link simbólico não permitido em {name} ou backup")
        if path.exists():
            self._read_json(path)
        elif backup.exists():
            raise StorageError(f"{name} ausente mas possui backup; recupere antes de gravar")

    def write_structured(self, project_id: str, name: str, data: Any, *, touch: bool = True) -> None:
        if name not in STRUCTURED_FILES:
            raise StorageError(f"arquivo estruturado inválido: {name}")
        with self.stage_lock:
            self._authorize_write(project_id)
            proj_dir = self.project_path(project_id)
            proj_dir.mkdir(parents=True, exist_ok=True)
            self._write_json(proj_dir / name, data)
            if touch:
                self._touch(project_id)

    def write_history(self, project_id: str, name: str, data: Any) -> None:
        """Persiste histórico sem escritas adicionais no índice de projetos."""
        with self.stage_lock:
            try:
                self.write_structured(project_id, name, data, touch=False)
            except OSError:
                # A cópia inicial pode falhar depois da troca do arquivo principal.
                # Confira o commit antes de sugerir que o usuário repita a operação.
                if self.read_structured(project_id, name) != data:
                    raise

    # ---- configuração global do app (nível da raiz de projetos) ----
    def read_structured_global(self, name: str) -> Any:
        if name not in GLOBAL_FILES:
            raise StorageError(f"arquivo global inválido: {name}")
        with self.stage_lock:
            path = self.projects_dir / name
            if path.is_symlink():
                raise StorageError(f"link simbólico não permitido em {name}")
            if not path.exists():
                if self._backup_path(path).exists():
                    raise StorageError(f"{name} ausente com backup disponível; recupere antes de continuar")
                return {}
            return self._read_json(path)

    def write_structured_global(self, name: str, data: Any) -> None:
        if name not in GLOBAL_FILES:
            raise StorageError(f"arquivo global inválido: {name}")
        self._write_json(self.projects_dir / name, data)

    # ---- integridade JSON e recuperação explícita ----
    @staticmethod
    def _backup_path(path: Path) -> Path:
        return path.with_name(path.name + ".bak")

    @staticmethod
    def _json_text(path: Path) -> str:
        if path.is_symlink():
            raise StorageError(f"link simbólico não permitido em {path.name}")
        try:
            exact = path.name in _EXACT_JSON_FILES
            with path.open(encoding="utf-8", newline="" if exact else None) as stream:
                return stream.read()
        except (OSError, UnicodeError) as exc:
            raise StorageError(f"não foi possível ler {path.name}; verifique o arquivo e o backup") from exc

    @staticmethod
    def _read_json(path: Path) -> Any:
        name = path.name[:-4] if path.name.endswith(".bak") else path.name
        return _decode_json(Storage._json_text(path), name)

    def _write_json(self, path: Path, data: Any, *, expected: str | None = None) -> None:
        name = path.name
        version = EXTERNAL_ACCOUNTS_VERSION if _external_accounts(name, data) else SCHEMA_VERSION
        payload = data if name == INDEX_FILE else {"schema_version": version, "data": data}
        try:
            content = json.dumps(payload, ensure_ascii=False, indent=2)
            if name in _EXACT_JSON_FILES:
                content.encode("utf-8")  # validar também antes de substituir o backup
        except (TypeError, ValueError) as exc:
            raise StorageError(f"dados não serializáveis em {name}") from exc
        _decode_json(content, name)  # tipo e versão antes de modificar o disco
        with self.stage_lock:
            backup = self._backup_path(path)
            if path.is_symlink() or backup.is_symlink():
                raise StorageError(f"link simbólico não permitido em {name}")
            if path.exists():
                previous = self._json_text(path)
                if expected is not None and previous != expected:
                    raise _project_conflict()
                # Sob L1 só reutilizar a validação da última leitura pelos bytes
                # exatos. Qualquer alteração externa exige decodificação completa.
                if name != INDEX_FILE or hashlib.sha256(previous.encode()).digest() != self._root_state.index_sha:
                    _decode_json(previous, name)
                self._atomic_write(backup, previous)
            elif expected is not None:
                raise _project_conflict()
            elif backup.exists():
                raise StorageError(f"{name} ausente mas possui backup; recupere antes de gravar")
            if name == INDEX_FILE:
                self._atomic_write(path, content, expected=expected,
                                   on_replace=partial(self._root_state.track_index, committed=True))
            elif expected is None:
                self._atomic_write(path, content)
            else:
                self._atomic_write(path, content, expected=expected)
            if not backup.exists():
                self._atomic_write(backup, content)  # primeira versão também é recuperável

    @staticmethod
    def _validate_project_file(path: Path, data: Any, project_id: Optional[str] = None) -> None:
        if path.name in ("coordinator_requests.json", "coordinator_requests.json.bak"):
            from . import headless
            headless.validate_approvals(data)
        if path.name in ("decisions.json", "decisions.json.bak"):
            from . import decisions
            decisions.validate_entries(data)
        if path.name in ("sessions.json", "sessions.json.bak"):
            from . import sessions
            sessions.validate_entries(data, expected_project_id=project_id)
        if path.name in ("attempt_events.json", "attempt_events.json.bak"):
            from . import attempt_history
            attempt_history.validate_entries(data, expected_project_id=project_id)
        if path.name in ("godot_config.json", "godot_config.json.bak", "godot_runs.json", "godot_runs.json.bak"):
            from . import godot_runs
            validator = godot_runs.validate_config if path.name.startswith("godot_config.") else godot_runs.validate_entries
            validator(data)
        if path.name in ("editor_config.json", "editor_config.json.bak", "editor_runs.json", "editor_runs.json.bak"):
            from . import editor_runs
            validator = editor_runs._config_valid if path.name.startswith("editor_config.") else editor_runs.validate_entries
            validator(data)
        if path.name in ("agent_chains.json", "agent_chains.json.bak"):
            from . import agent_runtime
            agent_runtime.validate_chains(data)
        if path.name in ("agent_accounts.json", "agent_accounts.json.bak"):
            from . import agent_accounts
            agent_accounts.validate(data)
        if path.name in ("agent_runs.json", "agent_runs.json.bak", "agent_runtime_config.json", "agent_runtime_config.json.bak"):
            from . import agent_runtime
            (agent_runtime._config_valid if "config" in path.name else agent_runtime.validate_entries)(data)
        if path.name in ("unreal_runs.json", "unreal_runs.json.bak"):
            from . import unreal_adapter
            unreal_adapter.validate_entries(data)
        if path.name in ("run_history.json", "run_history.json.bak"):
            from . import run_history
            run_history.validate_entries(data)
        if path.name in ("validation_sessions.json", "validation_sessions.json.bak"):
            from . import validation_sessions
            validation_sessions.validate_entries(data, expected_project_id=project_id)
        if path.name in ("code_changes.json", "code_changes.json.bak"):
            from . import code_drafts
            code_drafts.validate_entries(data, expected_project_id=project_id)
        if path.name in ("draft_jobs.json", "draft_jobs.json.bak"):
            from . import draft_jobs
            draft_jobs.validate_entries(data, expected_project_id=project_id)
        if path.name in ("combo_declarations.json", "combo_declarations.json.bak"):
            from . import combo_canary
            combo_canary.validate_global(data)
        if path.name in ("runtime_policy.json", "runtime_policy.json.bak"):
            from . import runtime_policy
            runtime_policy.validate_global(data)
        if path.name in ("gameplay_loop.json", "gameplay_loop.json.bak"):
            from . import gameplay_loop
            gameplay_loop.validate_data(data)
        if path.name in ("assets.json", "assets.json.bak"):
            from . import assets
            assets.validate_entries(data)
        if path.name in ("evidence.json", "evidence.json.bak"):
            from . import evidence
            evidence.validate_entries(data)
        if path.name in ("lia_settings.json", "lia_settings.json.bak"):
            from . import providers
            providers.validate_settings(data)

    @_under_stage_lock
    def inspect_json_issues(self) -> List[Dict[str, Any]]:
        """Diagnóstico somente leitura; nunca reconstitui um índice vazio por engano."""
        issues: List[Dict[str, Any]] = []
        def inspect(path: Path, project_id: Optional[str] = None) -> None:
            if not path.exists() and not path.is_symlink() and not self._backup_path(path).exists():
                return
            try:
                self._validate_project_file(path, self._read_json(path), project_id)
            except StorageError as exc:
                recoverable = False
                if "versão" not in str(exc) and not path.is_symlink():  # sem downgrade/links
                    try:
                        backup = self._backup_path(path)
                        self._validate_project_file(backup, self._read_json(backup), project_id)
                        recoverable = True
                    except StorageError:
                        pass
                issues.append({"name": path.name, "project_id": project_id,
                               "message": str(exc), "backup_available": recoverable})

        inspect(self._index_path)
        for name in GLOBAL_FILES:
            inspect(self.projects_dir / name)
        try:
            entries = self._read_index()["projects"]
        except StorageError as exc:
            if not any(i["name"] == INDEX_FILE for i in issues):
                issues.append({"name": INDEX_FILE, "project_id": None,
                               "message": str(exc), "backup_available": False})
            return issues  # recuperar o índice antes de localizar projetos externos
        for entry in entries:
            try:
                base = self._project_folder(entry)
                if not base.is_dir():
                    raise StorageError("pasta do projeto ausente")
            except StorageError as exc:
                issues.append({"name": "pasta do projeto", "project_id": entry["id"],
                               "message": f"{exc}; revise manualmente",
                               "backup_available": False})
                continue
            for name in STRUCTURED_FILES:
                inspect(base / name, entry["id"])
        return issues

    @_under_stage_lock
    def inspect_storage_issues(self, *, legacy_index_evidence=None) -> List[Dict[str, Any]]:
        """Amplia diagnóstico JSON com documentos simbólicos/ilegíveis (sem recuperação automática)."""
        issues = self.inspect_json_issues()
        try:
            entries = self._read_index()["projects"]
        except StorageError:
            return issues
        try:
            issues.extend(self.lifecycle_issues(legacy_index_evidence=legacy_index_evidence))
        except (RegistryError, OSError):
            issues.append(dict(name="Ciclo de vida", project_id=None, code="recovery_required",
                               message="Não foi possível conferir o registro. Preserve o backup e revise a raiz."))
        for entry in entries:
            try:
                base = self._project_folder(entry)
            except StorageError:
                continue  # já consta como problema de pasta no diagnóstico JSON
            if not base.is_dir():
                continue
            for path in base.glob("*.md"):
                if path.is_symlink() or not path.is_file():
                    issue = "link simbólico" if path.is_symlink() else "não é um arquivo"
                else:
                    try:
                        path.read_text(encoding="utf-8")
                    except (OSError, UnicodeError):
                        issue = "não foi possível ler o Markdown"
                    else:
                        continue
                issues.append({"name": path.name, "project_id": entry["id"],
                               "message": f"documento {issue}; revise manualmente",
                               "backup_available": False})
        return issues

    def recover_json(self, name: str, project_id: Optional[str] = None,
                     confirm: bool = False, *, preferences_defaults: bool = False) -> Dict[str, str]:
        """Preserva o original. Só Geral permite os padrões na ausência de backup, sob confirmação."""
        if confirm is not True:
            raise StorageError("recuperação exige confirmação explícita")
        if not isinstance(name, str) or (project_id is not None and not isinstance(project_id, str)):
            raise StorageError("arquivo de recuperação inválido")
        if name == INDEX_FILE:
            with self.kernel.G:
                self.kernel.check_quiescent()
        with self.stage_lock, self.kernel.recovery() if name == INDEX_FILE else nullcontext():
            if project_id is None and name in GLOBAL_FILES | {INDEX_FILE}:
                path = self.projects_dir / name
            elif project_id is not None and name in STRUCTURED_FILES:
                self._authorize_write(project_id)
                path = self.project_path(project_id) / name
            else:
                raise StorageError("arquivo de recuperação não permitido")
            backup = self._backup_path(path)
            if path.is_symlink() or backup.is_symlink():
                raise StorageError("recuperação por link simbólico não permitida")
            if backup.is_file():
                content = self._json_text(backup)
            elif (name == PREFERENCES_FILE and preferences_defaults is True
                  and path.is_file() and not backup.exists()):
                from . import preferences
                content = json.dumps({"schema_version": SCHEMA_VERSION, "data": preferences.DEFAULTS}, indent=2)
            else:
                raise StorageError(f"backup não disponível para {name}")
            self._validate_project_file(backup, _decode_json(content, name), project_id)
            if path.exists():
                try:
                    self._validate_project_file(path, self._read_json(path), project_id)
                except StorageError as exc:
                    if "versão" in str(exc):
                        raise StorageError("arquivo de versão futura: atualize o app; não restaure por cima") from exc
                else:
                    raise StorageError(f"{name} está íntegro; recuperação não necessária")
                saved = path.with_name(f"{name}.corrupt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}")
                shutil.copy2(path, saved)
            else:
                saved = None
            if name == INDEX_FILE:
                self._atomic_write(path, content, on_replace=partial(self._root_state.track_index, restored=True))
                self.kernel.reconcile(self, restored=True)
            else:
                self._atomic_write(path, content)
            if name == PREFERENCES_FILE and not backup.exists():
                self._atomic_write(backup, content)
            return {"restored": name, "preserved": saved.name if saved else ""}

    def export_project(self, project_id: str, dest_dir: str) -> NoReturn:
        raise StorageError("Cópia da árvore desabilitada para proteger dados privados. Selecione documentos e confirme a exportação.")

    @contextmanager
    def export_documents(self, pid, names, *, confirm):
        """Snapshot local limitado aos textos escolhidos. Nenhum destino fornecido pelo cliente."""
        allowed = {"PROJECT_BRIEF.md", "GDD.md", "SCOPE.md", "REFERENCIAS.md", "RELEASE.md"}
        if (confirm is not True or not isinstance(names, list) or not 1 <= len(names) <= len(allowed)
                or any(not isinstance(n, str) or n not in allowed for n in names) or len(set(names)) != len(names)):
            raise StorageError("confirme uma lista de documentos permitidos, sem repetições")
        with self.kernel.lease(pid, "export", lambda: None) as lease, lease.transmit():
            with self.stage_lock:
                self._authorize_write(pid)
                entry = self.get_entry(pid)
                if entry is None or _state(entry) != "open":
                    raise ProjectTransitionError("diverged", pid)
                folder = self._project_folder(entry)
                documents = {}
                limit = 4 * 1024 * 1024
                try:
                    facts = self.kernel.registry._facts()
                    before = project_folders.directory(folder)
                    observed = _IndexProjection(self).evidence(facts.tombstones, only=pid)["entries"].get(pid)
                    if (not before or not observed or pid in self._root_state.delete_blocked
                            or pid in facts.terminal or facts.registry.version != facts.reference.version):
                        raise ProjectTransitionError("delete_blocked", pid)
                    if self.kernel.registered:
                        data = facts.registry.data or {}
                        witness = data.get("anchor", {}).get("entries", {}).get(pid)
                        if (not witness or witness["disk"] != observed["disk"]
                                or data.get("projects", {}).get(pid, {}).get("state") != "open"
                                or pid in data.get("quarantined", ())):
                            raise ProjectTransitionError("diverged", pid)
                    elif facts.registry.version is not None or facts.backup.version is not None:
                        raise ProjectTransitionError("recovery_required", pid)
                    for name in names:
                        path = folder / name
                        info = project_folders._regular_component(path)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
                            raise ValueError
                        with path.open("rb") as stream:
                            opened = os.fstat(stream.fileno())
                            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                                raise ValueError
                            raw = stream.read(limit + 1)
                        limit -= len(raw)
                        if limit < 0 or b"\0" in raw or not os.path.samestat(info, project_folders._regular_component(path)):
                            raise ValueError
                        text = raw.decode("utf-8")
                        if redact(text) != text:
                            raise ValueError
                        documents[name] = redact_document(text)
                    after = project_folders.directory(folder)
                    if not after or not os.path.samestat(before, after) or self.get_entry(pid) != entry:
                        raise ValueError
                except (OSError, ValueError, RegistryError):
                    raise StorageError("confira os documentos, vínculos e o limite total de 4 MiB") from None
                self._check_root()
            yield {"schema_version": 1, "project_id": pid, "documents": documents}

    # ---- helpers ----
    def _touch(self, project_id: str) -> None:
        self.update_entry(project_id)

    @staticmethod
    def _check_doc(doc: str) -> None:
        # Permite qualquer arquivo .md dentro do projeto, mas bloqueia
        # path traversal e extensões perigosas.
        if not isinstance(doc, str) or not doc.endswith(".md") or "/" in doc or "\\" in doc:
            raise StorageError(f"documento inválido: {doc}")

    @staticmethod
    def _atomic_write(path: Path, content: str, *, newline: str | None = None,
                      expected: str | None = None, hook: Callable[[Path, bool], None] | None = None,
                      on_replace: Callable[[str], None] | None = None,
                      stage_lock: OwnedRLock | None = None, validate: Callable[[], None] | None = None) -> None:
        with stage_lock if stage_lock is not None else nullcontext():
            Storage._replace_file(path, content, newline=newline, expected=expected, hook=hook, validate=validate,
                                  on_replace=on_replace)

    def _write_shutdown_marker(self, content: str, *, expected: str | None) -> None:
        # O prazo pode vencer com L1 ocupada. Só o marcador de emergência
        # dispensa a espera e os hooks do escritor, nunca a identidade da raiz.
        self._replace_file(self.projects_dir / "lia_lifecycle.json", content, newline=None,
                           expected=expected, hook=None, validate=self._check_root)

    @staticmethod
    def _replace_file(path: Path, content: str, *, newline, expected, hook, validate, on_replace=None) -> None:
        if not isinstance(content, str):
            raise StorageError("conteúdo deve ser texto")
        safe = redact(content)
        # Um caminho ou documento de conteúdo exato nunca pode ser reescrito
        # silenciosamente, inclusive em recuperação e alterações assistidas.
        if (redact(str(path)) != str(path) or
                (safe != content and (newline == "" or path.name in _EXACT_FILES or path.suffix == ".bak"))):
            raise StorageError("a gravação contém a credencial do proprietário")
        content = safe
        try:
            encoded = content.encode("utf-8")
        except UnicodeError as exc:
            raise StorageError("texto contém caracteres Unicode inválidos") from exc
        if hook is not None:
            hook(path, False)
        if validate is not None:
            validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            exact = path.name in _EXACT_FILES
            with os.fdopen(fd, "w", encoding="utf-8", newline="" if exact else newline) as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            if exact and Path(tmp).read_bytes() != encoded:
                raise StorageError("o arquivo temporário diverge do conteúdo validado")
            if expected is not None and Storage._json_text(path) != expected:
                raise _project_conflict()
            if validate is not None:
                validate()
            os.replace(tmp, path)
            # Um gancho pode reler o índice ou lançar erro depois da troca.
            if on_replace is not None:
                on_replace(content)
            if hook is not None:
                hook(path, True)
        finally:
            if os.path.exists(tmp):
                if validate is not None:
                    validate()
                os.unlink(tmp)
