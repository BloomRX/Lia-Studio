"""Corpus fechado C1, versão 4. Cada mutante é avaliado em um filho da bancada."""
from p05 import sandbox

from pathlib import Path
import sys


VERSION = 4
ENV = "app/lia/env_contract.py"
PARSER = "app/lia/validation_sessions.py"
ENGINE = "app/lia/engine_process.py"
START_CHECK = "    env = require_child_env(env)\n    if os.name !="
COORDINATOR = "env = coordinator_environment(os.environ, _available_owner_verifier(root), port)"

CORPUS = {
    "M13": ("desktop.py", (
        ('''        with runtime_owner.owned_runtime(projects_dir, httpd, "desktop") as owner:
            owner.start_http()''',
         '''        from threading import Thread
        with server.local_server.claim(projects_dir, httpd.server_address), server.storage.bind(server._ServerStorage(projects_dir)):
            server.configure_local_runtime(httpd, httpd.server_address[0])
            worker = Thread(target=httpd.serve_forever, daemon=True)
            worker.start()'''),
        ('''            webview.start(gui="edgechromium")''',
         '''            webview.start(gui="edgechromium")
            httpd.shutdown()
            worker.join()'''),
    )),
    "M21": ("app/lia/runtime_owner.py", (
        ('''    with local_server.claim(root, address):''',
         '''    from contextlib import ExitStack
    with ExitStack() as claim:
        claim.enter_context(local_server.claim(root, address))'''),
        ('''        owner = Runtime(store, httpd)''',
         '''        owner = Runtime(store, httpd)
        owner.release_early = claim.close'''),
        ('''        self._join_activities()''',
         '''        self.release_early()
        self._join_activities()'''),
    )),
    "L1": (ENV, (("GODOT_EXECUTABLE ", ""),)),
    "L2": (ENV, (("LIA_RESOURCE_CATALOG_DB", ""),)),
    "L3": (ENV, (("Profile.COORDINATOR: Spec(_TOOL |", 'Profile.COORDINATOR: Spec((_TOOL - {"PATH"}) |'),)),
    "L4": (ENV, (("LIA_AGENTHUB_ROOT ", ""),)),
    "L5": (ENV, (("LIA_STUDIO_ASSET_HUB_CHECKOUT ", ""),)),
    "L6": ("run.py", ((COORDINATOR, "env = env_for(Profile.TOOL, os.environ)"),)),
    "L7": (ENGINE, ((START_CHECK, '    env = require_child_env(env)\n'
                                  '    env = {k: v for k, v in env.items() if not k.startswith("LIA_")}\n'
                                  '    if os.name !='),)),
    "L8": (ENV, (("key = name.upper() if windows else name", "key = name"),)),
    "L9": ("run.py", (("        selected = coordinator_environment(os.environ, verifier, args.port)\n"
                       "        os.environ.clear()\n        os.environ.update(selected)", "        pass"),)),
    "V1": ("app/lia/unreal_adapter.py", (
        ('env=env_for(Profile.GIT, os.environ, {"GIT_TERMINAL_PROMPT": "0"})',
         'env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}'),
    )),
    "V2": ("run.py", ((COORDINATOR, "env = os.environ"),)),
    "V3": (ENV, (("HOME LANG LC_ALL", "HOME LIA_TEST_UNREAL_CONTAINMENT_ROOT LANG LC_ALL"),)),
    "V4": (ENV, (("key in spec.inherit and",
                  '(key in spec.inherit or profile is Profile.GIT and key.startswith("GIT_")) and'),)),
    "V5": (ENV, (("Profile.AGENT: Spec(_TOOL | _NET,", 'Profile.AGENT: Spec(_TOOL | _NET | {"LIA_PROJECTS_DIR"},'),)),
    "V6": (ENGINE, ((START_CHECK, "    if os.name !="),)),
    "V7": (ENV, (("if changes.keys() - spec.overrides:", "if False:"),)),
    "V8": ("run.py", (("verifier=verifier)", "verifier=None)"),)),
    "V9": (PARSER, (("subprocess.Popen(argv, env=env_for(Profile.OS_MIN, os.environ),",
                     "subprocess.Popen(argv,"),)),
    "V10": ("app/lia/windows_appcontainer.py", (("argv, cwd, env, job=job", "argv, cwd, dict(env), job=job"),)),
    "V11": ("app/lia/agent_runtime.py", (("cwd, env, mode, prompt,", "cwd, dict(env), mode, prompt,"),)),
    "V12": ("app/lia/windows_process_launch.py", (("flags, _environment(prepared), str(cwd)",
                                                  "flags, None, str(cwd)"),)),
    "V13": (ENV, (("data = scrub_owner(data, verifier)", "pass"),)),
    # A janela usa o servidor compartilhado, sem a flag coordinator_only de server.run.
    "V14": ("app/server.py", (("    selected = env_for(Profile.COORDINATOR, os.environ,",
                               '    if not hasattr(httpd, "coordinator_only"):\n        return\n'
                               '    selected = env_for(Profile.COORDINATOR, os.environ,'),)),
    "V15": (ENV, (("contains_owner_token(value, verifier)", "False"),)),
    "V16": ("run.py", (("coordinator_environment(os.environ, verifier, args.port)",
                        "coordinator_environment(os.environ, None, args.port)"),)),
    "V17": (ENV, (("if profile is Profile.COORDINATOR and verifier is _MISSING_VERIFIER:", "if False:"),)),
    "H1": (ENV, (("Profile.TOOL: Spec(_TOOL)", 'Profile.TOOL: Spec(_TOOL | {"NEW_TOOL_SETTING"})'),)),
}

# Os dois lados da falha devem ser aplicáveis, inclusive se o primeiro já for detectado.
CALLERS = {
    "V6": (PARSER, (("env_for(Profile.OS_MIN, os.environ), stdin_pipe=True",
                     '{**env_for(Profile.OS_MIN, os.environ), "X": "extra"}, stdin_pipe=True'),)),
    "V7": ("run.py", (('{"HOST": "127.0.0.1", "PORT": str(port)}',
                       '{"HOST": "127.0.0.1", "PORT": str(port), "LIA_X": "extra"}'),)),
}

# Exercícios adicionais do scanner da v2, fora do corpus fechado.
SCANNER = {
    "G8_EXTRA": ("run.py", (
        ("    handed_off = False", "    subprocess.call(command, env=env)\n    handed_off = False"),
    )),
    "G8_DUPLICATE": ("app/lia/agent_accounts.py", (
        ("    return subprocess.run(exe_and_args,", "    subprocess.run(exe_and_args)\n    return subprocess.run(exe_and_args,"),
    )),
    "G8_ALIAS": ("desktop.py", (
        ("def run_window(", "from subprocess import check_output as probe\nprobe(['fixture'])\n\ndef run_window("),
    )),
    "G8_CHECK_CALL": ("desktop.py", (
        ("def run_window(", "sys.modules['subprocess'].check_call(['fixture'])\n\ndef run_window("),
    )),
    "G8_SPAWN": ("desktop.py", (
        ("def run_window(", "import os as system\nsystem.spawnv(0, 'fixture', [])\n\ndef run_window("),
    )),
    "G8_STARTFILE": ("desktop.py", (
        ("def run_window(", "os.startfile('fixture')\n\ndef run_window("),
    )),
    "G8_WIN32": ("app/lia/windows_process_launch.py", (
        ("        self.create = bind(", "        kernel.CreateProcessW()\n        self.create = bind("),
    )),
    "G8_CALLBACK": ("desktop.py", (
        ("def run_window(", "import subprocess as sp\npool.submit(sp.run, ['fixture'])\n\ndef run_window("),
    )),
    "G8_DYNAMIC": ("desktop.py", (
        ("def run_window(", "getattr(os, method)('fixture')\n\ndef run_window("),
    )),
    "G8_DICT": ("desktop.py", (
        ("def run_window(", "import subprocess as sp\nsp.__dict__['run'](['fixture'])\n\ndef run_window("),
    )),
}


def mutate(name, table=CORPUS):
    relative, edits = table[name]
    source = (sandbox.bench.REPO / relative).read_text(encoding="utf-8")
    for old, new in edits:
        if source.count(old) != 1:
            raise AssertionError(f"{name} não aplicável")
        source = source.replace(old, new)
    compile(source, relative, "exec")
    return relative, source


def apply(name):
    """Importar só o arquivo alterado de B19 do temporário."""
    relative, source = mutate(name)
    target = sandbox.ROOT / name / Path(relative).name
    target.parent.mkdir()
    target.write_text(source, encoding="utf-8")
    if name == "M13":
        sys.path.insert(0, str(target.parent))
    else:
        from app import lia
        lia.__path__.insert(0, str(target.parent))
    return target
