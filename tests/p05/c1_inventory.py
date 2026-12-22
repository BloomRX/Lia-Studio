"""G8. Inventários de lançamentos e leituras da aplicação."""
import ast
from collections import Counter
import re

from app.lia.env_contract import CONTRACT, Profile


INVENTORY_VERSION = 5

# Cada ocorrência conta, inclusive caminhos de descoberta sem lançamento.
FACTORIES = {
    "app/lia/agent_accounts.py": "_capture:TOOL _capture:AGENT _native:AGENT _codex_status:AGENT",
    "app/lia/agent_cli.py": "_run_windows:AGENT run_bounded:AGENT",
    "app/lia/agent_runtime.py": "_status_text:TOOL _git:GIT _run:AGENT _run:AGENT",
    "app/lia/asset_gateway.py": "Gateway.from_host:GIT Gateway.run:HUB",
    "app/lia/editor_runs.py": "launch:OS_MIN",
    "app/lia/engine_process.py": "minimal_env:OS_MIN build_env:TOOL",
    "app/lia/godot.py": "_probe:OS_MIN",
    "app/lia/godot_runs.py": "launch:OS_MIN",
    "app/lia/hygiene_report.py": "_collect:HUB",
    "app/lia/local_server.py": "source_revision:GIT",
    "app/lia/resource_archive.py": "_run_tar:OS_MIN",
    "app/lia/snapshot_git.py": "command:GIT",
    "app/lia/unreal_adapter.py": "_git:GIT _prepared_build_operation:BUILD run:TOOL run:OS_MIN run:OS_MIN",
    "app/lia/unreal_tag_authoring.py": "_native_add:OS_MIN",
    "app/lia/validation_sessions.py": "_start_parser:OS_MIN _start_parser:OS_MIN",
    "app/lia/windows_appcontainer.py": "_workspace_acl:TOOL",
    "app/lia/windows_unattended.py": "firewall_states:TOOL preparation:TOOL",
    "run.py": "coordinator_environment:COORDINATOR",
    "verify_alpha.py": "_supervise:TOOL",
    "tools/verify_forge_v1_electron.py": "main:TOOL",
    "tests/capture_studio_p0.py": "main:GIT main:TOOL",
}
UTILITY_CALLS = {
    "verify_alpha.py": (("check", "subprocess.run"), ("_supervise", "engine_process.start")),
    "tools/verify_forge_v1_electron.py": (("main", "engine_process.run_command"),),
    "tests/capture_studio_p0.py": (("main.git", "engine_process.run_command"), ("main", "engine_process.run_command")),
}

# None identifica o repasse de um ChildEnv já validado ou a vinculação Win32.
# Tuplas de perfis descrevem todas as atribuições nos ramos do mesmo escopo.
LAUNCHES = {
    "app/lia/agent_accounts.py": {
        "_capture": (
            ("engine_process.start", (Profile.TOOL, Profile.AGENT)),
            ("subprocess.run", (Profile.TOOL, Profile.AGENT)),
        ),
        "_native": (("engine_process.start", Profile.AGENT),),
        "_codex_status": (
            ("engine_process.start", Profile.AGENT),
            ("subprocess.Popen", Profile.AGENT),
        ),
    },
    "app/lia/agent_cli.py": {
        "_run_windows": (("engine_process.start", Profile.AGENT),),
        "run_bounded": (("subprocess.Popen", Profile.AGENT),),
    },
    "app/lia/agent_runtime.py": {
        "_status_text": (("engine_process.run_command", Profile.TOOL),),
        "_git": (("engine_process.run_command", Profile.GIT),),
        "_run": (
            ("codex_transport.start", Profile.AGENT),
            ("engine_process.start", Profile.AGENT),
            ("engine_process.start", Profile.AGENT),
        ),
    },
    "app/lia/asset_gateway.py": {
        "Gateway.from_host": (
            ("engine_process.run_command", Profile.GIT),
            ("engine_process.run_command", Profile.GIT),
        ),
        "Gateway.run": (("engine_process.run_command", Profile.HUB),),
    },
    "app/lia/codex_transport.py": {
        "start": (("engine_process.start", Profile.AGENT),),
    },
    "app/lia/editor_runs.py": {
        "launch": (("engine_process.start", Profile.OS_MIN),),
    },
    "app/lia/engine_process.py": {
        "_start": (
            ("appcontainer.create_suspended", None),
            ("windows_process_launch.create_suspended", None),
        ),
        "run_command": (
            ("subprocess.run", None),
            ("engine_process._start", None),
        ),
    },
    "app/lia/godot.py": {
        "_probe": (("engine_process.start", Profile.OS_MIN),),
    },
    "app/lia/godot_runs.py": {
        "launch": (("engine_process.start", Profile.OS_MIN),),
    },
    "app/lia/hygiene_report.py": {
        "_collect": (("subprocess.Popen", Profile.HUB),),
    },
    "app/lia/local_server.py": {
        "source_revision": (
            ("engine_process.run_command", Profile.GIT),
            ("engine_process.run_command", Profile.GIT),
        ),
    },
    "app/lia/resource_archive.py": {
        "_run_tar": (("engine_process.start", Profile.OS_MIN),),
    },
    "app/lia/snapshot_git.py": {
        "command": (
            ("engine_process.run_command", Profile.GIT),
            ("engine_process.run_command", Profile.GIT),
        ),
    },
    "app/lia/unreal_adapter.py": {
        "_git": (("engine_process.run_command", Profile.GIT),),
        "run": (("engine_process.start", (Profile.TOOL, Profile.OS_MIN)),),
    },
    "app/lia/unreal_build_execution.py": {
        "UnrealBuildExecution._run_stage": (("engine_process.start", Profile.BUILD),),
    },
    "app/lia/unreal_tag_authoring.py": {
        "_native_add": (("engine_process.start", Profile.OS_MIN),),
    },
    "app/lia/validation_sessions.py": {
        "_start_parser": (
            ("engine_process.start", Profile.OS_MIN),
            ("subprocess.Popen", Profile.OS_MIN),
        ),
    },
    "app/lia/windows_appcontainer.py": {
        "_workspace_acl": (("engine_process.run_command", Profile.TOOL),),
        "Profile.create_suspended": (("self._create_suspended", None),),
        "Profile._create_suspended": (("windows_process_launch.create_suspended", None),),
    },
    "app/lia/windows_process_launch.py": {
        "_LaunchApi.__init__": (("CreateProcessW", None),),
        "create_suspended": (("api.create", None),),
    },
    "app/lia/windows_unattended.py": {
        "firewall_states": (("engine_process.run_command", Profile.TOOL),),
    },
    "run.py": {
        "ensure": (
            ("engine_process.start", Profile.COORDINATOR),
            ("subprocess.Popen", Profile.COORDINATOR),
        ),
    },
}

RECEIVERS = {
    "app/lia/engine_process.py": {"_start", "run_command"},
    "app/lia/windows_appcontainer.py": {"Profile.create_suspended", "Profile._create_suspended"},
    "app/lia/windows_process_launch.py": {"create_suspended", "_environment"},
    "app/lia/codex_transport.py": {"start"},
    "app/lia/unreal_build_execution.py": {"UnrealBuildExecution.__init__"},
}
READS_COORDINATOR = frozenset("""
    SYSTEMROOT PROGRAMFILES PROGRAMFILES(X86) PROGRAMDATA LOCALAPPDATA APPDATA PATH STEAM_PATH
    GODOT_EXECUTABLE LIA_PROJECTS_DIR LIA_RESOURCE_CATALOG_DB LIA_AGENTHUB_ROOT LIA_HIGIENE_RELATORIO
    LIA_STUDIO_ASSET_HUB_CHECKOUT LIA_STUDIO_ASSET_HUB_PYTHON LIA_STUDIO_ASSET_HUB_HOME
""".split())
TEST_ONLY = {"LIA_TEST_UNREAL_ROOT", "LIA_TEST_UNREAL_CONTAINMENT_ROOT", "LIA_TEST_UNREAL_WINDOWS_KITS"}
# Entradas privadas do processo da CLI. Não são herdadas pelo coordenador do Studio.
PROCESS = {"HOST", "PORT", "NVM_HOME", "NVM_SYMLINK", "ALETHE_QUEUE_PY", "ALETHE_QUEUE_DIR", "ALETHE_ORCHESTRATE_WORKER",
           "COORD_POLICY", "COORD_GATES", "DESPACHO_ORIGINAL"}


def _keys(node, parents, constants):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value.upper()}
    if isinstance(node, ast.Name):
        current = node
        while current in parents:
            current = parents[current]
            loops = [current] if isinstance(current, ast.For) else getattr(current, "generators", ())
            for loop in loops:
                target = loop.target
                names = target.elts if isinstance(target, ast.Tuple) else [target]
                for index, name in enumerate(names):
                    if isinstance(name, ast.Name) and name.id == node.id:
                        values = loop.iter
                        if not isinstance(values, (ast.Tuple, ast.List)):
                            raise AssertionError("iteração de ambiente dinâmica")
                        return set().union(*(_keys(v.elts[index] if isinstance(target, ast.Tuple) else v,
                                                  parents, constants) for v in values.elts))
        if node.id in constants:
            return {constants[node.id].upper()}
    raise AssertionError(f"leitura de ambiente dinâmica na linha {node.lineno}")


def environment_reads(tree, scan):
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    constants = {node.targets[0].id: node.value.value for node in tree.body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)}
    keys = set()
    for expr in scan.reads:
        keys.update(_keys(expr, parents, constants))
    for key in keys:
        if sum(key in group for group in (CONTRACT[Profile.COORDINATOR].inherit, TEST_ONLY, PROCESS)) != 1:
            raise AssertionError(f"leitura sem classe única: {key}")
    return keys


READ_METHODS = {"os.getenv", "os.environ.get", "os.environ.__getitem__"}
LAUNCH_MODULES = {"os", "nt", "posix", "subprocess", "_winapi", "_posixsubprocess", "asyncio",
                  "multiprocessing", "webbrowser", "pty", "engine_process", "codex_transport",
                  "windows_process_launch", "api"}
NATIVE_LAUNCH = re.compile(r"(?:CreateProcess\w*|ShellExecute\w*|WinExec|RtlCreateUserProcess|NtCreateUserProcess)")


def is_launcher(name):
    module, _, method = name.rpartition(".")
    if module == "subprocess":
        return not method.isupper() and method not in {
            "CompletedProcess", "SubprocessError", "CalledProcessError", "TimeoutExpired", "list2cmdline"}
    if module in {"os", "nt", "posix"}:
        return method.startswith(("spawn", "exec", "posix_spawn", "fork", "startfile", "popen", "system"))
    return (name in {"engine_process.start", "engine_process._start", "engine_process.run_command",
                     "codex_transport.start", "api.create", "pty.spawn", "_posixsubprocess.fork_exec",
                     "commands.getoutput", "commands.getstatusoutput"}
            or method in {"Popen", "Process", "Pool", "create_suspended", "_create_suspended", "ProcessPoolExecutor",
                          "create_subprocess_exec", "create_subprocess_shell", "subprocess_exec", "subprocess_shell"}
            or NATIVE_LAUNCH.fullmatch(method)
            or module.startswith("multiprocessing") and method == "Manager"
            or module == "webbrowser" and method.startswith("open"))


class LaunchScan(ast.NodeVisitor):
    """Exigir chamadas diretas para poder conferir o argumento de ambiente."""

    def __init__(self, path):
        self.path = path
        self.scopes = []
        self.aliases = {}
        self.direct = set()
        self.calls = Counter()
        self.factories = Counter()
        self.invalid = []
        self.receivers = set()
        self.reads = []
        self.build_bindings = []
        if path == "app/lia/engine_process.py":
            self.aliases.update({k: "engine_process." + k for k in ("start", "_start", "run_command")})
        elif path == "app/lia/codex_transport.py":
            self.aliases["start"] = "codex_transport.start"

    def scope(self):
        return ".".join(s.name for s in self.scopes)

    @staticmethod
    def writes_env(node):
        return (isinstance(node, (ast.Name, ast.Subscript, ast.Attribute))
                and not isinstance(node.ctx, ast.Load)
                and (ast.unparse(node) == "env" or ast.unparse(node).startswith(("env[", "env."))))

    def visit_Module(self, node):
        # Uma função pode usar um alias importado depois da definição.
        for statement in node.body:
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                self.visit(statement)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        outer = self.aliases
        self.aliases = outer.copy()
        self.scopes.append(node)
        scope = self.scope()
        if scope in RECEIVERS.get(self.path, ()):
            self.receivers.add(scope)
            if (ast.unparse(node.body[0]) != "env = require_child_env(env)"
                    or any(self.writes_env(n) for stmt in node.body[1:] for n in ast.walk(stmt))):
                self.invalid.append((node.lineno, "receptor"))
        if self.path == "app/lia/env_contract.py" and scope == "env_for":
            if (sum(isinstance(n, ast.Return) for n in ast.walk(node)) != 1
                    or any(self.name(n) == "os.environ" for n in ast.walk(node))):
                self.invalid.append((node.lineno, "fábrica de ambiente"))
        if self.path == "run.py" and scope == "coordinator_environment":
            expected = "return env_for(Profile.COORDINATOR, parent, {'HOST': '127.0.0.1', 'PORT': str(port)})"
            if len(node.body) != 1 or ast.unparse(node.body[0]) != expected:
                self.invalid.append((node.lineno, scope))
        if self.path == "app/lia/unreal_adapter.py" and scope == "_prepared_build_operation":
            for call in ast.walk(node):
                if isinstance(call, ast.Call) and self.name(call.func).endswith("UnrealBuildExecution"):
                    if self.profiles(self.argument(call, "")) != {Profile.BUILD}:
                        self.invalid.append((call.lineno, "build"))
        self.generic_visit(node)
        self.scopes.pop()
        self.aliases = outer

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def visit_Import(self, node):
        for item in node.names:
            if item.asname:
                self.aliases[item.asname] = item.name

    def visit_ImportFrom(self, node):
        for item in node.names:
            if item.name == "*":
                self.invalid.append((node.lineno, "import *"))
            self.aliases[item.asname or item.name] = ".".join(filter(None, (node.module, item.name)))

    def name(self, node):
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id).removeprefix("app.lia.")
        if isinstance(node, ast.Attribute):
            return (self.name(node.value) + "." + node.attr).removeprefix("app.lia.")
        if isinstance(node, ast.Subscript) and self.name(node.value) == "sys.modules":
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                return node.slice.value.removeprefix("app.lia.")
        if isinstance(node, ast.Call):
            call = self.name(node.func)
            if call == "getattr" and len(node.args) >= 2:
                key = node.args[1]
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    return self.name(node.args[0]) + "." + key.value
            if call in {"__import__", "importlib.import_module"} and node.args and isinstance(node.args[0], ast.Constant):
                return str(node.args[0].value).removeprefix("app.lia.")
            if call in {"_api", "_LaunchApi", "windows_process_launch._api", "windows_process_launch._LaunchApi"}:
                return "api"
        return ""

    def visit_Assign(self, node):
        value = self.name(node.value)
        if self.path == "app/lia/engine_process.py" and ast.unparse(node) == "start = _start":
            self.direct.add(node.value)  # único alias público do supervisor
        if value in LAUNCH_MODULES or value == "os.environ":
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.aliases[target.id] = value
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        # A anotação de _processes em validation_sessions usa subprocess.Popen.
        self.direct.update(n for n in ast.walk(node.annotation) if isinstance(n, ast.Attribute) and n.attr == "Popen")
        self.generic_visit(node)

    def visit_Subscript(self, node):
        if isinstance(node.ctx, ast.Load) and self.name(node.value) == "os.environ":
            self.reads.append(node.slice)
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if (self.path == "app/lia/unreal_build_execution.py" and isinstance(node, ast.Attribute)
                and self.name(node) == "self._env"):
            self.build_bindings.append((self.scope(), type(node.ctx)))
        if (isinstance(node, ast.Attribute) and node.attr in {"__dict__", "__getattribute__"}
                and self.name(node.value) in LAUNCH_MODULES):
            self.invalid.append((node.lineno, "lançador dinâmico"))
        if isinstance(node.ctx, ast.Load) and node not in self.direct:
            name = self.name(node)
            if is_launcher(name) or name in READ_METHODS or name == "env_contract.env_for":
                self.invalid.append((node.lineno, f"referência indireta a {name}"))
        self.generic_visit(node)

    visit_Name = visit_Attribute

    def visit_Constant(self, node):
        # Vinculações Win32 por nome (ctypes, GetProcAddress, bind).
        if isinstance(node.value, str) and NATIVE_LAUNCH.fullmatch(node.value):
            self.calls[(self.scope(), node.value)] += 1

    def visit_Call(self, node):
        self.direct.add(node.func)
        name = self.name(node.func)
        if name == "env_contract.env_for":
            profile = self.profile(node)
            self.factories[f"{self.scope()}:{profile.name if profile else '?'}"] += 1
        if name in READ_METHODS:
            if not node.args:
                raise AssertionError("leitura de ambiente sem chave literal")
            self.reads.append(node.args[0])
        if name in {"__import__", "importlib.import_module"} and not self.name(node):
            self.invalid.append((node.lineno, "import dinâmico"))
        if name == "vars" and node.args and self.name(node.args[0]) in LAUNCH_MODULES:
            self.invalid.append((node.lineno, "lançador dinâmico"))
        if name == "getattr" and len(node.args) >= 2:
            if (self.name(node.args[0]) in LAUNCH_MODULES and not isinstance(node.args[1], ast.Constant)):
                self.invalid.append((node.lineno, "lançador dinâmico"))
            if node not in self.direct and is_launcher(self.name(node)):
                self.invalid.append((node.lineno, "lançador indireto"))
        if is_launcher(name):
            self.calls[(self.scope(), name)] += 1
            declared = dict(LAUNCHES.get(self.path, {}).get(self.scope(), ())).get(name)
            if not self.filtered(name, node, declared):
                self.invalid.append((node.lineno, name))
        self.generic_visit(node)

    @staticmethod
    def argument(call, name):
        if name in {"engine_process.start", "engine_process._start", "codex_transport.start"} or name.endswith("create_suspended"):
            index = 3 if name == "codex_transport.start" else 2
            if len(call.args) > index:
                return call.args[index]
        return next((kw.value for kw in call.keywords if kw.arg == "env"), None)

    def profile(self, expr):
        if not isinstance(expr, ast.Call):
            return None
        if self.path == "run.py" and self.scope() == "ensure":
            if ast.unparse(expr) == "coordinator_environment(os.environ, port)":
                return Profile.COORDINATOR
        if (self.name(expr.func) != "env_contract.env_for" or len(expr.args) not in (2, 3)
                or expr.keywords or not isinstance(expr.args[0], ast.Attribute)
                or self.name(expr.args[0].value) != "env_contract.Profile"):
            return None
        parent = {"run.py": "parent", "verify_alpha.py": "env"}.get(self.path, "os.environ")
        if ast.unparse(expr.args[1]) == parent:
            return Profile.__members__.get(expr.args[0].attr)
        return None

    def profiles(self, expr):
        if not isinstance(expr, ast.Name):
            return {self.profile(expr)}
        nodes = []
        pending = list(self.scopes[-1].body)
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            nodes.append(node)
            pending.extend(ast.iter_child_nodes(node))
        assignments = [n for n in nodes if isinstance(n, ast.Assign) and len(n.targets) == 1
                       and isinstance(n.targets[0], ast.Name) and n.targets[0].id == expr.id]
        stores = [n for n in nodes if isinstance(n, ast.Name) and n.id == expr.id and not isinstance(n.ctx, ast.Load)]
        if len(stores) != len(assignments) or not any(n.lineno < expr.lineno for n in assignments):
            return set()
        return {self.profile(n.value) for n in assignments}

    def filtered(self, name, call, declared):
        if not self.scopes:
            return False
        if name == "api.create":
            prelude = [ast.unparse(n) for n in self.scopes[-1].body[1:2]]
            return (prelude == ["if launch_policy is not None:\n"
                               "    argv, cwd, prepared = launch_policy(argv, cwd, env, contained=bool(security))\n"
                               "else:\n    prepared = env"]
                    and len(call.args) > 6 and ast.unparse(call.args[6]) == "_environment(prepared)"
                    and sum(isinstance(n, ast.Name) and n.id == "prepared"
                            for n in ast.walk(self.scopes[-1])) == 3)
        env = self.argument(call, name)
        if env is None:
            return False
        if self.path in UTILITY_CALLS:
            if self.path == "verify_alpha.py":
                return (self.profile(env) is Profile.TOOL if self.scope() == "_supervise"
                        else ast.unparse(env) == "env")
            expected = "env" if self.path.startswith("tools/") else ("git_env" if self.scope() == "main.git" else "node_env")
            return ast.unparse(env) == expected
        if self.scope() in RECEIVERS.get(self.path, ()):
            return ast.unparse(env) == "env"
        if self.path == "app/lia/unreal_build_execution.py" and self.scope() == "UnrealBuildExecution._run_stage":
            return ast.unparse(env) == "self._env"
        expected = set(declared) if isinstance(declared, tuple) else {declared}
        return declared is not None and self.profiles(env) == expected


def audit_launches(path, source):
    tree = ast.parse(source, filename=path)
    scan = LaunchScan(path)
    scan.visit(tree)
    expected = Counter((scope, call) for scope, calls in LAUNCHES.get(path, {}).items() for call, _ in calls)
    expected.update(UTILITY_CALLS.get(path, ()))
    if scan.factories != Counter(FACTORIES.get(path, "").split()):
        raise AssertionError(f"ambiente inválido em {path}, fábricas {scan.factories}")
    if expected != scan.calls:
        raise AssertionError(f"inventário {path}: +{scan.calls - expected} -{expected - scan.calls}")
    if scan.receivers != RECEIVERS.get(path, set()) or re.search(r"\bchild_env\b", ast.unparse(tree)):
        raise AssertionError(f"receptor inválido em {path}")
    if path == "app/lia/unreal_build_execution.py":
        if (scan.build_bindings != [("UnrealBuildExecution.__init__", ast.Store),
                                    ("UnrealBuildExecution._run_stage", ast.Load)]
                or not any(isinstance(n, ast.Assign) and ast.unparse(n) == "self._env = env" for n in ast.walk(tree))):
            raise AssertionError("ambiente inválido do build composto")
    if scan.invalid:
        raise AssertionError(f"ambiente inválido {path}: {scan.invalid}")
    return set() if path in UTILITY_CALLS else environment_reads(tree, scan)
