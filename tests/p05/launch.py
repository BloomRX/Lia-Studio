"""Lista de lançamentos da bancada, compartilhada por Popen e pelo launcher nativo."""
from __future__ import annotations

import functools
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

from .bench import BOOT, DIRECTORIES, FAKES, REPO, SUFFIX, TESTS, inside, node_fixture

# As fixtures antigas passam pequenos programas por -c. Nenhum recebe um
# interpretador nu. Até os netos passam pelo bootstrap antes de executar código.
PROGRAMS = frozenset("""
test_agent_accounts test_agent_cli test_agent_runtime test_asset_requests
test_codex_transport test_engine_process test_headless test_knowledge_regression
test_process_cleanup test_resource_archive_access test_unreal_adapter test_unreal_pie
test_unreal_worker_inputs test_validation_sessions test_windows_evidence test_worker_engine
""".split())

# Processos inertes da prova de propriedade Windows (tests/test_coord.py). O programa é fixado por inteiro.
SENTINELS = ("import time; time.sleep(15)",
             "import time\nend=time.monotonic()+15\nwhile time.monotonic()<end: pass")


def sentinel(suite, exe, args):
    return (suite == "test_coord" and len(args) == 4 and args[:3] == ["-I", "-B", "-c"]
            and args[3] in SENTINELS and Path(exe) == Path(sys.base_prefix) / "python.exe")


class LaunchPolicy:
    def __init__(self, root, suite, deny, ports):
        self.root = root
        self.suite = suite
        self.deny = deny
        self.ports = ports
        self.parser = None
        self.supervised = None
        self.git = shutil.which("git")
        self.node = shutil.which("node")
        self.active = threading.local()
        self.env = {key: os.environ[key] for key in (*DIRECTORIES, "LIA_TEST_SANDBOX", "LIA_TEST_ROOT",
                    "LIA_TEST_LEASE", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CEILING_DIRECTORIES",
                    "GIT_ALLOW_PROTOCOL", "PATH") if key in os.environ}

    def _git(self, args, cwd, env):
        from .git_policy import prepare
        return prepare(self, args, cwd, env)

    def environment(self, module):
        # Mesma fábrica com tabela privada da bancada. Nunca alterar CONTRACT
        # global nem reabrir um ChildEnv depois de emitido.
        from types import FunctionType

        make = module.env_for
        keys = frozenset(self.env) | {"LIA_EXIGE_LINKS", "LIA_TEST_SUITE", "GIT_NO_LAZY_FETCH", "GIT_TERMINAL_PROMPT",
                                      "PYTHONIOENCODING", "NODEFAULTCURRENTDIRECTORYINEXEPATH", "NO_PROXY"}
        fixtures = {"FIXTURE_LINK", "FIXTURE_TARGET"} if self.suite == "test_worker_engine" else set()
        table = {p: module.Spec(spec.inherit | keys, spec.overrides | fixtures | {"GIT_ALLOW_PROTOCOL"})
                 for p, spec in module.CONTRACT.items()}
        issue = FunctionType(make.__code__, {**vars(module), "CONTRACT": table}, make.__name__, make.__defaults__)
        issue.__kwdefaults__ = make.__kwdefaults__

        @functools.wraps(make)
        def isolated(profile, parent, overrides=None, **options):
            if "LIA_TEST_ROOT" not in parent:
                return make(profile, parent, overrides or {}, **options)
            changes = dict(overrides or {})
            if "GIT_ALLOW_PROTOCOL" in parent:
                changes.setdefault("GIT_ALLOW_PROTOCOL", parent["GIT_ALLOW_PROTOCOL"])
            return issue(profile, parent, changes, **options)
        return isolated

    def native(self, argv, cwd, env, *, contained):
        from app.lia.env_contract import env_for, CONTRACT, Profile

        command, directory, data = self.prepare(argv, cwd, env, contained=contained)
        keys = CONTRACT[env.profile].overrides
        if self.suite == "test_worker_engine":
            keys = keys | {"FIXTURE_LINK", "FIXTURE_TARGET"}
        overrides = {k: data[k] for k in keys if k in data}
        if env.profile is Profile.COORDINATOR:
            root = Path(data["LIA_PROJECTS_DIR"])
            if not inside(root, self.root):
                self.deny("raiz do coordenador")
        return command, directory, env_for(env.profile, data, overrides)

    def hub_source(self):
        configured = os.environ.get("LIA_AGENTHUB_ROOT")
        if configured and inside(configured, self.root):
            source = Path(configured) / "src"
            if (source / "lia_agenthub/__main__.py").is_file():
                return source
        return None

    def hub_command(self, discover):
        @functools.wraps(discover)
        def isolated(env):
            command = discover(env)
            if "PATH" in env or env.get("LIA_TEST_SANDBOX") == "1":
                if command[0] == sys.executable:
                    if "-E" in command or not env.get("PYTHONPATH") or not inside(env["PYTHONPATH"], self.root):
                        raise FileNotFoundError
                elif Path(command[0]).parent != self.root / "bin":
                    raise FileNotFoundError
            return command
        return isolated

    def _python(self, args, cwd, env):
        if args == self.parser and inside(cwd, self.root):
            return [sys.executable, *args]
        if args[:len(BOOT)-1] == BOOT[1:] and len(args) >= len(BOOT):
            # Servidores e pontos de queda de novas suítes P0.5.
            entry = args[len(BOOT)-1]
            if re.fullmatch(r"tests/p05/test_\w+\.py", entry) and inside(REPO / entry, TESTS / "p05"):
                return [sys.executable, *args]
        if args == ["--version"] and self.suite == "test_agent_accounts":
            return [sys.executable, "-I", "-S", "-B", "--version"]
        if self.suite in PROGRAMS and "-c" in args:
            index = args.index("-c")
            if all(a in ("-I", "-S", "-B", "-u") for a in args[:index]):
                prefix = [sys.executable, "-u", *BOOT[1:]] if "-u" in args[:index] else BOOT
                return [*prefix, "--fixture", *args[index + 1:]]
        if self.suite in ("test_headless", "test_headless_request_cli"):
            script = args[1:] if args[:1] == ["-B"] else args
            if script and Path(script[0]) == REPO / "run.py":
                return [*BOOT, "--script", *script]
        if self.suite == "test_hygiene_report":
            if len(args) == 3 and args[:2] == ["-I", "-B"] and inside(args[2], self.root):
                return [*BOOT, "--script", args[2]]
            if args == ["-P", "-B", "-X", "utf8", "-m", "lia_agenthub", "higiene", "--once", "--json"]:
                entry = Path(env["PYTHONPATH"]) / "lia_agenthub/__main__.py"
                if inside(entry, self.root):
                    return [*BOOT, "--hub-module", *args[-3:]]
        self.deny("python argv")

    def prepare(self, argv, cwd, env, *, contained=False):
        if isinstance(argv, (str, bytes)) or not argv:
            self.deny("argv")
        exe, *args = map(os.fsdecode, argv)
        cwd = Path(os.path.abspath(cwd or os.getcwd()))
        # A suíte troca PARSER para exercitar cancelamento e timeout. Só o
        # original pode passar sem bootstrap em _python, mas as duas formas
        # precisam sair do diretório do interpretador antes de validar o cwd.
        parser_fixture = (self.suite == "test_validation_sessions" and self.parser is not None
                          and args[:-1] == self.parser[:-1])
        if (exe == sys.executable and (args == self.parser or parser_fixture)
                and cwd in (REPO, Path(exe).parent)):
            cwd = self.root / "tmp"
        if (self.suite == "test_agent_accounts" and exe == sys.executable
                and args == ["--version"] and cwd == Path(exe).parent):
            cwd = self.root
        if cwd != REPO and not inside(cwd, self.root):
            # O helper de ACL usa o diretório do binário do sistema.
            if not (os.name == "nt" and cwd == self.system and Path(exe) == cwd / "icacls.exe"):
                self.deny("cwd")
            cwd = self.root
        env = dict(os.environ if env is None else env)
        if self.supervised is not None and argv == self.supervised and cwd == REPO:
            self.supervised = None
            return argv, cwd, env
        if (argv[:len(BOOT) + 1] == [*BOOT, "--negative"] and self.suite == "test_sandbox"
                and inside(env.get("LIA_TEST_ROOT", ""), self.root)):
            return argv, cwd, env
        if self.node and exe == self.node and self.suite == "test_verify_parts" and node_fixture(argv):
            return argv, cwd, env
        # O transporte resolve o caminho do Python (inclusive junctions da
        # venv). Só a fixture -c com ambiente explícito mínimo recebe a bancada.
        if (self.suite == "test_agent_cli" and len(args) == 2 and args[0] == "-c"
                and Path(exe) in (Path(sys.executable), Path(sys.executable).resolve())):
            exe = sys.executable
            if {k.upper() for k in env} <= {"SYSTEMROOT", "WINDIR"}:
                env.update(self.env)
        if (os.environ.get("LIA_TEST_SANDBOX") != "1" or env.get("LIA_TEST_ROOT") != str(self.root)
                or env.get("LIA_TEST_SANDBOX") != "1"):
            self.deny("sandbox do filho")
        if any(not env.get(k) or not inside(env[k], self.root) for k in DIRECTORIES):
            self.deny("diretório do filho")
        if self.git and (exe == "git" or Path(exe) == Path(self.git)):
            return self._git(args, cwd, env)
        if (self.suite == "--history" and self.node and exe == self.node
                and cwd == self.root / "source" and len(args) == 2
                and args[0] == str(TESTS / "p05/history_ui.cjs") and args[1] in ("U1", "U3", "U9")):
            system = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE")
                      if k in os.environ}
            return argv, cwd, {**system, **self.env}
        if os.name == "nt" and sentinel(self.suite, exe, args):
            return argv, cwd, env  # mesma regra com o Python base ou com venv
        if exe == sys.executable:
            command = self._python(args, cwd, env)
        elif Path(exe) in {self.root / "bin" / (n + SUFFIX) for n in FAKES}:
            command = [*BOOT, "--fake", Path(exe).stem, *args]
        elif os.name == "nt" and self._system_fixture(Path(exe), args, cwd, env, contained):
            return argv, cwd, env
        elif (self.suite == "test_hygiene_report" and Path(exe).name == "hub-ausente" + SUFFIX
              and inside(exe, self.root) and not Path(exe).exists()):
            raise FileNotFoundError
        else:
            self.deny("executável")
        env["LIA_TEST_SUITE"] = self.suite
        env["LIA_TEST_LEASE"] = self.env["LIA_TEST_LEASE"]
        return command, cwd, env

    @property
    def system(self):
        return Path(os.environ["SYSTEMROOT"]) / "System32"

    def _system_fixture(self, exe, args, cwd, env, contained):
        if exe == self.system / "WindowsPowerShell/v1.0/powershell.exe":
            return self._powershell(args, env)
        if exe.parent != self.system or not inside(cwd, self.root):
            return False
        if exe.name == "icacls.exe":
            return (len(args) >= 3 and inside(args[0], self.root) and
                    args[1] in ("/inheritance:r", "/grant:r", "/setintegritylevel", "/remove:g"))
        if exe.name == "findstr.exe":
            return self.suite == "test_unreal_adapter" and contained and args == ["fixture"]
        if exe.name == "cmd.exe" and self.suite == "test_windows_evidence":
            return args == ["/d", "/c", "ver"]
        if exe.name == "tar.exe" and self.suite == "test_resource_archive_access":
            return (len(args) == 6 and args[0] in ("-t", "-tv", "-xO", "-c")
                    and args[1] in ("--no-recursion", "--format=7zip") and args[2] == "-f"
                    and inside(args[3], self.root) and all(inside(cwd / a, self.root) for a in args[4:]))
        if self.suite != "test_windows_appcontainer":
            return False
        if exe.name == "whoami.exe":
            return args == ["/user", "/fo", "csv", "/nh"]
        if exe.name == "curl.exe":
            return args[:-1] == ["-q", "--silent", "--noproxy", "*", "--proto", "=http",
                                 "--max-time", "2"] and any(
                args[-1] == f"http://127.0.0.1:{port}/canary" for port in self.ports)
        if exe.name == "cmd.exe" and args[:2] == ["/d", "/c"]:
            if args[2:4] == ["mklink", "/J"] and len(args) == 6:
                targets = args[4:]
            elif contained and args[2:] == ["set /p pending=waiting"]:
                return True
            elif contained and args[2:3] == ["type"] and len(args) == 4:
                targets = args[3:]
            elif contained and len(args) == 3 and re.fullmatch(r"echo \w+> .+", args[2]):
                targets = [args[2].split("> ", 1)[1]]
            else:
                return False
            return all(re.fullmatch(r"[\w.\\ -]+", t) and inside(cwd / t, self.root) for t in targets)
        return False

    def _powershell(self, args, env):
        if self.suite == "test_agent_runtime":
            return args == ["-NoProfile", "-Command",
                            """Write-Output '{"type": "system", "session_id": "windows-timeout-fixture"}'; Start-Sleep -Seconds 120"""]
        if args[:1] == ["-NoLogo"]:
            args = args[1:]
        if args[:2] != ["-NoProfile", "-NonInteractive"]:
            return False
        prefix = "FIXTURE_" if self.suite == "test_worker_engine" else "LIA_FIXTURE_"
        if args[2:] == ["-Command", f"New-Item -ItemType Junction -Path $env:{prefix}LINK "
                         f"-Target $env:{prefix}TARGET -ErrorAction Stop | Out-Null"]:
            return all(inside(env[prefix + key], self.root) for key in ("LINK", "TARGET"))
        if len(args) < 4 or args[2] != "-File":
            return False
        script, rest = Path(args[3]), args[4:]
        policy = REPO / "tools/Prepare-Unattended.ps1"
        if script == policy or (script.name == "slow-inspect.ps1" and inside(script, self.root)):
            if len(rest) == 2 and rest[0] == "-PlanFile":
                return inside(rest[1], self.root)
            if (self.suite == "test_engine_process" and len(rest) == 4 and rest[0] == "-Program"
                    and inside(rest[1], self.root) and rest[2] == "-Action" and rest[3] in ("Apply", "Remove")):
                from app.lia.windows_process_launch import elevated
                return not elevated()
        return self.suite == "test_engine_process" and (
            (script == TESTS / "fixtures/firewall_policy.ps1" and rest == [str(policy)]) or
            (script == TESTS / "fixtures/firewall_policy_native.ps1" and not rest))

    def install(self):
        policy = self

        class Popen(subprocess.Popen):
            def __init__(self, args, **kwargs):
                # platform.system() no Python 3.11 consulta a versão via shell.
                if os.name == "nt" and args == "ver" and kwargs.get("shell"):
                    kwargs.update(shell=False, cwd=policy.root)
                    args = [str(policy.system / "cmd.exe"), "/d", "/c", "ver"]
                if kwargs.get("shell") or kwargs.get("executable"):
                    policy.deny("shell")
                argv, cwd, env = policy.prepare(args, kwargs.get("cwd"), kwargs.get("env"))
                kwargs.update(cwd=cwd, env=env)
                if os.name == "nt":
                    flags = kwargs.get("creationflags", 0)
                    if flags & subprocess.CREATE_NEW_CONSOLE:
                        startup = kwargs.get("startupinfo")
                        if not startup or not startup.dwFlags & subprocess.STARTF_USESHOWWINDOW or startup.wShowWindow:
                            policy.deny("console visível")
                    else:
                        kwargs["creationflags"] = flags | subprocess.CREATE_NO_WINDOW
                policy.active.command = subprocess.list2cmdline(argv) if os.name == "nt" else argv
                try:
                    super().__init__(argv, **kwargs)
                finally:
                    policy.active.command = None

        subprocess.Popen = Popen

    def audit(self, executable, args, cwd, env):
        # CPython entrega uma string no Windows e uma lista no POSIX.
        command = getattr(self.active, "command", None)
        if command is None or args != command or (executable and executable != command[0]):
            self.deny("subprocess.Popen")
