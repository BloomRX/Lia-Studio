"""Corpus fechado C1, versão 2. B19 em filhos separados, G8 em memória."""
from p05 import sandbox

from pathlib import Path
import sys


VERSION = 2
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
    "G8_GIT": ("app/lia/unreal_adapter.py", (
        ('env=engine_process.child_env({**engine_process.build_env(), "GIT_TERMINAL_PROMPT": "0"})',
         'env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}'),
    )),
    "G8_COORDINATOR": ("run.py", (
        ("engine_process.build_env().items()", "os.environ.items()"),
        ("engine_process.child_env(env), handoff=True", "env, handoff=True"),
    )),
    "G8_COORDINATOR_POSIX": ("run.py", (
        ("env=engine_process.child_env(env), stdin=", "env=os.environ, stdin="),
    )),
    "G8_PARSER": ("app/lia/validation_sessions.py", (
        ("subprocess.Popen(argv, env=engine_process.child_env(engine_process.minimal_env()),",
         "subprocess.Popen(argv,"),
    )),
    "G8_CONTAINER": ("app/lia/windows_appcontainer.py", (
        ("windows_process_launch.child_env(env), job=job", "env, job=job"),
    )),
    "G8_TRANSPORT": ("app/lia/agent_runtime.py", (
        ("cwd, engine_process.child_env(env), mode, prompt,", "cwd, env, mode, prompt,"),
    )),
    "G8_COMMAND": ("app/lia/engine_process.py", (
        ("directory, child_env(environment), stdin_pipe=", "directory, environment, stdin_pipe="),
    )),
    "G8_NATIVE": ("app/lia/windows_process_launch.py", (
        ("flags, _environment(env), str(cwd)", "flags, None, str(cwd)"),
    )),
    "G8_NATIVE_FILTER": ("app/lia/windows_process_launch.py", (
        ("    env = child_env(env)\n", ""),
    )),
    "G8_LATE": ("app/lia/windows_process_launch.py", (
        ("    api = _api()", '    env["LIA_OTHER"] = "synthetic"\n    api = _api()'),
    )),
    "G8_FILTER": ("app/lia/windows_process_launch.py", (
        ('not name.upper().startswith("LIA_")', 'not name.upper().startswith("LIA_OWNER_")'),
    )),
    "G8_CASE": ("app/lia/windows_process_launch.py", (
        ('name.upper().startswith("LIA_")', 'name.startswith("LIA_")'),
    )),
    "G8_HOST": ("app/lia/windows_process_launch.py", (
        ('if not name.upper().startswith("LIA_")',
         'if not name.upper().startswith("LIA_") or (launch_policy and name == "LIA_PROJECTS_DIR")'),
    )),
    # Uma nova chamada com filtro também precisa entrar no inventário.
    "G8_EXTRA": ("run.py", (
        ("    handed_off = False", "    subprocess.call(command, env=engine_process.child_env(env))\n    handed_off = False"),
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


def mutate(name):
    relative, edits = CORPUS[name]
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
