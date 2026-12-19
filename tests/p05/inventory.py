"""Inventário fechado da bancada. Só nomes, nunca argumentos de auditoria."""

import sys
from dataclasses import dataclass


# Interseção das duas tabelas extraídas de Doc/html/library/audit_events.html.
# Cada catálogo acrescenta apenas seus próprios nomes e tem hash independente.
_COMMON = {
    "TRATADO": """
        open os.chdir os.chmod os.exec os.link os.listdir os.mkdir os.posix_spawn os.remove os.rename
        os.rmdir os.scandir os.spawn os.startfile os.symlink os.system os.truncate os.utime
        socket.bind socket.connect socket.getaddrinfo socket.gethostbyaddr socket.gethostbyname
        socket.getnameinfo socket.sendmsg socket.sendto subprocess.Popen winreg.OpenKey
    """.split(),
    "PERMITIDO": """
        array.__new__ builtins.breakpoint builtins.id builtins.input
        builtins.input/result code.__new__ compile
        cpython.PyInterpreterState_Clear cpython.PyInterpreterState_New cpython._PySys_ClearAuditHooks
        cpython.run_command cpython.run_file
        cpython.run_interactivehook cpython.run_module cpython.run_startup cpython.run_stdin
        ensurepip.bootstrap exec ftplib.connect ftplib.sendcmd function.__new__ gc.get_objects
        gc.get_referents gc.get_referrers glob.glob glob.glob/2 http.client.connect http.client.send
        imaplib.open imaplib.send import marshal.dumps marshal.load marshal.loads object.__delattr__
        object.__getattr__ object.__setattr__ os.putenv os.startfile/2 os.unsetenv
        os.walk pathlib.Path.glob pathlib.Path.rglob pdb.Pdb pickle.find_class poplib.connect
        poplib.putline setopencodehook shutil.chown shutil.copyfile shutil.copymode shutil.copystat
        shutil.copytree shutil.make_archive shutil.move shutil.rmtree shutil.unpack_archive
        smtplib.connect smtplib.send socket.__new__ sys._current_exceptions sys._current_frames
        sys._getframe sys.addaudithook sys.excepthook sys.set_asyncgen_hooks_finalizer
        sys.set_asyncgen_hooks_firstiter sys.setprofile sys.settrace sys.unraisablehook
        tempfile.mkdtemp tempfile.mkstemp urllib.Request webbrowser.open
    """.split(),
    "NÃO-OBJETIVO": """
        ctypes.addressof ctypes.call_function ctypes.cdata ctypes.cdata/buffer
        ctypes.create_string_buffer ctypes.create_unicode_buffer ctypes.dlopen ctypes.dlsym
        ctypes.dlsym/handle ctypes.get_errno ctypes.get_last_error
        ctypes.set_errno ctypes.set_last_error ctypes.string_at ctypes.wstring_at
        fcntl.fcntl fcntl.flock fcntl.ioctl fcntl.lockf mmap.__new__ msvcrt.get_osfhandle
        msvcrt.locking msvcrt.open_osfhandle os.add_dll_directory os.chflags os.chown os.fork
        os.forkpty os.fwalk os.getxattr os.kill os.killpg os.listxattr
        os.lockf os.removexattr os.setxattr pty.spawn resource.prlimit resource.setrlimit
        signal.pthread_kill socket.gethostname socket.getservbyname socket.getservbyport
        socket.sethostname sqlite3.connect sqlite3.connect/handle sqlite3.enable_load_extension
        sqlite3.load_extension syslog.closelog syslog.openlog syslog.setlogmask syslog.syslog
        winreg.ConnectRegistry winreg.CreateKey winreg.DeleteKey winreg.DeleteValue
        winreg.DisableReflectionKey winreg.EnableReflectionKey winreg.EnumKey winreg.EnumValue
        winreg.ExpandEnvironmentStrings winreg.LoadKey winreg.OpenKey/result winreg.PyHKEY.Detach
        winreg.QueryInfoKey winreg.QueryReflectionKey winreg.QueryValue winreg.SaveKey winreg.SetValue
        _winapi.CreateFile _winapi.CreateJunction _winapi.CreateNamedPipe _winapi.CreatePipe
        _winapi.CreateProcess _winapi.OpenProcess _winapi.TerminateProcess
        ctypes.PyObj_FromPtr
    """.split(),
}

# Contrato independente da instalação em metadata.Paths. listdir e scandir
# também têm evento. A guarda antecipada cobre as chamadas por pathlib.
_WRAPPED = {
    "os": "stat lstat scandir listdir access readlink".split(),
    "os.path": "exists lexists isfile isdir islink realpath ismount".split(),
}
# Demais nomes públicos chamáveis no Windows. Inclui delegações, descritores
# já abertos, operações lexicais, tipos e funções cobertas por eventos.
_OTHER = {
    "os": """
        DirEntry GenericAlias Mapping MutableMapping PathLike abort add_dll_directory chdir chmod
        close closerange cpu_count device_encoding dup dup2 error execl execle execlp execlpe execv
        execve execvp execvpe fdopen fsdecode fsencode fspath fstat fsync ftruncate
        get_exec_path get_handle_inheritable get_inheritable get_terminal_size getcwd getcwdb getenv
        getlogin getpid getppid isatty kill link lseek
        makedirs mkdir open pipe popen putenv read remove
        removedirs rename renames replace rmdir set_handle_inheritable set_inheritable
        spawnl spawnle spawnv spawnve startfile stat_result statvfs_result strerror symlink system
        terminal_size times times_result truncate umask uname_result unlink unsetenv urandom utime
        waitpid waitstatus_to_exitcode walk write
    """.split(),
    "os.path": """
        abspath basename commonpath commonprefix dirname expanduser expandvars getatime getctime
        getmtime getsize isabs join normcase normpath relpath samefile sameopenfile
        samestat split splitdrive splitext
    """.split(),
}


def _extend(common, extras):
    return {key: names + extras.get(key, []) for key, names in common.items()}


@dataclass(frozen=True)
class Catalog:
    sha256: str
    table: dict
    observed: dict
    wrapped: dict
    other: dict

    @property
    def classified(self):
        return _extend(self.table, self.observed)


CATALOGS = {
    (3, 11, 0, "final", 0): Catalog(
        sha256="5d97e57795449bc3f246dca1f3a819aa7e84bf64087f6a8e98735ab3096d3fe4",
        table=_extend(_COMMON, {
            "PERMITIDO": "nntplib.connect nntplib.putline telnetlib.Telnet.open telnetlib.Telnet.write".split(),
            "NÃO-OBJETIVO": ["ctypes.seh_exception"],
        }),
        observed={},
        wrapped=_WRAPPED,
        other=_OTHER,
    ),
    (3, 14, 3, "final", 0): Catalog(
        sha256="67dc11b21e75235f3e948ea2c79b2ab3d1bfd148adcad7d33492c858180782fb",
        table=_extend(_COMMON, {
            "PERMITIDO": """
                _thread.start_new_thread cpython.PyConfig_Set cpython.remote_debugger_script
                os.listdrives sys._getframemodulename sys.monitoring.register_callback sys.remote_exec time.sleep
            """.split(),
            "NÃO-OBJETIVO": """
                _posixsubprocess.fork_exec ctypes.memoryview_at ctypes.set_exception os.listmounts os.listvolumes
            """.split(),
        }),
        observed={
            "TRATADO": ["_winapi.CopyFile2"],
            "PERMITIDO": ["_thread.start_joinable_thread"],
            "NÃO-OBJETIVO": ["_wmi.exec_query"],
        },
        wrapped=_extend(_WRAPPED, {"os.path": ["isjunction", "isdevdrive"]}),
        other=_extend(_OTHER, {
            "os": """
                fchmod get_blocking lchmod listdrives listmounts listvolumes process_cpu_count
                readinto reload_environ set_blocking
            """.split(),
            "os.path": ["isreserved", "splitroot"],
        }),
    ),
}


def _label(version):
    return ".".join(map(str, version[:3]))


def check_version(implementation, version):
    if implementation != "cpython" or tuple(version) not in CATALOGS:
        supported = ", ".join(map(_label, CATALOGS))
        raise AssertionError(f"sem inventário para {implementation} {_label(version)} {tuple(version[3:])}"
                             f" — versões catalogadas do CPython (final) {supported}")
    return CATALOGS[tuple(version)]


CURRENT = check_version(sys.implementation.name, sys.version_info)
EVENTS = frozenset(name for row in CURRENT.classified.values() for name in row)
WRAPPED = CURRENT.wrapped


def check_contract(case, audit):
    """Executado por test_sandbox, após a instalação efetiva de todas as guardas."""
    import ast
    import hashlib
    import inspect
    import os
    from pathlib import Path

    case.assertIs(check_version(sys.implementation.name, sys.version_info), CURRENT)
    tree = ast.parse(inspect.getsource(audit))
    branches = {item.value for node in ast.walk(tree)
                if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "event"
                for item in ast.walk(node.comparators[0])
                if isinstance(item, ast.Constant) and isinstance(item.value, str)}
    readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
    rows = [line.split("|") for line in readme.splitlines()
            if line.startswith(tuple("| " + key + " |" for key in (*_COMMON, *WRAPPED)))]
    handled = set()
    for version, catalog in CATALOGS.items():
        label = _label(version)
        official = sorted(name for row in catalog.table.values() for name in row)
        fingerprint = hashlib.sha256("\n".join(official).encode("ascii")).hexdigest()
        case.assertEqual(fingerprint, catalog.sha256, label)
        case.assertEqual(set(catalog.table), {"TRATADO", "PERMITIDO", "NÃO-OBJETIVO"})
        case.assertLessEqual(catalog.observed.keys(), catalog.table.keys())
        classified = catalog.classified
        events = {name for row in classified.values() for name in row}
        case.assertEqual(sum(map(len, classified.values())), len(events), label)
        case.assertSetEqual(branches & events, set(classified["TRATADO"]), label)
        handled.update(classified["TRATADO"])
        if catalog is CURRENT:
            case.assertEqual(EVENTS, events)
        for name, expected in {**classified, **catalog.wrapped}.items():
            published = [item for _, key, names, scope, _ in rows
                         if key.strip() == name and scope.strip() in ("ambas", label)
                         for item in names.replace("`", "").split()]
            case.assertCountEqual(published, expected, f"{label} {name}")
    case.assertSetEqual(branches, handled)

    for key, module in (("os", os), ("os.path", os.path)):
        public = {name for name in dir(module) if not name.startswith("_") and callable(getattr(module, name))}
        if os.name == "nt":
            case.assertCountEqual(public, WRAPPED[key] + CURRENT.other[key], key)
        installed = {name for name in public if hasattr(getattr(module, name), "__wrapped__")}
        case.assertSetEqual(installed, set(WRAPPED[key]) & public, key)
