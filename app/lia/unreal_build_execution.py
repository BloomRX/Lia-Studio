"""Supervise an internal UnrealBuildTool export and its validated replay.

The caller must own an exclusive prepared workspace, build the official export
command, and keep the AppContainer profile open until this handle is closed.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from threading import Lock
import time

from .env_contract import ChildEnv, Profile as EnvProfile, require_child_env
from . import engine_process, godot
from .storage import StorageError, _root_key, _validate_root
from .unreal_build_plan import _BuildPlanScope, _prepare_replay, _read_instructions, _writable_output
from .windows_appcontainer import Profile


_LOG_LIMIT = 256 * 1024  # bytes per stream across the entire execution
_OMITTED = b"\n[saida intermediaria omitida]\n"
_EXPORT_FLAG = "-writeoutdatedactions"
_TARGET_NAME = re.compile(r"[A-Za-z0-9_.+\-]{1,128}\Z")


class BuildInputError(ValueError):
    """The contained build produced an unsupported graph or invalid output."""


@dataclass(frozen=True)
class TargetQuery:
    """Studio-owned QueryTargets command and its fresh Intermediate output."""

    argv: tuple[str, ...]
    candidate: Path
    target: str


class _Log:
    def __init__(self):
        self.data = bytearray()
        self.truncated = False

    def append(self, block: bytes):
        self.data.extend(block)
        if len(self.data) > _LOG_LIMIT:
            head = _LOG_LIMIT // 2
            self.data[head:-(_LOG_LIMIT - head - len(_OMITTED))] = _OMITTED
            self.truncated = True

    def text(self):
        return self.data.decode("utf-8", errors="replace")


def _remaining(deadline):
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("tempo limite da execução composta Unreal excedido")
    return remaining


class UnrealBuildExecution:
    """A one-shot EngineProcess-like handle without a background worker of its own."""

    def __init__(self, export_argv: list[str], plan_path: Path, scope: _BuildPlanScope, *,
                 profile: Profile, env: ChildEnv, memory_limit_bytes: int,
                 target_query: TargetQuery | None = None):
        env = require_child_env(env)
        if profile is None or env.profile is not EnvProfile.BUILD or type(memory_limit_bytes) is not int or memory_limit_bytes <= 0:
            raise ValueError("o build composto exige perfil, ambiente explícito e limite de memória")
        if len(export_argv) < 3 or any(type(arg) is not str or "\x00" in arg for arg in export_argv):
            raise ValueError("informe os argumentos da exportação oficial do UBT")
        self._argv = tuple(export_argv)
        self._plan = plan_path
        self._scope = scope
        self._profile = profile
        self._env = env
        self._memory_limit_bytes = memory_limit_bytes
        self._target_query = target_query
        self._project_key = _root_key(scope.project) if target_query is not None else None
        self._lock = Lock()
        self._wait_lock = Lock()
        self._cancelled = False
        self._child = None
        self._result = None
        self._error = None
        self._cleanup_error = None
        self._stdout, self._stderr = _Log(), _Log()
        self._child_usage = []
        self._final_usage = None

    def _check_export(self):
        engine, work = (godot._local_path(path) for path in (self._scope.engine, self._scope.work))
        if (not engine.is_dir() or not work.is_dir() or engine.is_relative_to(work) or work.is_relative_to(engine)
                or self._plan.suffix.casefold() != ".json"
                or not godot._local_path(self._plan.parent).is_dir() or os.path.lexists(self._plan)):
            raise ValueError("a exportação UBT exige um arquivo novo na área de trabalho preparada")
        _writable_output(str(self._plan), work)
        dotnet, ubt = (godot._local_path(Path(arg)) for arg in self._argv[:2])
        if (dotnet != self._scope.dotnet or ubt != self._scope.ubt or engine not in dotnet.parents or engine not in ubt.parents
                or dotnet.name.casefold() != "dotnet.exe" or ubt.name.casefold() != "unrealbuildtool.dll"
                or not dotnet.is_file() or not ubt.is_file()):
            raise ValueError("a exportação deve usar o UBT e o dotnet da engine preparada")
        options = [arg.partition("=") for arg in self._argv[2:] if arg.partition("=")[0].casefold() == _EXPORT_FLAG]
        if len(options) != 1 or not options[0][1] or Path(options[0][2]) != self._plan:
            raise ValueError("o caminho de exportação UBT precisa ser o plano interno autorizado")

    def _check_target_query(self, query, destination):
        if (not isinstance(query.argv, tuple) or len(query.argv) < 3
                or any(type(arg) is not str or "\x00" in arg for arg in query.argv)
                or query.argv[:2] != (str(self._scope.dotnet), str(self._scope.ubt))):
            raise ValueError("QueryTargets exige o dotnet e o UBT da engine preparada")
        if not isinstance(query.target, str) or not _TARGET_NAME.fullmatch(query.target) or query.target != self._argv[2]:
            raise ValueError("QueryTargets exige o mesmo target autorizado no build")
        candidate = query.candidate
        if (candidate.parent != destination.parent or candidate == destination or candidate.suffix.casefold() != ".json"
                or os.path.lexists(candidate)):
            raise ValueError("QueryTargets exige um candidato JSON novo em Intermediate")
        for path in (candidate, destination):
            _writable_output(str(path), self._scope.project)

        options = {}
        for arg in query.argv[2:]:
            key, _, value = arg.partition("=")
            key = key.casefold()
            if key in ("-mode", "-project", "-output"):
                if key in options or not value:
                    raise ValueError("QueryTargets recebeu opções duplicadas ou incompletas")
                options[key] = value
        if options.get("-mode", "").casefold() != "querytargets" or Path(options.get("-output", "")) != candidate:
            raise ValueError("QueryTargets exige o modo e o candidato autorizados")
        descriptor = godot._local_path(Path(options.get("-project", "")))
        if descriptor.parent != self._scope.project or descriptor.suffix.casefold() != ".uproject" or not descriptor.is_file():
            raise ValueError("QueryTargets exige o descritor do snapshot atual")

    def _validate_target_cache(self, query):
        candidate, raw = _read_instructions(query.candidate, query.candidate.parent, ".json")
        data = json.loads(raw)
        targets = data.get("Targets") if isinstance(data, dict) else None
        if not isinstance(targets, list) or not targets:
            raise ValueError("QueryTargets não gerou uma lista de targets")
        seen = set()
        expected = self._scope.project / "Source" / f"{query.target}.Target.cs"
        editor_found = False
        for target in targets:
            name = target.get("Name") if isinstance(target, dict) else None
            if (not isinstance(name, str) or not _TARGET_NAME.fullmatch(name) or name.casefold() in seen
                    or type(target.get("Path")) is not str):
                raise ValueError("QueryTargets gerou uma entrada de target inválida ou duplicada")
            seen.add(name.casefold())
            relative = Path(target["Path"])
            path = Path(os.path.normpath(candidate.parent / relative))
            if relative.anchor or not path.is_relative_to(self._scope.project):
                raise ValueError("QueryTargets apontou para fora do snapshot atual")
            path = godot._local_path(path)
            if (path.name.casefold() != f"{name}.Target.cs".casefold() or not path.is_file()
                    or path.stat().st_nlink != 1):
                raise ValueError("QueryTargets exige regras de target regulares no snapshot")
            if name == query.target and target.get("Type") == "Editor" and path == expected:
                editor_found = True
        if not editor_found:
            raise ValueError("QueryTargets não confirmou o target Editor autorizado em Source")
        return candidate

    def _query_targets(self, query, deadline):
        destination = self._scope.project / "Intermediate/TargetInfo.json"
        try:
            self._check_target_query(query, destination)
            code = self._run_stage("UBT QueryTargets", query.argv, self._scope.work, deadline)
            if code:
                return code
            with self._lock:
                if self._cancelled:
                    return engine_process.CANCEL_EXIT_CODE
            candidate = self._validate_target_cache(query)
            with self._lock:
                if self._cancelled:
                    return engine_process.CANCEL_EXIT_CODE
                _remaining(deadline)
                _writable_output(str(destination), self._scope.project)
                _validate_root(self._scope.project, self._project_key)
                candidate.replace(destination)
        except (ValueError, StorageError, RecursionError) as error:
            self._append(self._stderr, f"\n[Unreal] TargetInfo recusado. {error}\n".encode("utf-8", errors="replace"))
            raise BuildInputError(str(error)) from error
        return 0

    def _append(self, stream: _Log, block: bytes):
        with self._lock:
            stream.append(block)

    def _run_stage(self, name, argv, directory, deadline):
        with self._lock:
            if self._cancelled:
                return engine_process.CANCEL_EXIT_CODE
            _remaining(deadline)
            self._stdout.append(f"\n[Unreal {name}]\n".encode("ascii"))
            child = engine_process.start(list(argv), directory, self._env,
                                         appcontainer=self._profile,
                                         memory_limit_bytes=self._memory_limit_bytes)
            self._child = child
        try:
            output = child.wait(_remaining(deadline), require_eof=True,
                                on_stdout=lambda block: self._append(self._stdout, block),
                                on_stderr=lambda block: self._append(self._stderr, block))
            code = output["exit_code"]
            if code and code != engine_process.CANCEL_EXIT_CODE:
                message = f"\n[Unreal] Erro em {name}: processo encerrou com {code} (0x{code & 0xFFFFFFFF:08X}).\n"
                self._append(self._stdout, message.encode("utf-8"))
            return code
        finally:
            try:
                child.close()
            except BaseException as error:
                with self._lock:
                    self._cleanup_error = error
                raise
            finally:
                with self._lock:
                    self._child = None
                    self._child_usage.append(child.resource_usage())

    def _execute(self, deadline):
        with self._lock:
            if self._cancelled:
                return engine_process.CANCEL_EXIT_CODE
        _remaining(deadline)
        self._check_export()
        code = self._run_stage("UBT export", self._argv, self._scope.work, deadline)
        if code:
            return code
        with self._lock:
            if self._cancelled:
                return engine_process.CANCEL_EXIT_CODE
        _remaining(deadline)
        try:
            actions = _prepare_replay(self._plan, self._scope)
        except (OSError, ValueError, StorageError, RecursionError) as error:
            diagnostic = f"\n[Unreal] Plano UBT recusado. {error}\n"
            self._append(self._stderr, diagnostic.encode("utf-8", errors="replace"))
            raise BuildInputError(str(error)) from error
        for action, argv in actions:
            code = self._run_stage(f"{action.kind}/{action.tool.name}", argv, action.directory, deadline)
            if code:
                return code
            if action.kind == "WriteMetadata":
                for output in action.outputs:
                    path = godot._local_path(output)
                    if not path.is_file() or path.stat().st_nlink != 1:
                        raise OSError("o UBT não escreveu todos os metadados regulares declarados")
        _remaining(deadline)
        if self._target_query is not None:
            return self._query_targets(self._target_query, deadline)
        return 0

    def _snapshot(self):
        return {"stdout": self._stdout.text(), "stderr": self._stderr.text(),
                "truncated": self._stdout.truncated or self._stderr.truncated}

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def wait(self, timeout=None):
        with self._wait_lock:
            if self._error is not None:
                raise self._error
            if self._result is not None:
                return self._result.copy()
            started = time.monotonic()
            deadline = started + timeout if timeout is not None else None
            try:
                try:
                    code = self._execute(deadline)
                except TimeoutError:
                    with self._lock:
                        if not self._cancelled or self._cleanup_error is not None:
                            raise
                    code = engine_process.CANCEL_EXIT_CODE
                with self._lock:
                    if self._cancelled:
                        code = engine_process.CANCEL_EXIT_CODE
                    self._result = {"exit_code": code, **self._snapshot()}
            except BaseException as error:
                with self._lock:
                    self._error = error
                raise
            finally:
                with self._lock:
                    if self._child_usage:
                        self._final_usage = {"elapsed_ms": round((time.monotonic() - started) * 1000)}
                        for key, aggregate in (("job_cpu_ms", sum), ("job_process_count", sum), ("job_peak_memory_bytes", max)):
                            if all(usage is not None and key in usage for usage in self._child_usage):
                                self._final_usage[key] = aggregate(usage[key] for usage in self._child_usage)
            return self._result.copy()

    def cancel(self) -> bool:
        with self._lock:
            if self._cancelled or self._result is not None or self._error is not None:
                return False
            self._cancelled = True
            if self._child is not None:
                self._child.cancel()
            return True

    def close(self):
        with self._lock:
            self._cancelled = True
            child = self._child
        try:
            if child is not None:
                try:
                    child.cancel()
                except OSError:
                    child.close()
                    raise
        finally:
            with self._wait_lock:
                if self._cleanup_error is not None:
                    raise self._cleanup_error

    def resource_usage(self) -> dict[str, int] | None:
        with self._lock:
            return self._final_usage.copy() if self._final_usage is not None else None
