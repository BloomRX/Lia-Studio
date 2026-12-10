"""Closed Unreal operations for a scoped worker while its provider turn is active."""
from __future__ import annotations

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep

from . import (agent_runtime as runtime, engine_process, godot, resource_admission, snapshot_git,
               unreal_adapter, unreal_mcp, unreal_plugins, unreal_preflight)
from .storage import StorageError

_ERROR = re.compile(r"\b(?:fatal|error|erro|failed|falhou)\b", re.IGNORECASE)
_DIAGNOSTIC = re.compile(r"\b(?:warning|aviso|advertência|(?:C|LNK|MSB|CS|RC)\d{4,5})\b", re.IGNORECASE)
_SOURCE_ERROR = re.compile(r"\b(?:error|erro)\s+C[24]\d{3}\s*:", re.IGNORECASE)
_TOOLS = {
    "lia_unreal_status": (None, "Consulte a instalação e os targets Unreal do worktree.", {}),
    "lia_unreal_build": ("build", "Compile a edição em um snapshot local e consulte os diagnósticos.",
                         {"target": {"type": "string", "description": "Target Editor declarado no projeto."}}),
    "lia_unreal_test": ("test", "Execute Automation no snapshot que tem build aprovado pelo adapter.",
                        {"test_filter": {"type": "string", "description": "Filtro de teste Automation."}}),
}


def supervisor_supports_worker_code() -> bool:
    """Job Objects supervise processes. Worker code needs separately verified containment."""
    return False


def definitions(actions, prepared_inputs=None):
    actions = tuple(actions) if prepared_inputs is not None or supervisor_supports_worker_code() else ()
    return [{"type": "function", "name": name, "description": note, "inputSchema": {"type": "object", "properties": fields,
             "required": list(fields), "additionalProperties": False}}
            for name, (action, note, fields) in _TOOLS.items() if action is None or action in actions]


def _temporary_git(cwd, index, *args):
    result = snapshot_git.command(cwd, *args, index=index, timeout=90)
    if result.returncode:
        raise StorageError("o Git recusou a criação do snapshot da edição")
    return result.stdout


def _tree(storage_path, cwd, base, write_paths):
    allowed = set(map(runtime._path_key, write_paths))
    with TemporaryDirectory(prefix=".validation-index-", dir=storage_path) as folder:
        index = Path(folder) / "index"
        _temporary_git(cwd, index, "read-tree", base)
        _temporary_git(cwd, index, "add", "-A", "--", ".", f":(exclude,top,literal){runtime.ENGINE_REQUEST_FILE}")
        names = _temporary_git(cwd, index, "diff", "--cached", "--no-renames", "--name-only", "-z", base)
        for raw in names.split(b"\0"):
            if raw and runtime._path_key(raw.decode("utf-8")) not in allowed:
                raise StorageError("a edição contém arquivos fora do escopo autorizado para validar")
        return _temporary_git(cwd, index, "write-tree").decode("ascii").strip()


def _summary(run, cwd, *, reused=False):
    result = run.get("result") or {}
    log = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
    errors, warnings = {}, {}
    for line in log.splitlines():
        line = line.replace(str(cwd), ".").strip()
        error = _ERROR.search(line)
        match = error or _DIAGNOSTIC.search(line)
        if match:
            messages = errors if error else warnings
            if len(messages) < 10:
                start = max(0, match.start() - 100) if len(line) > 350 else 0
                messages.setdefault(("…" if start else "") + line[start:start + 349], None)
    return {"ok": run["status"] == "completed", "run_id": run["id"], "action": run["action"],
            "state": run["status"], "code": result.get("code"), "exit_code": result.get("exit_code"),
            "validation": result.get("validation_status"), "diagnostics": [*errors, *warnings][:10], "reused": reused,
            "automation": result.get("automation")}


def _private_directory(path):
    godot._local_path(path.parent)
    if not os.path.lexists(path):
        path.mkdir(exist_ok=True)
    if not godot._local_path(path).is_dir():
        raise StorageError("o diretório de snapshots da Unreal é inválido")


def _clean_snapshot(path, commit):
    path = godot._local_path(path)
    if not godot._local_path(path / ".git").is_file():
        raise StorageError("o snapshot Unreal não é um worktree de validação")
    if (runtime._git_out(path, "rev-parse", "HEAD") != commit
            or snapshot_git.output(path, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none")):
        raise StorageError("o snapshot de validação Unreal foi alterado")


def _descriptor(cwd):
    projects = sorted(godot._local_path(cwd).glob("*.uproject"))
    if len(projects) != 1:
        raise StorageError("o worktree deve conter exatamente um descritor Unreal na raiz")
    return godot._local_path(projects[0])


def _prepared_project(descriptor):
    project, _ = unreal_plugins._read_descriptor(descriptor, ".uproject")
    root = descriptor.parent
    plugins = project.get("Plugins", [])
    if (project.get("DisableEnginePluginsByDefault") is not True
            or not isinstance(plugins, list)
            or any(type(plugin) is not dict or plugin.get("Enabled") is not False for plugin in plugins)
            or any(project.get(name) for name in ("AdditionalPluginDirectories", "AdditionalRootDirectories"))
            or any(os.path.lexists(root / name) for name in ("Plugins", "Mods"))):
        raise StorageError("a receita Unreal contida exige um projeto sem plugins habilitados ou diretórios adicionais")
    return project


def discover_prepared_inputs(workspace, base):
    """Discover inputs for a versioned project. Launch still requires the authorized private snapshot."""
    if os.name != "nt":
        return None
    from . import unreal_worker_inputs

    try:
        descriptor = _descriptor(workspace)
        project = _prepared_project(descriptor)
        entries = runtime._git_entries(workspace, base, [descriptor.name], guarded=True)
        if not entries.get(descriptor.name, b"").startswith((b"100644 blob ", b"100755 blob ")):
            return None
        install = unreal_adapter._install_for(str(project.get("EngineAssociation", "")), unreal_adapter.discover_installs())
        return None if install is None else unreal_worker_inputs.discover(install)
    except (OSError, ValueError, StorageError):
        return None


def _same_attempt(run, record, descriptor, commit):
    result = run.get("result") or {}
    source = result.get("source_provenance") or {}
    start = (source.get("start") or {}).get("git") or {}
    return (result.get("agent_run_id") == record["id"]
            and result.get("technical_approval") == record["execution_policy"].get("authority_id")
            and (run["module_id"], run["task_id"]) == (record["module_id"], record["task_id"])
            and Path(run["uproject"]) == descriptor and start.get("commit") == commit)


def _latest_attempts(runs):
    latest = {}
    for run in runs:
        name = run["test_filter"] if run["action"] == "test" else run["target"]
        key = (run["action"], run["configuration"], name)
        latest.pop(key, None)
        latest[key] = run
    return latest.values()


def _verified_run(run, record, storage_path, descriptor, commit):
    result = run.get("result") or {}
    source = result.get("source_provenance") or {}
    checkpoints = [(source.get(point) or {}).get("git") or {} for point in ("start", "finish")]
    return (run.get("finished_at") is not None and run.get("status") == "completed" and result.get("exit_code") == 0
            and result.get("worker_editor_evidence") is True
            and (not record["execution_policy"].get("unreal_contained") or result.get("containment") == "appcontainer")
            and _same_attempt(run, record, descriptor, commit) and source.get("comparison") == "matching_clean_checkpoints"
            and all(git.get("commit") == commit and git.get("branch") is None and git.get("dirty") is False
                    for git in checkpoints)
            and (result.get("validation_status") == "passed" if run["action"] == "test"
                 else bool((result.get("editor_artifacts") or {}).get("sha256")))
            and unreal_adapter.run_evidence(run, storage_path)["integrity"] == "intact")


def final_evidence(storage, pid, record, cwd):
    """Match intact terminal evidence to the staged delivery and its detached worktree."""
    tree = runtime._git_out(cwd, "write-tree")
    required = record["execution_policy"]["engine_actions"]
    storage_path = storage.project_path(pid)
    verified_snapshot = {}
    attempts = []
    for run in unreal_adapter.list_runs(storage, pid):
        result = run.get("result") or {}
        provenance = result.get("source_provenance") or {}
        commit = ((provenance.get("start") or {}).get("git") or {}).get("commit")
        action = run["action"]
        if record["execution_policy"].get("unreal_contained"):
            engine = Path(provenance.get("engine_root") or ".")
            if engine.name != "ue" or engine.parent.parent != storage_path / "unreal_worker":
                continue
            snapshot = unreal_adapter.worker_snapshot(engine.parent, record["id"], tree)
            legacy = engine.parent / "work" / record["id"] / tree / "project"
            if Path(run["uproject"]).parent == legacy:
                snapshot = legacy
        else:
            snapshot = storage_path / "agent_validation_worktrees" / record["id"] / tree
        if (result.get("agent_run_id") != record["id"] or action not in required
                or not isinstance(commit, str) or not unreal_adapter.GIT_COMMIT.fullmatch(commit)
                or Path(run["uproject"]).parent != snapshot
                or not _same_attempt(run, record, Path(run["uproject"]), commit)):
            continue
        identity = (snapshot, commit)
        if identity not in verified_snapshot:
            try:
                _clean_snapshot(snapshot, commit)
                verified_snapshot[identity] = runtime._git_out(snapshot, "rev-parse", "HEAD^{tree}") == tree
            except StorageError:
                verified_snapshot[identity] = False
        if verified_snapshot[identity]:
            attempts.append(run)
    builds, tests, blocked = {}, [], set()
    for run in _latest_attempts(attempts):
        commit = run["result"]["source_provenance"]["start"]["git"]["commit"]
        if not _verified_run(run, record, storage_path, Path(run["uproject"]), commit):
            blocked.add(run["action"])
        elif run["action"] == "build":
            builds[run["id"]] = run
        else:
            tests.append(run)
    found = {"build": next(reversed(builds))} if builds and "build" not in blocked else {}
    valid_tests = []
    for test in tests:
        result = test["result"]
        prerequisite = result.get("build_prerequisite") or {}
        build_id = prerequisite.get("id")
        build = builds.get(build_id)
        if (build and test["engine_version"] == build["engine_version"]
                and prerequisite.get("editor_artifacts_sha256") == build["result"]["editor_artifacts"]["sha256"]
                and all(result["source_provenance"].get(key) == build["result"]["source_provenance"].get(key)
                        for key in ("engine_root", "engine_changelist"))):
            valid_tests.append((build_id, test["id"]))
    if found and valid_tests and len(valid_tests) == len(tests) and "test" not in blocked:
        build_id, test_id = valid_tests[-1]
        found.update(build=build_id, test=test_id)
    missing = [action for action in required if action not in found]
    return {"status": "pending" if missing else "verified", "git_tree": tree, "evidence": found, "missing": missing}


class WorkerEngine:
    def __init__(self, storage, pid, record, authority, authorize, *, prepared_inputs=None):
        self.storage, self.pid = storage, pid
        self.record, self.authority, self.authorize = record, authority, authorize
        self.cwd = Path(record["cwd"])
        self.dir = storage.project_path(pid)
        self.snapshot_root = self.dir / "agent_validation_worktrees" / record["id"]
        self.actions = tuple(action for action in authority["scope"]["engine_actions"] if action in ("build", "test"))
        self.prepared_inputs = prepared_inputs
        self._prepared_root = None
        self._snapshots = {}
        self._snapshot_lock = Lock()
        self._input_lock = Lock()
        self._input_sample = None
        self._input_started = None
        self._admission_wait_ms = 0
        self._admission_started = None
        self._admission_reason = None

    def admission_observation(self):
        with self._input_lock:
            elapsed = self._admission_wait_ms
            if self._admission_started is not None:
                elapsed += round((monotonic() - self._admission_started) * 1000)
            return {"waiting": self._admission_started is not None, "elapsed_ms": elapsed,
                    "reason": self._admission_reason}

    def _wait_for_admission(self, action, is_cancelled, busy):
        # The provider tool remains pending. Its existing cancellation and turn deadline apply.
        started = monotonic()
        try:
            while True:
                if not resource_admission.can_wait(action, busy.pressure):
                    raise busy
                with self._input_lock:
                    self._admission_started = started
                    self._admission_reason = str(busy)
                with self.storage.stage_lock:
                    self._check_active(is_cancelled)
                    self.authorize(runtime._load_config(self.storage, self.pid))
                sleep(1)
                self._check_active(is_cancelled)
                try:
                    resource_admission.check(action)
                    return
                except resource_admission.Busy as exc:
                    busy = exc
        finally:
            with self._input_lock:
                if self._admission_started is not None:
                    self._admission_wait_ms += round((monotonic() - started) * 1000)
                    self._admission_started = None

    def input_observation(self):
        with self._input_lock:
            if self._input_sample is None:
                return None
            sample = self._input_sample.copy()
            if self._input_started is not None:
                sample["elapsed_ms"] = round((monotonic() - self._input_started) * 1000)
            return sample

    def _prepare_inputs(self, is_cancelled):
        started = monotonic()
        with self._input_lock:
            self._input_started = started
            self._input_sample = {"stage": "locating_inputs", "state": "active"}

        def progress(stage, count, total_files, processed_bytes, total_bytes):
            with self._input_lock:
                self._input_sample.update(stage=stage, files_processed=count, files_total=total_files,
                                          bytes_processed=processed_bytes, bytes_total=total_bytes)

        state = "failed"
        try:
            root = self.prepared_inputs.prepare(self.dir, is_cancelled, progress=progress)
            if root.parent != self.dir / "unreal_worker":
                raise StorageError("a cópia Unreal preparada está fora do armazenamento do projeto")
            state = "ready"
            return root
        finally:
            if state == "failed" and is_cancelled():
                state = "cancelled"
            with self._input_lock:
                self._input_sample.update(state=state, elapsed_ms=round((monotonic() - started) * 1000))
                self._input_started = None

    def _project_status(self):
        descriptor = _descriptor(self.cwd)
        project, _digest = unreal_plugins._read_descriptor(descriptor, ".uproject")
        install = unreal_adapter._install_for(str(project.get("EngineAssociation", "")), unreal_adapter.discover_installs())
        targets = []
        source = descriptor.parent / "Source"
        if os.path.lexists(source):
            source = godot._local_path(source)
            targets = sorted(path.name.removesuffix(".Target.cs") for path in source.glob("*.Target.cs")
                             if godot._local_path(path).is_file())
        supported = self.prepared_inputs is not None or supervisor_supports_worker_code()
        return {"ok": bool(install), "engine_version": install["version"] if install else None,
                "targets": targets[:20], "actions": list(self.actions) if supported else [], "worker_code_supported": supported}

    def _snapshot_commit(self):
        policy = self.record["execution_policy"]
        base = policy["base_commit"]
        godot._local_path(self.dir)
        godot._local_path(self.cwd)
        if not runtime._matching_worktree(self.cwd, base, self.record["branch"]):
            raise StorageError("a branch ou revisão base da edição mudou")
        tree = _tree(self.dir, self.cwd, base, policy["write_paths"])
        if not unreal_adapter.GIT_COMMIT.fullmatch(tree):
            raise StorageError("a árvore Git do snapshot Unreal é inválida")
        if self._prepared_root is None:
            path = revision_dir = self.snapshot_root / tree
        else:
            path = unreal_adapter.worker_snapshot(self._prepared_root, self.record["id"], tree)
            revision_dir = path.parent
        if tree in self._snapshots:
            commit = self._snapshots[tree]
            _clean_snapshot(path, commit)
            return path, commit
        for folder in (self.snapshot_root.parent, self.snapshot_root):
            _private_directory(folder)
        if os.path.lexists(revision_dir):
            raise StorageError("já existe um worktree não reconhecido para o snapshot Unreal")
        if self._prepared_root is not None:
            _private_directory(revision_dir)
        commit = runtime._git_out(self.cwd, "-c", "commit.gpgSign=false", "-c", "user.name=Lia Studio", "-c",
                                  "user.email=studio@lia.local", "commit-tree", tree, "-p", base,
                                  "-m", "Snapshot de validação do worker")
        snapshot_git.output(self.cwd, "worktree", "add", "--detach", str(path), commit)
        _clean_snapshot(path, commit)
        self._snapshots[tree] = commit
        return path, commit

    def _runs(self, commit, installation, descriptor):
        eligible = []
        for run in unreal_adapter.list_runs(self.storage, self.pid):
            result = run.get("result") or {}
            source = result.get("source_provenance") or {}
            if (run["action"] in self.actions and run["engine_version"] == installation["version"]
                    and Path(source.get("engine_root") or ".") == Path(installation["root"])
                    and source.get("engine_changelist") == installation.get("changelist")
                    and _same_attempt(run, self.record, descriptor, commit)):
                eligible.append(run)
        return eligible

    def _repeated_compile_error(self, attempts, target, snapshot):
        recent = [row for row in attempts if row["action"] == "build" and row["target"] == target
                  and row["configuration"] == "Development"][-2:]
        if len(recent) < 2:
            return None
        errors = []
        for row in recent:
            result = row.get("result") or {}
            source = result.get("source_provenance") or {}
            if (row["status"] != "failed" or not row["finished_at"] or result.get("code") != "exit_nonzero"
                    or result.get("truncated") or source.get("comparison") != "matching_clean_checkpoints"):
                return None
            details = unreal_adapter.get_run(self.storage, self.pid, row["id"])
            log = details["result"]["stdout"] + "\n" + details["result"]["stderr"]
            errors.append(tuple(line.strip() for line in log.splitlines() if _SOURCE_ERROR.search(line)))
        if errors[0] and errors[0] == errors[1]:
            return {**_summary(details, snapshot, reused=True), "code": "unchanged_compiler_diagnostic",
                    "previous_run_id": recent[0]["id"],
                    "message": "Duas compilações desta revisão retornaram o mesmo diagnóstico. Corrija o código antes de repetir."}
        return None

    def _check_active(self, is_cancelled):
        if is_cancelled() or runtime._process_for(self.storage, self.pid, self.record) is None:
            raise StorageError("o turno do worker encerrou")

    def _start(self, name, arguments, is_cancelled):
        with self.storage.stage_lock:
            self._check_active(is_cancelled)
            self.authorize(runtime._load_config(self.storage, self.pid))
        action, _, fields = _TOOLS[name]
        if not isinstance(arguments, dict) or arguments.keys() != fields.keys() or any(type(v) is not str for v in arguments.values()):
            raise StorageError("argumentos da operação Unreal inválidos")
        if action is None:
            status = self._project_status()
            with self.storage.stage_lock:
                self._check_active(is_cancelled)
                self.authorize(runtime._load_config(self.storage, self.pid))
            return status, None
        if action not in self.actions:
            raise StorageError("operação Unreal fora da autoridade do worker")
        if self.prepared_inputs is None and not supervisor_supports_worker_code():
            raise StorageError("o supervisor atual não oferece isolamento verificado para executar código do worker")
        if self.record["execution_policy"].get("unreal_contained") and self.prepared_inputs is None:
            raise StorageError("a execução exige a preparação contida da Unreal")
        pattern = unreal_adapter.SAFE if action == "build" else unreal_adapter.FILTER
        if not pattern.fullmatch(next(iter(arguments.values()))):
            raise StorageError("target ou filtro da Unreal inválido")
        if action == "build" and not arguments["target"].endswith("Editor"):
            raise StorageError("escolha um target Editor declarado no projeto")
        with self._snapshot_lock:
            self._check_active(is_cancelled)
            if self.prepared_inputs is not None and self._prepared_root is None:
                root = self._prepare_inputs(is_cancelled)
                self._prepared_root = root
                self.snapshot_root = root / "work"
                self._check_active(is_cancelled)
            snapshot, commit = self._snapshot_commit()
        descriptor = _descriptor(snapshot)
        prepared = {}
        if self._prepared_root is not None:
            project = _prepared_project(descriptor)
            install = self.prepared_inputs.installation(self._prepared_root)
            if unreal_adapter._install_for(str(project.get("EngineAssociation", "")), [install]) is None:
                raise StorageError("o snapshot requer outra instalação da Unreal")
            prepared["prepared_root"] = self._prepared_root
            if action == "build":
                prepared["prepared_build"] = self.prepared_inputs.build(self._prepared_root, snapshot.parent, snapshot)
        else:
            install = unreal_adapter.inspect_project(str(descriptor))["engine"]
        if not install:
            raise StorageError("instalação Unreal indisponível para o snapshot")
        with self.storage.stage_lock:
            self._check_active(is_cancelled)
            self.authorize(runtime._load_config(self.storage, self.pid))
            extra = {}
            attempts = self._runs(commit, install, descriptor)
            if action == "build":
                previous = self._repeated_compile_error(attempts, arguments["target"], snapshot)
                if previous is not None:
                    self._check_active(is_cancelled)
                    return previous, None
            runs = [run for run in _latest_attempts(attempts)
                    if _verified_run(run, self.record, self.dir, descriptor, commit)]
            if action == "build":
                for item in reversed(runs):
                    if item["action"] == "build" and item["target"] == arguments["target"]:
                        cached = unreal_adapter.get_run(self.storage, self.pid, item["id"])
                        if _verified_run(cached, self.record, self.dir, descriptor, commit):
                            self._check_active(is_cancelled)
                            return _summary(cached, snapshot, reused=True), None
            if action == "test":
                build = next((item for item in reversed(runs) if item["action"] == "build"), None)
                if build is None:
                    raise StorageError("compile primeiro o snapshot atual com o target Editor e evidência íntegra")
                extra["build_run_id"] = build["id"]
                for item in reversed(runs):
                    prerequisite = (item.get("result") or {}).get("build_prerequisite") or {}
                    if (item["action"] == "test" and item.get("test_filter") == arguments["test_filter"]
                            and prerequisite.get("id") == build["id"]
                            and prerequisite.get("editor_artifacts_sha256") == build["result"]["editor_artifacts"]["sha256"]):
                        cached = unreal_adapter.get_run(self.storage, self.pid, item["id"])
                        if not _verified_run(cached, self.record, self.dir, descriptor, commit):
                            continue
                        self._check_active(is_cancelled)
                        return _summary(cached, snapshot, reused=True), None

        def authorize_launch():
            self._check_active(is_cancelled)
            self.authorize(runtime._load_config(self.storage, self.pid))
            _clean_snapshot(snapshot, commit)
            self._check_active(is_cancelled)

        while True:
            try:
                resource_admission.check(action)
                run = unreal_adapter.run(self.storage, self.pid, {**arguments, **extra, "action": action, "confirm": True,
                        "uproject": str(descriptor), "module_id": self.record["module_id"], "task_id": self.record["task_id"]},
                        installs=[install], agent_run_id=self.record["id"], approved_worktree=snapshot,
                        technical_approval=self.authority["id"], worker_editor_evidence=True,
                        authorize_launch=authorize_launch, is_cancelled=is_cancelled, **prepared)
                break
            except resource_admission.Busy as busy:
                self._wait_for_admission(action, is_cancelled, busy)
        return None, (run["id"], snapshot, descriptor, commit)

    def __call__(self, name, arguments, is_cancelled):
        try:
            operation = name.removeprefix("lia_unreal_")
            if operation in ("list_tags", "list_plugins", "add_tag"):
                from . import headless
                self._check_active(is_cancelled)
                if (operation not in self.record["execution_policy"].get("editor_operations", [])
                        or not isinstance(arguments, dict) or "operation" in arguments):
                    raise StorageError("a ferramenta MCP não foi concedida nesta execução")
                while True:
                    try:
                        run = headless.editor_operation(self.storage, self.pid, self.record["id"],
                                                        dict(arguments, operation=operation), is_cancelled=is_cancelled)
                        break
                    except resource_admission.Busy as busy:
                        self._wait_for_admission("editor", is_cancelled, busy)
                if operation == "add_tag":
                    return {"ok": True, **run}
                report = run["result"]["tag_read" if operation == "list_tags" else "plugin_observation"]
                entries = report["tags" if operation == "list_tags" else "enabled"]
                return {"ok": True, "run_id": run["id"], "count": report["count"], "items": entries[:64],
                        "truncated": report["count"] > len(entries[:64])}
            immediate, operation = self._start(name, arguments, is_cancelled)
            if immediate is not None:
                return immediate
            rid, snapshot, descriptor, commit = operation
        except resource_admission.Busy as exc:
            return {"ok": False, "code": "resource_pressure", "message": str(exc), "pressure": exc.pressure}
        except unreal_preflight.LiveCodingActive as exc:
            return {"ok": False, "code": "unreal_live_coding_active", "message": str(exc)}
        except engine_process.InteractionRequired as exc:
            return {"ok": False, "code": exc.code}
        except unreal_mcp.EditorModal as exc:
            return {"ok": False, "code": "unreal_editor_dialog_required", "message": str(exc)}
        except (KeyError, OSError, ValueError, StorageError) as exc:
            return {"ok": False, "code": "engine_operation_blocked",
                    "message": str(exc) if isinstance(exc, StorageError) else "não foi possível preparar a operação Unreal"}
        cancellation_requested = False
        while True:
            run = unreal_adapter.get_run(self.storage, self.pid, rid)
            if run["status"] == "interrupted":
                return {"ok": False, "code": "engine_supervision_interrupted", "run_id": rid}
            if run["finished_at"]:
                if run["status"] == "completed" and not _verified_run(run, self.record, self.dir, descriptor, commit):
                    return {"ok": False, "code": "engine_evidence_unavailable", "run_id": rid}
                return _summary(run, snapshot)
            if is_cancelled() and not cancellation_requested:
                cancellation_requested = True
                try:
                    unreal_adapter.cancel(self.storage, self.pid, rid, {"confirm": True})
                except StorageError:
                    pass  # The process may have ended while the cancellation was requested.
            sleep(.15)
