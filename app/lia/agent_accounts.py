"""Local identities for the official CLIs. Credentials are managed only by the CLI."""
from datetime import datetime, timezone
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid

from .env_contract import Profile, env_for, owner_guard
from . import consent_text, engine_process, godot, profile_lock
from .storage import FieldError, StorageError

NAME = "agent_accounts.json"
DECLARATIONS = "agent_account_declarations.json"
AGENTS = {
    "codex": {"provider": "openai", "label": "Codex", "profile_env": "CODEX_HOME",
              "icon": "⌘", "native": False, "quota": True, "folder": ".codex"},
    "claude": {"provider": "anthropic", "label": "Claude Code", "profile_env": "CLAUDE_CONFIG_DIR",
               "icon": "✳", "native": True, "quota": False, "folder": ".claude"},
}
ID = re.compile(r"[0-9a-f]{32}\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
MODEL = re.compile(r"[A-Za-z0-9._:\-]{1,64}\Z")
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
_CODEX_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
CODEX_GPT62_MIN_VERSION = (0, 166, 0)
_CLI_VERSION = re.compile(r"\b(\d+)\.(\d+)\.(\d+)(-[A-Za-z0-9.-]+)?\b")
_CODEX_METADATA_TIMEOUT = 15
_CODEX_METADATA_FRAME = 512 * 1024
_OPTIONS = {"name", "enabled", "default", "subscription_only"}
_ACCOUNT_FIELDS = _OPTIONS | {"agent", "profile", "identity"}
_VERIFICATION_FIELDS = {"state", "plan", "login_expires_at", "model_count", "limits", "verified_at"}
_VERIFICATION_STATES = {"connected", "disconnected", "unavailable", "expired", "limited",
                        "unsupported_auth", "identity_unavailable", "identity_changed"}
_LIMIT_FIELDS = ("label", "used_percent", "window_minutes", "resets_at")
_LOCK = threading.RLock()
_LIVE = {}
_AUTH = {}
_IN_USE = set()
_SIGN_INS = set()
_RESERVATIONS = {}


class ExecutionBlocked(StorageError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def valid_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


def valid_effort(agent, value):
    if not isinstance(value, str):
        return False
    return not value or (bool(_CODEX_EFFORT.fullmatch(value)) if agent == "codex"
                         else value in (*EFFORTS, "ultracode"))


def _name(value, *, stored=False):
    if not isinstance(value, str) or any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in value):
        raise StorageError("use um nome de conta de 1 a 80 caracteres")
    # Historical rows must remain removable even if their label predates
    # normalization. Apply the new form on input and at display boundaries.
    name = value.strip() if stored else consent_text.normalized(value)
    if not name or len(name) > 80:
        raise StorageError("use um nome de conta de 1 a 80 caracteres")
    return name


def _auth_date(value):
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value)
            if date.utcoffset() is not None:
                return date
        except ValueError:
            pass
    return None


def _valid_limit(limit):
    return (isinstance(limit, dict) and set(limit) == set(_LIMIT_FIELDS)
            and _public_plan(limit["label"]) is not None
            and type(limit["used_percent"]) in (int, float) and 0 <= limit["used_percent"] <= 100
            and all(limit[key] is None or type(limit[key]) is int for key in ("window_minutes", "resets_at")))


def _valid_verification(summary):
    return (isinstance(summary, dict) and set(summary) == _VERIFICATION_FIELDS
            and isinstance(summary["state"], str) and summary["state"] in _VERIFICATION_STATES
            and (summary["plan"] is None or _public_plan(summary["plan"]) is not None)
            and (summary["login_expires_at"] is None or _auth_date(summary["login_expires_at"]) is not None)
            and (summary["model_count"] is None or type(summary["model_count"]) is int and summary["model_count"] >= 0)
            and (summary["limits"] is None or isinstance(summary["limits"], list) and all(map(_valid_limit, summary["limits"])))
            and _auth_date(summary["verified_at"]) is not None)


def validate(data):
    if not isinstance(data, dict) or set(data) != {"accounts"} or not isinstance(data["accounts"], dict):
        raise StorageError("cadastro de contas de agentes inválido")
    defaults = set()
    profiles = set()
    external = set()
    for account_id, row in data["accounts"].items():
        if (not valid_id(account_id) or not isinstance(row, dict)
            # O diagnóstico de integridade também lê o formato de desenvolvimento antes da migração.
            or set(row) - {"last_verification", "external", "declared_at"} != _ACCOUNT_FIELDS
            or "declared_at" in row and (not row.get("subscription_only") or not _auth_date(row["declared_at"]))
            or "last_verification" in row and not _valid_verification(row["last_verification"])
            or not isinstance(row["agent"], str) or row["agent"] not in AGENTS
            or not valid_id(row["profile"]) or row["profile"] in profiles or _name(row["name"], stored=True) != row["name"]
            or row["identity"] is not None and (not isinstance(row["identity"], str) or not FINGERPRINT.fullmatch(row["identity"]))
            or any(type(row[k]) is not bool for k in _OPTIONS - {"name"})
            or row["default"] and (not row["enabled"] or row["agent"] in defaults)):
            raise StorageError("registro de conta de agente inválido")
        profiles.add(row["profile"])
        if "external" in row:
            ref = row["external"]
            if (type(ref) is not dict or ref.keys() != {"path", "physical"}
                    or type(ref["path"]) is not str or not ref["path"] or "\0" in ref["path"]
                    or not Path(ref["path"]).is_absolute() or ".." in Path(ref["path"]).parts
                    or type(ref["physical"]) is not str or not re.fullmatch("[0-9a-f]+-[0-9a-f]+", ref["physical"])
                    or ref["physical"] in external or row["identity"] is None):
                raise StorageError("referência de perfil externo inválida ou incompatível com esta instalação")
            external.add(ref["physical"])
        if row["default"]:
            defaults.add(row["agent"])


def _declarations(storage):
    # Metadado opcional, fora dos arquivos obrigatórios da recuperação global.
    path = storage.projects_dir / DECLARATIONS
    try:
        if path.is_symlink():
            return None
        if not path.exists():
            return {}
        payload = json.loads(storage._json_text(path))
        if not isinstance(payload, dict):
            return None
        if type(payload.get("version")) is not int or payload["version"] != 1:
            return None  # Não substituir uma versão desconhecida.
        dates = payload.get("dates")
        if not isinstance(dates, dict) or set(payload) != {"version", "dates"}:
            return None
        return {aid: stamp for aid, stamp in dates.items() if valid_id(aid) and _auth_date(stamp)}
    except (StorageError, OSError, ValueError, RecursionError):
        return None


def _load(storage):
    # A migração também exige L1 antes de _LOCK, inclusive na primeira leitura.
    with storage.stage_lock, _LOCK:
        data = storage.read_structured_global(NAME) or {"accounts": {}}
        validate(data)
        rows = data["accounts"]
        inline = any("declared_at" in row for row in rows.values())
        dates = _declarations(storage) or {}
        for aid, row in rows.items():
            stamp = row.get("declared_at", dates.get(aid))
            if row["subscription_only"] and _auth_date(stamp):
                row["declared_at"] = stamp
        if inline:
            try:
                _save(storage, data, migrating=True)
            except (StorageError, OSError):
                # Em modo somente leitura a próxima abertura tentará novamente.
                pass
        return data


def _save(storage, data, *, migrating=False):
    # Writers take stage_lock before _LOCK, as development_policy does.
    # The structured write reenters stage_lock while both are held.
    validate(data)
    if not migrating:
        # _load permite consulta após falha de migração. Uma edição, inclusive
        # a remoção da conta, não pode apagar a única cópia da data.
        current = storage.read_structured_global(NAME)
        if current and any("declared_at" in row for row in current["accounts"].values()):
            raise StorageError("Não foi possível salvar as datas das contas. Confira Dados locais antes de editar.")
    registry = {"accounts": {}}
    dates = {}
    for aid, row in data["accounts"].items():
        saved = registry["accounts"][aid] = row.copy()
        stamp = saved.pop("declared_at", None)
        if stamp:
            dates[aid] = stamp
    if migrating:
        # Uma falha no arquivo auxiliar não pode remover a única cópia da data.
        previous = _declarations(storage)
        if previous is None:
            raise StorageError("Confira as datas das contas antes de atualizar o cadastro.")
        if previous != dates:
            storage._atomic_write(storage.projects_dir / DECLARATIONS,
                                  json.dumps({"version": 1, "dates": dates}))
    try:
        storage.write_structured_global(NAME, registry)
    except OSError:
        if storage.read_structured_global(NAME) != registry:
            raise
    if migrating:
        return
    previous = _declarations(storage)
    if dates == previous:
        return
    if previous is not None:
        try:
            storage._atomic_write(storage.projects_dir / DECLARATIONS,
                                  json.dumps({"version": 1, "dates": dates}))
            return
        except (StorageError, OSError):
            pass
    # O cadastro já foi confirmado. Não anunciar uma data que não foi salva.
    for aid, stamp in dates.items():
        if (previous or {}).get(aid) != stamp:
            data["accounts"][aid].pop("declared_at", None)


def _row(data, account_id):
    row = data["accounts"].get(account_id) if valid_id(account_id) else None
    if row is None:
        raise account_error("conta de agente não cadastrada")
    return row


def account_error(reason):
    return FieldError("account_id", reason, "ID de uma conta habilitada do agente selecionado",
                      "consulte capabilities e escolha uma conta do agente solicitado")


def _key(storage, account_id):
    # Auth metadata belongs to this registry. The OS reservation is keyed by
    # physical directory separately, including managed profiles adopted elsewhere.
    return storage.projects_dir, account_id


def _local_profile_base():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "LiaStudio" / "AgentProfiles"


def _default_profile(agent):
    return Path.home() / AGENTS[agent]["folder"]


def _allowed_profile(agent, path):
    return (path.is_absolute() and ".." not in path.parts and not str(path).startswith(("\\\\", "//"))
            and (path == _default_profile(agent) or
                 path.parent.parent == _local_profile_base() and re.fullmatch("[0-9a-f]{24}", path.parent.name)
                 and valid_id(path.name)))


def _external_path(row):
    ref = row["external"]
    path = Path(ref["path"])
    if not _allowed_profile(row["agent"], path) or profile_lock.identity(path) != ref["physical"]:
        raise StorageError("a pasta do perfil externo mudou. Remova o vínculo e escolha a conta novamente")
    _profile_entries(path)
    return path


def external_issue(row):
    if "external" in row:
        try:
            _external_path(row)
        except (OSError, StorageError, ValueError):
            return "Perfil externo indisponível. Remova o vínculo e localize a conta novamente."
    return None


def _managed_path(storage, profile):
    namespace = hashlib.sha256(os.path.normcase(str(storage.projects_dir)).encode("utf-8")).hexdigest()[:24]
    return _local_profile_base() / namespace / profile


def profile_path(storage, profile, *, create=False, row=None):
    if not valid_id(profile):
        raise StorageError("perfil de autenticação inválido")
    # Saved runs carry a reduced account snapshot without the private path.
    if row is None or not _ACCOUNT_FIELDS.issubset(row):
        with storage.stage_lock, _LOCK:
            row = next((r for r in _load(storage)["accounts"].values() if r["profile"] == profile), None)
    if row and "external" in row:
        if create or profile != row["profile"]:
            raise StorageError("não é possível criar ou substituir um perfil externo")
        return _external_path(row)
    base = _local_profile_base()
    path = _managed_path(storage, profile)
    if create:
        godot._local_path(base.parent.parent)
        for folder in (base.parent, base, path.parent, path):
            folder.mkdir(exist_ok=True)
            godot._local_path(folder)
            if not folder.is_dir():
                raise StorageError("perfil de autenticação indisponível")
    if path.exists() or path.is_symlink():
        godot._local_path(path)
        if not path.is_dir():
            raise StorageError("perfil de autenticação indisponível")
    return path


def profile_overrides(storage, row, *, create=False):
    key = AGENTS[row["agent"]]["profile_env"]
    return {key: str(profile_path(storage, row["profile"], create=create, row=row))}


def overlaps_profiles(path):
    target = Path(path)
    return any(target == base or target in base.parents or base in target.parents
               for base in (_local_profile_base(), *map(_default_profile, AGENTS)))


class _RedirectedProfile(StorageError):
    pass


def _profile_entries(path):
    """Only directory metadata, never open or read an authentication file."""
    names = set()
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if (stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise _RedirectedProfile("O perfil contém um redirecionamento. Confira os atalhos no cliente oficial.")
                names.add(entry.name.casefold())
    except OSError:
        raise StorageError("não foi possível verificar a pasta do perfil externo") from None
    return names


def _studio_profiles():
    try:
        base = godot._local_path(_local_profile_base())
        for folder in sorted(base.iterdir()):
            if not re.fullmatch("[0-9a-f]{24}", folder.name):
                continue
            try:
                for path in sorted(godot._local_path(folder).iterdir()):
                    if valid_id(path.name):
                        yield path
            except (StorageError, OSError):
                continue
    except (StorageError, OSError):
        return


def _candidates(storage, ref_key):
    with storage.stage_lock, _LOCK:
        rows = _load(storage)["accounts"].values()
        known = {Path(r["external"]["path"]) if "external" in r else _managed_path(storage, r["profile"])
                 for r in rows}
    choices = [(a, _default_profile(a)) for a in AGENTS]
    choices.extend((None, p) for p in _studio_profiles())
    for agent, path in choices:
        if path in known:
            continue
        try:
            physical = profile_lock.identity(path)
            try:
                names = _profile_entries(path)
            except _RedirectedProfile as exc:
                yield {"agent": agent, "label": "Perfil padrão" if agent else "Perfil do Studio",
                       "busy": False, "state": "unavailable", "reason": str(exc)}, None, None
                continue
            if agent is None:
                codex = bool({"auth.json", "config.toml", "version.json"} & names)
                claude = bool({".credentials.json", ".claude.json", "projects"} & names)
                if codex == claude:
                    continue
                agent = "codex" if codex else "claude"
            label = "Perfil padrão" if path == _default_profile(agent) else "Perfil do Studio"
            blob = json.dumps([agent, str(path), physical]).encode()
            ref = hmac.digest(ref_key, blob, "sha256").hex()
            busy = profile_lock.busy(path)
            if label == "Perfil do Studio":
                label += " " + ref[:6]
            yield {"ref": ref, "agent": agent, "label": label, "busy": busy}, path, physical
        except (StorageError, OSError):
            continue


def discoverable(storage, ref_key):
    return [public for public, _, _ in _candidates(storage, ref_key)]


def _reserve(key, path, expected=None):
    if not path.exists() and expected is None:
        return
    stack = _RESERVATIONS.setdefault(key, ExitStack())
    try:
        stack.enter_context(profile_lock.reserve(path, expected))
    except profile_lock.Busy:
        raise ExecutionBlocked("account_busy", "perfil em uso em outra janela") from None


def _release_idle(key):
    if not _busy(key) and key in _RESERVATIONS:
        _RESERVATIONS.pop(key).close()


def _reserve_row(storage, key, row):
    path = profile_path(storage, row["profile"], row=row)
    try:
        _reserve(key, path, row.get("external", {}).get("physical"))
    except BaseException:
        _release_idle(key)
        raise


def profile_busy(storage, row):
    try:
        path = _external_path(row) if "external" in row else _managed_path(storage, row["profile"])
        return path.is_dir() and profile_lock.busy(path)
    except (OSError, StorageError):
        return True


def validate_executable(agent, value):
    try:
        exe = godot._executable(value)
    except StorageError:
        return None
    return str(exe) if exe.name.casefold() == f"{agent}.exe" else None


def find_executable(agent, candidates):
    return validate_executable(agent, candidates.get(agent)) or validate_executable(agent, shutil.which(f"{agent}.exe"))


def _executable_stamp(executable):
    if not executable:
        return None
    try:
        info = Path(executable).stat()
    except OSError:
        return None
    return (os.path.normcase(executable), info.st_mtime_ns, info.st_size, info.st_ino)


@lru_cache(maxsize=16)
def _cli_version(executable, stamp):
    if stamp is None:
        return None
    try:
        done = _capture([executable, "--version"], Path(executable).parent, None, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    match = _CLI_VERSION.search(done.stdout[:512].decode("utf-8", errors="replace")) if done.returncode == 0 else None
    return match.group() if match else None


_CLI_REF_KEY = os.urandom(32)


def cli_ref(agent, executable):
    """Identifica o executável apenas durante a sessão do servidor."""
    identity = [agent, os.path.normcase(executable), _executable_stamp(validate_executable(agent, executable))]
    return "cli:" + hmac.new(_CLI_REF_KEY, json.dumps(identity).encode(), hashlib.sha256).hexdigest()


def cli_info(agent, executable, *, inspect_version=True):
    valid = validate_executable(agent, executable)
    if not executable:
        return None
    version = _cli_version(valid, _executable_stamp(valid)) if valid and inspect_version else None
    info = {"path": Path(str(executable).replace("\\", "/")).name, "ref": cli_ref(agent, executable),
            "version": version, "available": valid is not None}
    if agent == "codex":
        minimum = CODEX_GPT62_MIN_VERSION
        match = _CLI_VERSION.fullmatch(version) if version else None
        parts = tuple(int(part) for part in match.groups()[:3]) if match else None
        info.update(minimum_version=".".join(map(str, minimum)),
                    outdated=parts < minimum or parts == minimum and bool(match.group(4)) if match else None)
    return info


def _busy(key):
    return key in _LIVE or key in _IN_USE


_QUOTA_KINDS = {300: "five_hour", 10080: "weekly"}
_TOKEN_FIELDS = {"input": "fresh_input_tokens", "cached": "cache_read_tokens",
                 "output": "output_tokens", "reasoning": "reasoning_output_tokens"}


def _quota_windows(status, verification, live, now):
    windows = {}
    now_timestamp = now.timestamp()

    def add(limits, source, verified_at=None):
        for limit in limits or ():
            if not isinstance(limit, dict):
                continue
            projected = {field: limit.get(field) for field in _LIMIT_FIELDS}
            sample = _auth_date(limit.get("sample_at") or verified_at)
            if sample is None or not _valid_limit(projected):
                continue
            kind = _QUOTA_KINDS.get(limit["window_minutes"], "other")
            key = kind, limit["label"], limit["window_minutes"]
            if key in windows and sample < _auth_date(windows[key]["sample_at"]):
                continue
            reset = limit["resets_at"]
            windows[key] = {**projected, "kind": kind, "source": source,
                            "sample_at": sample.isoformat(),
                            "age_seconds": max(0, int((now - sample).total_seconds())),
                            "renews_at": reset, "renewed_since_sample": (
                                reset is not None and reset <= now_timestamp)}

    if status.get("state") in ("connected", "limited"):
        add(status.get("limits"), "current", status.get("_quota_sample_at") or verification.get("verified_at"))
    elif not status and verification.get("state") in ("connected", "limited"):
        add(verification.get("limits"), "history", verification.get("verified_at"))
    add(live, "current")
    for window_minutes, kind in _QUOTA_KINDS.items():
        if not any(key[0] == kind for key in windows):
            windows[(kind, None, window_minutes)] = {
                "kind": kind, "label": None, "window_minutes": window_minutes, "used_percent": None,
                "source": "unavailable", "sample_at": None, "age_seconds": None, "renews_at": None,
                "renewed_since_sample": False}
    return list(windows.values())


def _account_execution_details(storage, accounts):
    # Reuse the validated Agent Runtime history and its process ownership lookup.
    from . import agent_runtime

    candidates = {aid: [] for aid in accounts}
    with storage.stage_lock:
        for project in storage.list_projects():
            pid = project["id"]
            for run in agent_runtime._load(storage, pid):
                account = run.get("account") or {}
                aid = account.get("id")
                if (run["agent"] == "codex" and aid in accounts and run["started_at"]
                    and (account["profile"], account["identity"]) == accounts[aid]):
                    candidates[aid].append((pid, run, agent_runtime._process_for(storage, pid, run)))

    def mission(pid, run):
        try:
            name = agent_runtime.task_of(storage, pid, run["module_id"], run["task_id"])["name"]
        except StorageError:
            name = None
        return {"project_id": pid, "module_id": run["module_id"], "task_id": run["task_id"], "name": name}

    def session_id(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) else None

    def session(pid, run, thread):
        return {"id": thread, "run_id": run["id"], "state": run["state"], "mission": mission(pid, run)}

    details = {}
    for aid, runs in candidates.items():
        runs.sort(key=lambda item: (_auth_date(item[1]["started_at"]) or datetime.min.replace(tzinfo=timezone.utc),
                                    item[1]["id"]), reverse=True)
        latest = runs[0] if runs else None
        threads = {}
        active = None
        for item in runs:
            pid, run, process = item
            result = run["result"] or {}
            if process is not None and active is None:
                active = item
            thread = session_id(result.get("session_id"))
            if thread and result.get("session_origin") != "assigned_by_studio":
                threads.setdefault(thread, (pid, run))
        observation = ((latest[1]["result"] or {}).get("observation") or {}) if latest else {}
        live_quota = None
        active_session = None
        if active:
            pid, run, process = active
            progress = agent_runtime._public(run, process)["progress"]
            live = progress["observation"]
            live_quota = live.get("quota_windows")
            thread = session_id(progress.get("session_id"))
            if active is latest:
                observation = live
            active_session = session(pid, run, thread)
        usage = observation.get("usage") or {}
        tokens = dict.fromkeys(_TOKEN_FIELDS)
        for key, field in _TOKEN_FIELDS.items():
            value = usage.get(field)
            if type(value) is int and value >= 0:
                tokens[key] = value
        thread, previous = next(iter(threads.items()), (None, None))
        details[aid] = {"sessions": len(threads), "tokens": tokens if any(v is not None for v in tokens.values()) else None,
                        "last_mission": mission(*latest[:2]) if latest else None,
                        "last_session": session(*previous, thread) if previous else None,
                        "active_session": active_session, "live_quota": live_quota}
    return details


def _public(storage, account_id, row):
    key = _key(storage, account_id)
    auth = _AUTH.get(key, {})
    status = {name: value for name, value in auth.items() if not name.startswith("_")}
    activity = _LIVE.get(key)
    # Only the accounts screen uses the saved verification for display.
    verification = row.get("last_verification")
    quota = (_quota_windows(auth, verification or {}, None, datetime.now(timezone.utc))
             if AGENTS[row["agent"]]["quota"] else None)
    issue = external_issue(row)
    busy = key in _IN_USE or (not issue and not activity and profile_busy(storage, row))
    return {"id": account_id, "agent": row["agent"], **{k: row[k] for k in _OPTIONS},
            **({"declared_at": row["declared_at"]} if "declared_at" in row else {}),
            **({"external": True} if "external" in row else {}),
            "state": "unchecked", "plan": None, "models": None, "limits": None,
            "login_expires_at": None, "last_verification": verification, **status,
            **({"state": "unavailable", "profile_issue": issue, "models": None} if issue else {}),
            **({"quota_windows": quota, "tokens": None, "last_mission": None, "last_session": None,
                "active_session": None} if quota is not None else {}),
            "activity": "session_in_use" if busy else "account_operation" if activity else "idle",
            **({"state": "connecting"} if activity == "login" else {}),
            **({"client_open": True} if activity == "inspect" else {})}


def _agents(clis, inspect_versions):
    return [
        {"id": agent, "provider": info["provider"], "label": info["label"],
         "available": clis[agent] is not None, "cli": cli_info(agent, clis[agent], inspect_version=inspect_versions),
         "native": info["native"], "icon": info["icon"], "quota": info["quota"]}
        for agent, info in AGENTS.items()]


def verify_versions(candidates, body):
    if not isinstance(body, dict) or set(body) != {"confirm"} or body["confirm"] is not True:
        raise StorageError("confirme a verificação das versões dos CLIs locais")
    clis = {agent: find_executable(agent, candidates) for agent in AGENTS}
    return {"agents": _agents(clis, inspect_versions=True)}


def list_accounts(storage, candidates, sessions=None, *, inspect_cli_versions=False, include_execution=False):
    clis = {agent: find_executable(agent, candidates) for agent in AGENTS}
    stamps = {agent: _executable_stamp(exe) for agent, exe in clis.items()}
    with storage.stage_lock, _LOCK:
        accounts = []
        rows = _load(storage)["accounts"]
        statuses = {}
        for aid, row in rows.items():
            account = _public(storage, aid, row)
            status = _AUTH.get(_key(storage, aid), {})
            statuses[aid] = status
            seen = status.get("_cli_stamp")
            if seen is not None and seen != stamps[row["agent"]]:
                account.update(models=None, catalog_stale=True)
            accounts.append(account)
    if sessions is not None:
        for account in accounts:
            account["sessions"] = sessions.get(account["id"], 0) if account["agent"] == "codex" else None
    if include_execution:
        scopes = {aid: (row["profile"], row["identity"]) for aid, row in rows.items() if row["agent"] == "codex"}
        try:
            details = _account_execution_details(storage, scopes) if scopes else {}
        except StorageError:
            details = {}
        for account in accounts:
            detail = details.get(account["id"])
            if detail is None:
                continue
            live = detail.pop("live_quota")
            account.update(detail)
            if live:
                account["quota_windows"] = _quota_windows(statuses[account["id"]], account["last_verification"] or {},
                                                          live, datetime.now(timezone.utc))
    return {"accounts": accounts, "agents": _agents(clis, inspect_cli_versions)}


def _unique_name(data, value, *, exclude=None):
    name = _name(value)
    if any(key != exclude and consent_text.normalized(row["name"]).casefold() == name.casefold()
           for key, row in data["accounts"].items()):
        raise StorageError("Já existe uma conta com esse nome. Escolha outro nome.")
    return name


def create(storage, body, *, consent=None, candidates=None):
    if (not isinstance(body, dict) or set(body) != {"agent", "name"}
        or not isinstance(body["agent"], str) or body["agent"] not in AGENTS):
        raise StorageError("escolha o agente e informe o nome da conta")
    if consent:
        agent = body["agent"]
        stamp = _executable_stamp(find_executable(agent, candidates))
        if not stamp:
            raise StorageError("cliente oficial indisponível. Procure novamente")
        preview = consent("create_account", [body, stamp], "\n".join([
            "Criar um perfil no Studio para entrar pelo cliente oficial?",
            consent_text.field("Agente", AGENTS[agent]["label"]),
            consent_text.field("Conta", _name(body["name"]), exact=True)]))
        if preview:
            return preview
    with storage.stage_lock, _LOCK:
        data = _load(storage)
        key = uuid.uuid4().hex
        row = {"agent": body["agent"], "profile": uuid.uuid4().hex, "identity": None, "name": _unique_name(data, body["name"]),
               "enabled": True, "default": False, "subscription_only": False}
        data["accounts"][key] = row
        _save(storage, data)
        return _public(storage, key, row)


def adopt(storage, body, candidates, window, consent_id):
    """Probe only the selected CLI. Recheck directory, binary and identity before saving."""
    if (body.keys() != {"ref", "name"} or type(body["ref"]) is not str
            or not FINGERPRINT.fullmatch(body["ref"])):
        raise StorageError("escolha uma conta existente na janela do Studio")
    ref_key = window.ref_key
    name = _name(body["name"])
    choice = next((item for item in _candidates(storage, ref_key)
                   if hmac.compare_digest(item[0].get("ref", ""), body["ref"])), None)
    if not choice:
        raise StorageError("perfil ausente, já vinculado ou alterado. Atualize a lista de contas")
    public, path, physical = choice
    agent = public["agent"]
    exe = validate_executable(agent, candidates.get(agent))
    if not exe:
        raise StorageError("CLI oficial indisponível. Confira a instalação e o PATH")
    profile = hmac.digest(ref_key, body["ref"].encode(), "sha256").hex()[:32]
    row = {"agent": agent, "profile": profile, "identity": None, "name": name, "enabled": True,
           "default": False, "subscription_only": True, "external": {"path": str(path), "physical": physical}}
    aid = uuid.uuid4().hex
    with profile_lock.reserve(path, physical):
        before = _executable_stamp(exe)
        if not before:
            raise StorageError("cliente oficial indisponível")
        consent = window.account_consent([body, agent, physical, before], "\n".join([
            "Consultar a identidade e a assinatura no cliente oficial?",
            "O cliente pode criar ou atualizar arquivos no perfil durante a consulta.",
            consent_text.field("Perfil", public["label"]), consent_text.field("Agente", AGENTS[agent]["label"]),
            consent_text.field("Conta", name, limit=160, exact=True),
            consent_text.field("Executável", exe, limit=320, exact=True)]), consent_id)
        if not callable(consent):
            return consent
        status = probe(storage, row, exe)
        if status["state"] != "connected" or not status.get("_identity") or status.get("extra_credits_reported"):
            raise StorageError("o cliente oficial precisa confirmar uma identidade ativa sem uso adicional")
        row["identity"] = status["_identity"]
        identity_hint = status.pop("_identity_hint", row["identity"][:10])
        plan = _public_plan(status.get("plan"))
        stamp = status.get("_cli_stamp")
        with storage.stage_lock, _LOCK:
            data = _load(storage)
            _unique_name(data, name)
            if any(r.get("external", {}).get("physical") == physical
                   for r in data["accounts"].values()):
                raise StorageError("esse perfil ou nome já está em uso no Studio")
            if stamp != before or stamp != _executable_stamp(exe) or _external_path(row) != path:
                raise StorageError("o cliente oficial ou o perfil mudou. Confira a conta novamente")
            preview = consent([body, row, stamp, plan], "\n".join([
                "Vincular a conta com uso exclusivo da assinatura?",
                "Confirmo esta identidade e a cobrança adicional desativada no provedor.",
                consent_text.field("Perfil", public["label"]), consent_text.field("Agente", AGENTS[agent]["label"]),
                consent_text.field("Conta", name, limit=160, exact=True),
                consent_text.field("Identidade", identity_hint), consent_text.field("Plano", plan or "não informado")]))
            if preview:
                return {**preview, "agent": agent, "label": public["label"], "name": name, "plan": plan,
                        "subscription_only": True}
            row["declared_at"] = datetime.now(timezone.utc).isoformat()
            _remember_identity(storage, aid, status, adopted=row)
    with storage.stage_lock, _LOCK:
        return _public(storage, aid, _row(_load(storage), aid)), 201


def update(storage, account_id, body):
    if (not isinstance(body, dict) or set(body) != _OPTIONS
        or any(type(body[k]) is not bool for k in _OPTIONS - {"name"})
        or body["default"] and not body["enabled"]):
        raise StorageError("informe nome, estado, preferência e condição de cobrança da conta")
    with storage.stage_lock, _LOCK:
        data = _load(storage)
        row = _row(data, account_id)
        if _busy(_key(storage, account_id)) or profile_busy(storage, row):
            raise StorageError("aguarde a operação ativa desta conta antes de editar")
        if "external" in row and body["subscription_only"] and not row["subscription_only"]:
            raise StorageError("vincule novamente a conta externa para confirmar o uso exclusivo da assinatura")
        if body["default"]:
            for other in data["accounts"].values():
                if other["agent"] == row["agent"]:
                    other["default"] = False
        if body["subscription_only"] and not row["subscription_only"]:
            row["declared_at"] = datetime.now(timezone.utc).isoformat()
        elif not body["subscription_only"]:
            row.pop("declared_at", None)
        row.update({**body, "name": _unique_name(data, body["name"], exclude=account_id)})
        _save(storage, data)
        return _public(storage, account_id, row)


def codex_config():
    return ["-c", 'cli_auth_credentials_store="file"', "-c", 'forced_login_method="chatgpt"',
            "-c", 'model_provider="openai"', "-c", "check_for_update_on_startup=false"]


def _command(agent, exe, action):
    if agent == "codex":
        return [exe, *codex_config(), action]
    return [exe, "auth", action]


def _capture(exe_and_args, cwd, overrides, *, timeout=15):
    if overrides is None:  # --version não usa a conta
        env = env_for(Profile.TOOL, os.environ)
    else:
        env = env_for(Profile.AGENT, os.environ, overrides)
    if os.name == "nt":
        process = engine_process.start(exe_and_args, cwd, env)
        try:
            result = process.wait(timeout)
        finally:
            process.close()
        return subprocess.CompletedProcess(exe_and_args, result["exit_code"],
                                           result["stdout"].encode("utf-8"), result["stderr"].encode("utf-8"))
    # Preserve subprocess capture on platforms without Win32 Jobs.
    owner_guard.reject(exe_and_args)
    return subprocess.run(exe_and_args, cwd=cwd, env=env,
                          capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=timeout, check=False)


def _native(argv, cwd, overrides):
    env = env_for(Profile.AGENT, os.environ, overrides)
    if os.name != "nt":
        raise StorageError("a abertura do terminal oficial requer Windows")
    return engine_process.start(argv, cwd, env, console=True)


def _wait_console(key, agent, action, process):
    try:
        process.wait(900)
    except (OSError, TimeoutError):
        pass  # A terminal exit does not establish an authentication or quota result.
    finally:
        try:
            process.close()
        finally:
            with _LOCK:
                _LIVE.pop(key, None)
                _release_idle(key)
                if action == "login":
                    _SIGN_INS.discard(agent)


def _launch_console(key, agent, action, argv, cwd, env):
    # operate keeps the account reserved in _IN_USE until this handoff ends.
    process = _native(argv, cwd, env)
    try:
        with _LOCK:
            _LIVE[key] = action
        threading.Thread(target=_wait_console, args=(key, agent, action, process), daemon=True).start()
    except BaseException:
        with _LOCK:
            _LIVE.pop(key, None)
        process.close()
        raise


class _Rpc:
    """Only metadata RPCs, over a private stdio channel with a bounded response."""
    def __init__(self, process, *, supervised=False):
        self.process = process
        self.supervised = supervised
        self.lines = queue.Queue(maxsize=32)
        self.sequence = 0
        self.deadline = time.monotonic() + _CODEX_METADATA_TIMEOUT
        self._buffer = bytearray()
        self._interaction = None
        try:
            threading.Thread(target=self._read, daemon=True).start()
        except RuntimeError as exc:
            raise OSError("não foi possível iniciar a leitura do CLI oficial") from exc

    def _feed(self, data):
        self._buffer.extend(data)
        while (newline := self._buffer.find(b"\n")) >= 0:
            if newline > _CODEX_METADATA_FRAME:
                raise ValueError("resposta do Codex excede o tamanho suportado")
            self.lines.put_nowait(bytes(self._buffer[:newline]))
            del self._buffer[:newline + 1]
        if len(self._buffer) > _CODEX_METADATA_FRAME:
            raise ValueError("resposta do Codex excede o tamanho suportado")

    def _read(self):
        try:
            if self.supervised:
                self.process.wait(max(0, self.deadline - time.monotonic()), on_stdout=self._feed)
            else:
                while raw := self.process.stdout.readline(_CODEX_METADATA_FRAME + 1):
                    if not raw.endswith(b"\n"):
                        break
                    self.lines.put_nowait(raw)
        except engine_process.InteractionRequired as exc:
            self._interaction = exc
        except (OSError, queue.Full, RuntimeError, ValueError):
            pass
        finally:
            try:
                self.lines.put_nowait(None)
            except queue.Full:
                pass

    def send(self, msg):
        frame = json.dumps(msg).encode("ascii") + b"\n"
        if self.supervised:
            if self._interaction is not None:
                raise self._interaction
            self.process.write_stdin(frame)
        else:
            self.process.stdin.write(frame)
            self.process.stdin.flush()

    def request(self, method, params=None):
        self.sequence += 1
        request_id = self.sequence
        self.send({"method": method, "id": request_id, **({"params": params} if params is not None else {})})
        while time.monotonic() < self.deadline:
            raw = self.lines.get(timeout=max(0, self.deadline - time.monotonic()))
            if raw is None:
                break
            try:
                message = json.loads(raw)
            except RecursionError as exc:
                raise ValueError("resposta do Codex contém JSON inválido") from exc
            if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                result = message.get("result")
                return result if isinstance(result, dict) else {}
        if self._interaction is not None:
            raise self._interaction
        raise TimeoutError("resposta do Codex indisponível")


def _model_list(rpc):
    models = {}
    cursor = None
    seen_cursors = set()
    while True:
        result = rpc.request("model/list", {"limit": 100, "includeHidden": False,
                                             **({"cursor": cursor} if cursor else {})})
        data = result.get("data")
        if not isinstance(data, list):
            return None
        for row in data:
            model = row.get("model") if isinstance(row, dict) else None
            if not isinstance(model, str) or not MODEL.fullmatch(model) or row.get("hidden"):
                continue
            levels = row.get("supportedReasoningEfforts")
            efforts = list(dict.fromkeys(item["reasoningEffort"] for item in (levels if isinstance(levels, list) else [])
                       if isinstance(item, dict) and item.get("reasoningEffort") and valid_effort("codex", item["reasoningEffort"])))
            label = row.get("displayName")
            if not isinstance(label, str) or not 0 < len(label.strip()) <= 120 or not label.isprintable():
                label = model
            models[model] = {"id": model, "label": label, "efforts": efforts,
                             "default_effort": row.get("defaultReasoningEffort") if row.get("defaultReasoningEffort") in efforts else None,
                             **({"is_default": True} if row.get("isDefault") is True else {})}
        next_cursor = result.get("nextCursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            return list(models.values())
        if next_cursor in seen_cursors:
            return None
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def parse_codex_limits(result):
    buckets = result.get("rateLimitsByLimitId")
    windows = list(buckets.items()) if isinstance(buckets, dict) else []
    primary = result.get("rateLimits")
    if isinstance(primary, dict):
        windows.append((primary.get("limitId") or "codex", primary))
    limits, reached, extra = [], False, False
    listed = set()
    sample_at = datetime.now(timezone.utc).isoformat()
    for key, row in windows:
        if not isinstance(row, dict) or not isinstance(key, str) or not MODEL.fullmatch(key):
            continue
        reached |= bool(row.get("rateLimitReachedType"))
        credits = row.get("credits")
        extra |= isinstance(credits, dict) and (credits.get("hasCredits") is True or credits.get("unlimited") is True)
        for window in ("primary", "secondary"):
            info = row.get(window)
            percent = info.get("usedPercent") if isinstance(info, dict) else None
            if type(percent) not in (int, float) or not 0 <= percent <= 100:
                continue
            reached |= percent >= 100
            if (key, window) in listed:
                continue
            listed.add((key, window))
            limits.append({"label": key, "used_percent": percent,
                           "sample_at": sample_at,
                           "window_minutes": info.get("windowDurationMins") if type(info.get("windowDurationMins")) is int else None,
                           "resets_at": info.get("resetsAt") if type(info.get("resetsAt")) is int else None})
    return limits or None, reached, extra


def _public_plan(value):
    return value if isinstance(value, str) and MODEL.fullmatch(value) else None


def _read_codex_status(rpc):
    if not rpc.request("initialize", {"clientInfo": {"name": "lia_studio", "version": "0.1.0"}}):
        return {"state": "unavailable"}
    rpc.send({"method": "initialized", "params": {}})
    answer = rpc.request("account/read", {"refreshToken": False})
    account = answer.get("account")
    if "account" not in answer:
        return {"state": "unavailable"}
    if not isinstance(account, dict):
        return {"state": "disconnected"}
    if account.get("type") != "chatgpt" or answer.get("requiresOpenaiAuth") is not True:
        return {"state": "unsupported_auth"}
    status = {"state": "connected", "plan": _public_plan(account.get("planType")),
              "_subject": account.get("email")}
    try:
        status["models"] = _model_list(rpc)
    except engine_process.InteractionRequired:
        raise
    except (OSError, ValueError, queue.Empty):
        pass
    try:
        limits, reached, extra = parse_codex_limits(rpc.request("account/rateLimits/read"))
        status.update(limits=[{field: limit[field] for field in _LIMIT_FIELDS} for limit in limits] if limits else None,
                      _quota_sample_at=limits[0]["sample_at"] if limits else None, extra_credits_reported=extra)
        if reached:
            status["state"] = "limited"
    except engine_process.InteractionRequired:
        raise
    except (OSError, ValueError, queue.Empty):
        pass  # the login remains known if optional metadata is unavailable
    return status


def _codex_status(exe, cwd, overrides):
    env = env_for(Profile.AGENT, os.environ, overrides)
    argv = [exe, *codex_config(), "app-server", "--listen", "stdio://"]
    if os.name == "nt":
        process = engine_process.start(argv, cwd, env, stdin_pipe=True)
        try:
            return _read_codex_status(_Rpc(process, supervised=True))
        finally:
            process.close()
    # Outside Windows, the metadata RPC uses the platform's stdio pipes.
    owner_guard.reject(argv)
    with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            return _read_codex_status(_Rpc(process))
        finally:
            if process.poll() is None:
                process.terminate()


def _claude_status(exe, cwd, env):
    done = _capture([exe, "auth", "status"], cwd, env)
    info = json.loads(done.stdout)
    if not isinstance(info, dict) or type(info.get("loggedIn")) is not bool:
        return {"state": "unavailable"}
    actual = info.get("configDirectory")
    if not isinstance(actual, str) or os.path.normcase(os.path.normpath(actual)) != os.path.normcase(str(cwd)):
        return {"state": "unavailable"}
    if not info["loggedIn"]:
        return {"state": "disconnected"}
    if info.get("authMethod") != "claude.ai" or info.get("apiProvider") != "firstParty":
        return {"state": "unsupported_auth"}
    expiry = _auth_date(info.get("loginExpiresAt"))
    state = "expired" if expiry is not None and expiry <= datetime.now(timezone.utc) else "connected"
    return {"state": state, "plan": _public_plan(info.get("subscriptionType")),
            "login_expires_at": expiry.isoformat() if expiry is not None else None, "_subject": info.get("email")}


def probe(storage, row, exe):
    path = profile_path(storage, row["profile"], row=row)
    if not path.is_dir():
        return {"state": "disconnected"}
    try:
        read = _codex_status if row["agent"] == "codex" else _claude_status
        stamp = _executable_stamp(exe)
        status = read(exe, path, profile_overrides(storage, row))
        if stamp is not None:
            status["_cli_stamp"] = stamp
        subject = status.pop("_subject", None)
        if isinstance(subject, str) and 0 < len(subject.strip()) <= 320:
            status["_identity"] = hmac.digest(bytes.fromhex(row["profile"]), subject.strip().casefold().encode("utf-8"), "sha256").hex()
            if "external" in row and row["identity"] is None:
                match = re.fullmatch(r"([\w.+-]{1,2})[\w.+-]*@([\w.-]+)", subject.strip())
                if match:
                    status["_identity_hint"] = f"{match[1]}…@{match[2]}"
        return status
    except engine_process.InteractionRequired as exc:
        return {"state": "unavailable", "interaction": exc.code}
    except (OSError, ValueError, subprocess.SubprocessError, TimeoutError, queue.Empty) as exc:
        if getattr(exc, "winerror", None) == 740:
            return {"state": "unavailable", "interaction": "windows_elevation_required"}
        return {"state": "unavailable"}


def operate(storage, account_id, action, body, candidates):
    if (action not in ("status", "login", "logout", "remove", "inspect") or not isinstance(body, dict)
        or set(body) != {"confirm"} or body["confirm"] is not True):
        raise StorageError("confirme a operação da conta de agente")
    launched = False
    with storage.stage_lock, _LOCK:
        data = _load(storage)
        row = _row(data, account_id)
        key = _key(storage, account_id)
        if _busy(key):
            raise StorageError("aguarde o fechamento do terminal ou a execução ativa desta conta")
        agent = row["agent"]
        if "external" in row:
            if action in ("login", "logout"):
                raise StorageError("o perfil externo é gerenciado pelo cliente oficial. Remova apenas o vínculo")
            if action == "remove":
                del data["accounts"][account_id]
                _save(storage, data)
                _AUTH.pop(key, None)
                return {"removed": True}
        if action == "inspect" and not AGENTS[agent]["native"]:
            raise StorageError("consulte o catálogo e a franquia do Codex pelo botão Verificar")
        if action == "login" and agent in _SIGN_INS:
            raise StorageError("conclua a autenticação já aberta para este agente")
        _reserve_row(storage, key, row)
        if action == "login":
            _SIGN_INS.add(agent)
        _IN_USE.add(key)
    try:
        exe = find_executable(row["agent"], candidates)
        if action == "login":
            if not exe:
                raise StorageError("CLI oficial indisponível nesta máquina")
            if not row["enabled"]:
                raise StorageError("habilite a conta antes de abrir a autenticação")
            # Keep older sessions and credentials out of a reauthentication that may choose a different identity.
            previous_profile = row["profile"]
            previous = profile_path(storage, previous_profile)
            rotate_profile = previous.is_dir()  # The CLI may remove the directory on logout.
            if rotate_profile:
                if row["agent"] == "claude" and probe(storage, row, exe)["state"] == "unavailable":
                    raise StorageError("o Claude Code não confirmou o diretório de autenticação deste perfil")
                if _capture(_command(row["agent"], exe, "logout"), previous, profile_overrides(storage, row)).returncode != 0:
                    raise StorageError("o CLI não confirmou a desconexão do perfil anterior")
            with storage.stage_lock, _LOCK:
                data = _load(storage)
                row = _row(data, account_id)
                if row["profile"] != previous_profile or row["agent"] != agent:
                    raise StorageError("o perfil da conta mudou durante a autenticação")
                if rotate_profile:
                    row["profile"] = uuid.uuid4().hex
                row["identity"] = None
                row["subscription_only"] = False
                row.pop("declared_at", None)
                row.pop("last_verification", None)
                _save(storage, data)
                _AUTH.pop(key, None)
            path = profile_path(storage, row["profile"], create=True)
            with _LOCK:
                _reserve(key, path)
            if row["agent"] == "claude" and probe(storage, row, exe)["state"] != "disconnected":
                raise StorageError("o Claude Code não confirmou um perfil de autenticação independente")
            _launch_console(key, agent, "login", _command(agent, exe, "login"), path, profile_overrides(storage, row))
            launched = True
        elif action == "inspect":
            if not exe:
                raise StorageError("CLI oficial indisponível nesta máquina")
            observed = probe(storage, row, exe)
            if observed["state"] != "connected" or not row["identity"] or observed.get("_identity") != row["identity"]:
                raise StorageError("verifique a autenticação da conta Claude antes de abrir o cliente oficial")
            path = profile_path(storage, row["profile"])
            settings = {"disableAllHooks": True, "promptSuggestionEnabled": False, "autoContinueAtUsageLimit": False}
            argv = [exe, "--restricted", "--strict-mcp-config", "--tools", "", "--disallowedTools", "mcp__*",
                    "--settings", json.dumps(settings), "--permission-mode", "plan"]
            _launch_console(key, agent, "inspect", argv, path, profile_overrides(storage, row))
            return {"opened": True}
        elif action == "logout":
            path = profile_path(storage, row["profile"])
            if path.is_dir() and row["agent"] == "claude" and exe and probe(storage, row, exe)["state"] == "unavailable":
                raise StorageError("o Claude Code não confirmou o diretório de autenticação deste perfil")
            if path.is_dir() and (not exe or _capture(_command(row["agent"], exe, "logout"), path,
                                                       profile_overrides(storage, row)).returncode != 0):
                raise StorageError("o CLI não confirmou a desconexão desta conta")
            with storage.stage_lock, _LOCK:
                data = _load(storage)
                row = _row(data, account_id)
                row.update(profile=uuid.uuid4().hex, identity=None, subscription_only=False)
                row.pop("declared_at", None)
                row.pop("last_verification", None)
                _save(storage, data)
                _AUTH[key] = {"state": "disconnected"}
        elif action == "remove":
            path = profile_path(storage, row["profile"])
            if path.is_dir() and (not exe or probe(storage, row, exe)["state"] != "disconnected"):
                raise StorageError("desconecte a conta pelo CLI oficial antes de remover o cadastro")
            with storage.stage_lock, _LOCK:
                data = _load(storage)
                del data["accounts"][account_id]
                _save(storage, data)
                _AUTH.pop(key, None)
            return {"removed": True}
        elif exe:
            _remember_identity(storage, account_id, probe(storage, row, exe))
        else:
            with _LOCK:
                _AUTH[key] = {"state": "unavailable"}
        with storage.stage_lock, _LOCK:
            return _public(storage, account_id, _row(_load(storage), account_id))
    except (OSError, subprocess.SubprocessError) as exc:
        raise StorageError("não foi possível concluir a operação no CLI oficial") from exc
    finally:
        with _LOCK:
            _IN_USE.discard(key)
            _release_idle(key)
            if action == "login" and not launched:
                _SIGN_INS.discard(agent)


def acquire(storage, account_id, agent):
    key = _key(storage, account_id)
    with storage.stage_lock, _LOCK:
        row = _row(_load(storage), account_id)
        if row["agent"] != agent or not row["enabled"]:
            raise account_error("a conta está desabilitada ou pertence a outro agente")
        if not row["subscription_only"]:
            raise ExecutionBlocked("subscription_confirmation_required", "confirme na conta que o uso adicional está desativado no provedor")
        if _busy(key):
            raise ExecutionBlocked("account_busy", "esta conta tem uma autenticação ou execução ativa")
        _reserve_row(storage, key, row)
        _IN_USE.add(key)
        return row


def get_selection(storage, account_id, agent):
    with storage.stage_lock, _LOCK:
        row = _row(_load(storage), account_id)
        if row["agent"] != agent or not row["enabled"]:
            raise StorageError("escolha uma conta habilitada do agente selecionado")
        if issue := external_issue(row):
            raise StorageError(issue)
        return dict(row)


def default_account(storage, agent):
    with storage.stage_lock, _LOCK:
        return next((aid for aid, row in _load(storage)["accounts"].items()
                     if row["agent"] == agent and row["enabled"] and row["default"]), None)


def preparation_accounts(storage, agent, ids):
    """Report prerequisites saved in the Studio registry, without opening auth profiles."""
    with storage.stage_lock, _LOCK:
        rows = _load(storage)["accounts"]
        result = []
        for aid in sorted(set(ids)):
            row = rows.get(aid)
            if row is None or row["agent"] != agent:
                continue
            if not row["enabled"]:
                readiness = "account_disabled"
            elif not row["identity"]:
                readiness = "identity_unverified"
            elif not row["subscription_only"]:
                readiness = "subscription_confirmation_required"
            else:
                readiness = "authentication_check_at_launch"
            result.append({"name": row["name"], "readiness": readiness})
        return sorted(result, key=lambda item: item["name"].casefold())


def policy_accounts(storage, names):
    """Resolve exact labels, checking external directory metadata only."""
    with storage.stage_lock, _LOCK:
        accounts = _load(storage)["accounts"]
        selected = []
        for name in names:
            matches = [(aid, row) for aid, row in accounts.items() if row["name"].casefold() == name.casefold()]
            if not matches:
                raise FieldError("accounts", "a conta informada não está cadastrada", "nome de uma conta existente",
                                 "confira o nome em Contas e agentes")
            if len(matches) != 1:
                raise FieldError("accounts", "um nome não identifica uma conta única", "nomes cadastrados em Contas e agentes",
                                 "confira os nomes e renomeie contas duplicadas")
            aid, row = matches[0]
            if issue := external_issue(row):
                raise StorageError(issue)
            if not row["enabled"] or not row["subscription_only"] or not row["identity"]:
                raise FieldError("accounts", "a conta precisa estar habilitada, autenticada e limitada à assinatura",
                                 "perfil com identidade registrada e uso adicional desativado",
                                 "verifique e confirme a conta em Contas e agentes")
            selected.append((aid, dict(row)))
        return selected


def has_accounts(storage, agent):
    with storage.stage_lock, _LOCK:
        return any(row["agent"] == agent for row in _load(storage)["accounts"].values())


def release(storage, account_id):
    with _LOCK:
        key = _key(storage, account_id)
        _IN_USE.discard(key)
        _release_idle(key)


def check_execution(storage, account_id, row, exe):
    status = probe(storage, row, exe)
    _remember_identity(storage, account_id, status, enroll=False)
    if status.get("interaction") in ("windows_dialog_required", "windows_elevation_required"):
        raise ExecutionBlocked(status["interaction"], "o CLI oficial exige intervenção local do proprietário")
    if status["state"] == "limited":
        raise ExecutionBlocked("quota_reached", "a franquia da conta selecionada atingiu o limite")
    if status["state"] != "connected":
        raise ExecutionBlocked("account_authentication", "verifique a assinatura e a autenticação da conta selecionada")
    if not row["identity"] or status.get("_identity") != row["identity"]:
        raise ExecutionBlocked("identity_unverified", "o CLI não confirmou a identidade vinculada. Verifique ou reconecte a conta.")
    if row["agent"] == "codex" and (not status.get("limits") or status.get("extra_credits_reported")):
        raise ExecutionBlocked("included_quota_unconfirmed", "franquia incluída indisponível ou créditos adicionais detectados nesta conta")
    return status


def _remember_identity(storage, account_id, status, *, enroll=True, adopted=None):
    with storage.stage_lock, _LOCK:
        data = _load(storage)
        if adopted is not None:
            data["accounts"][account_id] = adopted
        row = _row(data, account_id)
        observed = status.get("_identity")
        remembered = row["identity"]
        if status["state"] == "connected" and not observed:
            status["state"] = "identity_unavailable"
        elif remembered and observed and observed != remembered:
            status["state"] = "identity_changed"
            row["subscription_only"] = False
        elif enroll and not remembered and observed:
            row.update(identity=observed, subscription_only=False)
        if not row["subscription_only"]:
            row.pop("declared_at", None)
        # The full probe stays in memory. Only the display summary belongs in the registry.
        expiry = _auth_date(status.get("login_expires_at"))
        models = status.get("models")
        limits = []
        for limit in status.get("limits") or ():
            if not isinstance(limit, dict):
                continue
            projected = {field: limit.get(field) for field in _LIMIT_FIELDS}
            if _valid_limit(projected):
                limits.append(projected)
        row["last_verification"] = {
            "state": status["state"],
            "plan": _public_plan(status.get("plan")),
            "login_expires_at": expiry.isoformat() if expiry is not None else None,
            "model_count": len(models) if isinstance(models, list) else None,
            "limits": limits or None,
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        _save(storage, data)
        _AUTH[_key(storage, account_id)] = status
        # A prova derivada é dispensável para a autenticação e nunca contém a franquia.
        from . import coordination_profiles
        try:
            coordination_profiles.remember_catalog(storage, account_id, data["accounts"], status)
        except (OSError, StorageError):
            pass  # A verificação agora difere da prova antiga. A seleção fica bloqueada.


def confirm_identity(storage, account_id, row, exe):
    status = probe(storage, row, exe)
    _remember_identity(storage, account_id, status, enroll=False)
    return bool(row["identity"] and status.get("_identity") == row["identity"])
