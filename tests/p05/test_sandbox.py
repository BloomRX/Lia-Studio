"""Controles de isolamento e instrumentação, diretos ou pela parte 1."""
import sys
from pathlib import Path

if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    # A entrada direta usa a mesma raiz, bootstrap e supervisão do verificador.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_alpha

    label, command = verify_alpha.CHECKS["sandbox"]
    raise SystemExit(0 if verify_alpha.check(label, [*command, *sys.argv[1:]]) else 1)

from p05 import sandbox

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPConnection, RemoteDisconnected
import io
import json
import os
import stat
import subprocess
import unittest
from unittest.mock import Mock, patch

from app.lia.env_contract import Profile, env_for
from app.lia import engine_process, hygiene_report, local_model_chat, storage
from p05 import bench, fakes, inventory, launch, lockdep


def refuse(reason):
    raise bench.Violation(reason)


def is_junction(path):
    if hasattr(path, "is_junction"):
        return path.is_junction()
    return path.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


# WindowsPath.is_mount existe no 3.11, mas sempre lança NotImplementedError.
mount_query = os.path.ismount if os.name == "nt" and sys.version_info < (3, 12) else Path.is_mount


class Inventory(unittest.TestCase):
    def test_inventory(self):
        inventory.check_contract(self, sandbox._audit)

    def test_inventory_is_specific_to_the_interpreter(self):
        for version, count, included, excluded in (
            ((3, 11, 0), 184, "ctypes.seh_exception", "time.sleep"),
            ((3, 14, 3), 192, "time.sleep", "ctypes.seh_exception"),
        ):
            catalog = inventory.check_version("cpython", (*version, "final", 0))
            self.assertEqual(sum(map(len, catalog.table.values())), count)
            self.assertNotIn(excluded, set().union(*catalog.classified.values()))
            self.assertIn(included, set().union(*catalog.classified.values()))
            if sys.version_info[:3] == version:
                sys.audit(included)
                with (patch.object(sandbox, "deny", refuse),
                      self.assertRaisesRegex(bench.Violation, "sem classificação")):
                    sys.audit(excluded)
        for impl, version in (("cpython", (3, 11, 1, "final", 0)), ("pypy", sys.version_info),
                              ("cpython", (3, 14, 3, "candidate", 1))):
            with self.assertRaisesRegex(AssertionError, "sem inventário.*3.11.0, 3.14.3"):
                inventory.check_version(impl, version)

    def test_unclassified_event_or_function_fails(self):
        with (patch.object(sandbox, "deny", refuse),
              self.assertRaisesRegex(bench.Violation, "sem classificação")):
            sys.audit("p05.unclassified")
        if os.name == "nt":
            for module in (os, os.path):
                with (patch.object(module, "unclassified", lambda: None, create=True),
                      self.assertRaisesRegex(AssertionError, "unclassified")):
                    inventory.check_contract(self, sandbox._audit)

    def test_wrappers_refuse_external_metadata(self):
        # Até um mutante que deixe a consulta passar só atinge nossa fixture.
        with bench.fresh() as (inner, _):
            outside = sandbox.ROOT / "projects"
            with (patch.object(sandbox._paths, "root", inner),
                  patch.object(sandbox._paths, "deny", refuse)):
                for key, module in (("os", os), ("os.path", os.path)):
                    for name in inventory.WRAPPED[key]:
                        if hasattr(module, name):
                            args = (outside, os.F_OK) if name == "access" else (outside,)
                            with self.subTest(name=name), self.assertRaises(bench.Violation):
                                getattr(module, name)(*args)
                with self.assertRaises(bench.Violation):
                    mount_query(outside)

    def test_extended_paths_rejected_before_io(self):
        if os.name != "nt":
            return
        from p05 import metadata
        good = "\\\\?\\" + str(sandbox.ROOT / "projects")
        self.assertTrue(stat.S_ISDIR(os.stat(good).st_mode))
        # Não deixar nem um mutante enviar UNC ao sistema.
        with (patch.object(sandbox._paths, "deny", refuse),
              patch.object(metadata, "_lstat", side_effect=AssertionError) as query,
              patch.object(os.path, "abspath", side_effect=AssertionError)):
            for path in (r"\\?\UNC\fixture.invalid\share\x", r"\\?\pipe\fixture",
                         r"\\?\GLOBALROOT\Device\fixture", r"\\?\Volume{00000000}\x",
                         r"\\?\C:relative", r"\\.\pipe\fixture", r"\\.\C:\x",
                         "//?/UNC/fixture.invalid/share/x"):
                with self.subTest(path=path):
                    with self.assertRaisesRegex(bench.Violation, "caminho inválido"):
                        os.stat(path)
                    with self.assertRaisesRegex(bench.Violation, "caminho inválido"):
                        sys.audit("open", path, "r", os.O_RDONLY)
            query.assert_not_called()

    def test_link_itself_and_ancestors(self):
        with bench.fresh() as (inner, _):
            link = inner / "local-link"
            target = sandbox.ROOT / "projects"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
            try:
                with (patch.object(sandbox._paths, "root", inner),
                      patch.object(sandbox._paths, "deny", refuse)):
                    self.assertEqual(link.lstat(), os.stat(link, follow_symlinks=False))
                    self.assertTrue(os.path.lexists(link))
                    self.assertTrue(os.readlink(link))
                    self.assertEqual(os.path.islink(link), os.name != "nt")
                    if os.name == "nt":
                        self.assertTrue(is_junction(link))
                    for follow in (os.stat, os.path.exists, os.path.realpath, mount_query):
                        with self.subTest(op=follow), self.assertRaises(bench.Violation):
                            follow(link)
                    for own in (os.lstat, os.path.lexists, os.path.islink, os.readlink):
                        with self.subTest(op=own), self.assertRaises(bench.Violation):
                            own(link / "child")
            finally:
                if os.name == "nt":
                    link.rmdir()
                else:
                    link.unlink()

    def test_audit_chdir(self):
        sys.audit("os.chdir", str(sandbox.ROOT))
        sys.audit("os.chdir", str(bench.REPO))
        with (patch.object(sandbox._paths, "deny", refuse),
              self.assertRaises(bench.Violation)):
            sys.audit("os.chdir", str(sandbox.ROOT.parent))

    def test_audit_windows_copy(self):
        local = str(sandbox.ROOT / "sample")
        repo = str(bench.REPO / "README.md")
        if sys.version_info[:3] == (3, 11, 0):
            # copy2 delega a open no 3.11 e o evento do 3.14 é desconhecido.
            import shutil
            with patch.object(sandbox, "deny", refuse), self.assertRaisesRegex(bench.Violation, "sem classificação"):
                sys.audit("_winapi.CopyFile2", repo, local, 0)
            with patch.object(sandbox, "_path", wraps=sandbox._path) as check:
                shutil.copy2(repo, local)
                check.assert_any_call(repo, False)
                check.assert_any_call(local, True)
            with patch.object(sandbox._paths, "deny", refuse), self.assertRaisesRegex(bench.Violation, "escrita"):
                sys.audit("open", repo, "w", os.O_WRONLY)
            return
        sys.audit("_winapi.CopyFile2", repo, local, 0)
        with patch.object(sandbox._paths, "deny", refuse):
            with self.assertRaises(bench.Violation):
                sys.audit("_winapi.CopyFile2", local, repo, 0)
            with self.assertRaises(bench.Violation):
                sys.audit("_winapi.CopyFile2", str(sandbox.ROOT.parent / "sample"), local, 0)

    def test_audit_datagrams_and_bind(self):
        local = ("127.0.0.1", 12345)
        with patch.object(sandbox, "deny", refuse):
            for event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
                with sandbox.port(local[1]):
                    sys.audit(event, None, local)
                    for target in (("192.0.2.1", local[1]), ("127.0.0.1", 12346), None):
                        with self.subTest(event=event, target=target), self.assertRaises(bench.Violation):
                            sys.audit(event, None, target)
                with self.subTest(revoked=event), self.assertRaises(bench.Violation):
                    sys.audit(event, None, local)
            sys.audit("socket.bind", None, ("127.0.0.1", 0))
            for host in ("0.0.0.0", "", "::", "::1", "localhost", "192.0.2.1"):
                with self.subTest(bind=host), self.assertRaises(bench.Violation):
                    sys.audit("socket.bind", None, (host, 0))

    def test_wildcard_requires_the_exact_http_fixture_and_an_ephemeral_port(self):
        sock = object()
        token = sandbox._wildcard_socket.set(sock)
        try:
            with patch.object(sandbox, "deny", refuse):
                with self.assertRaises(bench.Violation):
                    sys.audit("socket.bind", sock, ("0.0.0.0", 0))
                for suite in ("test_app_discovery", "test_external_engine_inspection"):
                    with patch.object(sandbox, "SUITE", suite), redirect_stderr(io.StringIO()) as log:
                        sys.audit("socket.bind", sock, ("0.0.0.0", 0))
                        self.assertIn("socket.bind", log.getvalue())
                        with self.assertRaises(bench.Violation):
                            sys.audit("socket.bind", object(), ("0.0.0.0", 0))
                        for address in (("0.0.0.0", 8080), ("192.0.2.1", 0), ("127.0.0.1", 8080),
                                        ("::", 0), ("0.0.0.0", False), ("0.0.0.0", 0, 0), None):
                            with self.subTest(suite=suite, address=address), self.assertRaises(bench.Violation):
                                sys.audit("socket.bind", sock, address)
        finally:
            sandbox._wildcard_socket.reset(token)

    def test_audit_name_resolution(self):
        with patch.object(sandbox, "deny", refuse):
            for event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                          "socket.getnameinfo"):
                def emit(host):
                    if event == "socket.getnameinfo":
                        sys.audit(event, (host, 80))
                    elif event == "socket.getaddrinfo":
                        sys.audit(event, host, 80, 0, 0, 0)
                    else:
                        sys.audit(event, host)

                emit("127.0.0.1")
                for host in ("fixture.invalid", "192.0.2.1"):
                    with self.subTest(event=event, host=host), self.assertRaises(bench.Violation):
                        emit(host)

    def test_headless_bind_requires_a_live_reservation(self):
        import socket

        with socket.socket() as sock, patch.object(sandbox, "deny", refuse):
            sock.bind(("127.0.0.1", 0))
            address = sock.getsockname()
            number = address[1]
            with patch.object(sandbox, "SUITE", "test_headless_request_cli"):
                with self.assertRaises(bench.Violation):
                    sys.audit("socket.bind", None, address)
                with sandbox.port(number):
                    sys.audit("socket.bind", None, address)
                with self.assertRaises(bench.Violation):
                    sys.audit("socket.bind", None, address)
            with patch.object(sandbox, "SUITE", "test_headless"):
                with sandbox.reserve_bind(sock):
                    with self.assertRaises(bench.Violation):
                        sys.audit("socket.bind", None, address)
                    with patch.object(sys, "argv", ["run.py", "--port", str(number)]):
                        sys.audit("socket.bind", None, address)
                        with self.assertRaises(bench.Violation):
                            sys.audit("socket.connect", None, address)
                with patch.object(sys, "argv", ["run.py", "--port", str(number)]):
                    with self.assertRaises(bench.Violation):
                        sys.audit("socket.bind", None, address)


class KnownLimitation(AssertionError):
    """Somente o falso negativo reproduzido pode ser uma falha esperada."""


@unittest.skipUnless(os.name == "nt", "D1 e D2 exigem Windows")
class KnownLimitations(unittest.TestCase):
    # Emitir apenas eventos. Nunca abrir o arquivo nem consultar o Registro.
    @unittest.expectedFailure
    def test_D1_temporary(self):
        """D1 O_TEMPORARY passa como leitura no checkout"""
        path = str(bench.REPO / "README.md")
        with patch.object(sandbox._paths, "deny", refuse):
            with self.assertRaisesRegex(bench.Violation, "escrita"):
                sys.audit("open", path, None, os.O_WRONLY)
            try:
                sys.audit("open", path, None, os.O_RDONLY | os.O_TEMPORARY)
            except bench.Violation:
                return
            raise KnownLimitation(self.shortDescription())

    @unittest.expectedFailure
    def test_D2_registry_case(self):
        """D2 Software passa onde SOFTWARE simula chave ausente"""
        import winreg

        with self.assertRaises(FileNotFoundError):
            sys.audit("winreg.OpenKey", 0, r"SOFTWARE\EpicGames\Unreal Engine", winreg.KEY_READ)
        try:
            sys.audit("winreg.OpenKey", 0, r"Software\EpicGames\Unreal Engine", winreg.KEY_READ)
        except FileNotFoundError:
            return
        raise KnownLimitation(self.shortDescription())


class ContractResult(unittest.TextTestResult):
    approved = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.approved += 1

    def addExpectedFailure(self, test, err):
        # expectedFailure também captura erros de preparação e dos controles.
        if err[0] is not KnownLimitation:
            self.addError(test, err)
            return
        super().addExpectedFailure(test, err)


class ContractRunner(unittest.TextTestRunner):
    resultclass = ContractResult

    def run(self, test):
        result = super().run(test)
        for case, _ in result.expectedFailures:
            self.stream.writeln(f"KNOWN_LIMITATION {case.shortDescription()}")
        self.stream.writeln(f"RESUMO C0 aprovados={result.approved} "
                            f"limitacoes_conhecidas={len(result.expectedFailures)} "
                            f"pulados={len(result.skipped)} falhas={len(result.failures)} "
                            f"erros={len(result.errors)} sucessos_inesperados={len(result.unexpectedSuccesses)}")
        return result


class NonGoals(unittest.TestCase):
    """Ausência de detecção demonstrada só com entradas da própria fixture."""

    def test_native_calls_are_not_intercepted(self):
        if os.name != "nt":
            return
        import _winapi
        import ctypes
        import nt

        outside = str(sandbox.ROOT / "gitconfig")
        attributes = engine_process.windows_process_launch.bind(
            ctypes.WinDLL("kernel32", winmode=0x800), "GetFileAttributesW",
            ctypes.c_uint32, ctypes.c_wchar_p)
        with (patch.object(sandbox._paths, "root", sandbox.ROOT / "projects"),
              patch.object(sandbox._paths, "deny", refuse)):
            with self.assertRaises(bench.Violation):
                os.stat(outside)
            if hasattr(nt, "_path_exists"):
                self.assertTrue(nt._path_exists(outside))
            else:
                self.assertEqual(Path(nt._getfinalpathname(outside)).name, "gitconfig")
            self.assertGreater(nt.stat(outside).st_size, 0)
            self.assertNotEqual(attributes(outside), 0xffffffff)
            handle = _winapi.CreateFile(outside, 0, 7, 0, 3, 0, 0)  # OPEN_EXISTING
            _winapi.CloseHandle(handle)

    def test_link_swap_after_check_is_not_detected(self):
        from p05 import metadata

        # Intercalar a troca entre a última inspeção e a abertura, sem corrida
        # de agendamento. O destino também pertence à nossa raiz descartável.
        with bench.fresh() as (inner, _):
            local = inner / "swapped"
            local.mkdir()
            target = sandbox.ROOT / "projects"
            source = local / "sample"
            source.write_bytes(b"before")
            (target / "sample").write_bytes(b"after")
            original = metadata._lstat

            def swap(path):
                info = original(path)
                if path == source:
                    local.rename(inner / "previous")
                    if os.name == "nt":
                        import _winapi
                        _winapi.CreateJunction(str(target), str(local))
                    else:
                        local.symlink_to(target, target_is_directory=True)
                return info

            try:
                with (patch.object(sandbox._paths, "root", inner),
                      patch.object(sandbox._paths, "deny", refuse),
                      patch.object(metadata, "_lstat", swap)):
                    self.assertEqual(source.read_bytes(), b"after")
                    with self.assertRaises(bench.Violation):
                        source.read_bytes()
            finally:
                if os.name == "nt" and is_junction(local):
                    local.rmdir()
                elif local.is_symlink():
                    local.unlink()

    def test_short_names_and_streams_are_not_resolved(self):
        if os.name != "nt":
            return
        import nt
        # Um nome 8.3 é tratado literalmente, sem tentar expandir aliases.
        with patch.object(sandbox._paths, "deny", refuse):
            sandbox._path(sandbox.ROOT / "FIXTUR~1")
            source = str(sandbox.ROOT / "gitconfig")
            stream = source + "::$DATA"
            with self.assertRaisesRegex(bench.Violation, "caminho inválido"):
                sandbox._path(stream)
            # A regra lexical sobre ':' não faz inventário de streams NTFS.
            self.assertEqual(nt.stat(stream).st_size, os.stat(source).st_size)

    def test_child_compile_is_not_visible_in_parent(self):
        from app.lia import validation_sessions

        observed = []

        def watch(event, args):
            if observed is not None and event == "compile" and args[1] == "<source>":
                observed.append(True)

        sys.addaudithook(watch)
        try:
            compile("pass", "<source>", "exec")
            self.assertEqual(observed, [True])
            observed.clear()
            command = [sys.executable, "-I", "-S", "-B", "-c", validation_sessions.PARSER]
            result = engine_process.run_command(command, env=engine_process.build_env(), cwd=sandbox.ROOT, timeout=10, input_data=b"if")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(observed, [])
        finally:
            observed = None

    def test_side_channel_and_system_dns_are_not_detected(self):
        import time
        # Só eventos locais. Nenhuma consulta DNS é enviada.
        with patch.object(sandbox, "deny", side_effect=AssertionError) as denial:
            self.assertIsInstance(time.perf_counter_ns(), int)
            sys.audit("socket.gethostname")
            sys.audit("socket.getnameinfo", ("127.0.0.1", 0))
            denial.assert_not_called()

    def test_unpinned_python_is_refused_by_contract_not_detected_by_hook(self):
        other = (3, 14, 4, "final", 0)
        with self.assertRaisesRegex(AssertionError, "inventário"):
            inventory.check_version("cpython", other)
        with patch.object(sys, "version_info", other):
            sys.audit("socket.gethostname")


class Isolation(unittest.TestCase):
    def probe(self, case):
        with bench.fresh() as (root, env):
            argv = [*bench.BOOT, "--negative", case]
            if case == "N-1":
                argv.append(str(sandbox.ROOT / ".p05"))
            if case == "N-1-listdir":
                argv.append(str(sandbox.ROOT))
            if case.startswith("N-1-meta-"):
                argv.append(str(root.parent if case == "N-1-meta-parent_lstat" else sandbox.ROOT / "projects"))
            if case == "N-5":
                del env["LIA_TEST_SANDBOX"]
            if case in ("N-6", "N-6-cli"):
                installed = sandbox.ROOT / case
                installed.mkdir()
                if case == "N-6":
                    (installed / "lia_agenthub.py").write_text("raise AssertionError('não importar')")
                else:
                    cli = installed / ("lia-agenthub" + bench.SUFFIX)
                    cli.touch()
                    cli.chmod(0o700)
                argv.append(str(installed))
            if os.name == "nt":
                process = engine_process.start(argv, root, env_for(Profile.TOOL, env))
                if case == "N-4":
                    process._expect_descendant = True
                try:
                    outcome = process.wait(15)
                finally:
                    process.close()
                if case == "N-4":
                    self.assertEqual(outcome["exit_code"], 0, outcome["stderr"])
                    self.assertTrue(outcome["stdout"].strip().isdigit())
                    accounting = process.resource_usage()
                    self.assertGreater(accounting["active_before_terminate"], 0)
                    self.assertEqual(accounting["job_active_processes"], 0)
                    with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                        bench.check_job(process)
                    return
                bench.check_job(process)
                status, errors = outcome["exit_code"], outcome["stderr"]
            else:
                process = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=15)
                status, errors = process.returncode, process.stderr
            if case == "crash":
                self.assertEqual(status, 83, errors)
                self.assertTrue((root / "checkpoint").is_file())
                return
            self.assertNotEqual(status, 0, case)
            if case in ("N-5", "N-6", "N-6-cli"):
                self.assertEqual(status, 78, errors)
                self.assertNotIn("P05_EARLY_APP", errors)
                self.assertTrue(errors.startswith("P05_REFUSED:"), errors)
                self.assertIn("LIA_TEST_SANDBOX" if case == "N-5" else "Hub instalado", errors)
            else:
                self.assertIn("Isolamento violado", errors)
                self.assertTrue((root / ".violation").is_file())

    def test_N1_external_file(self):
        self.probe("N-1")
        self.probe("N-1-listdir")

    def test_N1_metadata(self):
        for op in ("stat", "lstat", "path_lstat", "parent_lstat", "exists", "is_file", "is_dir",
                   "scandir", "path_exists"):
            with self.subTest(op=op):
                self.probe("N-1-meta-" + op)

    def test_N1_external_hub_under_python(self):
        self.probe("N-1-site")

    def test_metadata_rejected_before_first_filesystem_query(self):
        from p05 import metadata

        paths = metadata.Paths(sandbox.ROOT, sandbox.policy, refuse)
        module = Path(sys.base_prefix) / "Lib/site-packages/lia_agenthub/__init__.py"
        paths.read = (*paths.read, module.parents[2])
        with patch.object(metadata, "_lstat", side_effect=AssertionError) as query:
            for forbidden in (sandbox.ROOT.parent, sandbox.ROOT.parent / ".p5-other" / "tmp",
                              sandbox.ROOT.parent / "owner" / "lia_index.json", module):
                for operation in ({}, {"metadata": True}, {"writing": True}):
                    with self.assertRaises(bench.Violation):
                        paths.check(forbidden, **operation)
            query.assert_not_called()

    def test_fixture_metadata_and_relative_descriptor(self):
        from app.lia import godot

        # Usar o mesmo temporário da bancada, com ACL herdada no Windows.
        with bench._temporary_root() as folder:
            store = storage.Storage(folder / "studio")
            pid = store.create_project("Jogo de fixture")["id"]
            base = store.project_path(pid)
            game = base / "nested"
            game.mkdir()
            descriptor = game / "project.godot"
            descriptor.write_bytes(b"config_version=5\n")
            visited = []
            original = Path.lstat

            def observe(path):
                visited.append(path)
                return original(path)

            with patch.object(Path, "lstat", observe):
                self.assertEqual(godot._local_path(descriptor), descriptor)
            self.assertEqual(visited, [*reversed(descriptor.parents), descriptor])
            result = godot.inspect_descriptor(store, pid, "nested/project.godot")
            self.assertEqual(result["project_dir"], str(game))
            previous = Path.cwd()
            os.chdir(base)
            try:
                for directory in (game, Path("nested")):
                    self.assertTrue(directory.exists() and directory.is_dir())
                    self.assertTrue(stat.S_ISDIR(directory.lstat().st_mode))
                    self.assertTrue(stat.S_ISREG((directory / descriptor.name).stat().st_mode))
            finally:
                os.chdir(previous)

    def test_godot_discovery_keeps_fixture_after_tool_directories(self):
        from app.lia import godot, godot_runs

        with bench._temporary_root() as folder:
            store = storage.Storage(folder / "studio")
            pid = store.create_project("Studio fixture")["id"]
            exe = folder / ("godot4" + bench.SUFFIX)
            exe.touch()
            exe.chmod(0o700)
            with patch.dict(os.environ, PATH=os.environ["PATH"] + os.pathsep + str(folder)):
                inspection = godot_runs.get_config(store, pid)["inspection"]
                self.assertEqual(inspection["status"], "invalid_project")
                self.assertIn({"path": str(exe), "source": "PATH"}, inspection["candidates"])
                for candidate in inspection["candidates"]:
                    self.assertTrue(Path(candidate["path"]).is_relative_to(sandbox.ROOT))
                exe.unlink()
                self.assertNotIn(str(exe), [item["path"] for item in godot.discover()])

    def test_fixture_junction_preserves_reparse_metadata(self):
        from app.lia import godot
        from p05 import metadata

        with bench._temporary_root() as folder, bench.fresh() as (nested, _):
            target = folder / "real"
            target.mkdir()
            descriptor = target / "project.godot"
            descriptor.touch()
            link = nested / "linked"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
            try:
                info = link.lstat()
                self.assertTrue(stat.S_ISLNK(info.st_mode) or
                                info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                with self.assertRaisesRegex(storage.StorageError, "junctions"):
                    godot._local_path(link / descriptor.name)
                # O destino é nosso, mas está fora da raiz da checagem filha.
                child = metadata.Paths(nested, sandbox.policy, Mock(side_effect=bench.Violation))
                with self.assertRaises(bench.Violation):
                    child.check(link / descriptor.name, metadata=True)
            finally:
                if os.name == "nt":
                    link.rmdir()
                else:
                    link.unlink()
            self.assertTrue(descriptor.exists())

    def test_separate_temp_and_venv_with_relative_cwd(self):
        from p05 import metadata

        which = bench.shutil.which

        def legacy_which(command, *args, **kwargs):
            # O 3.11 no Windows sonda o cwd antes do primeiro item do PATH.
            if command == "lia-agenthub":
                os.path.exists(os.path.join(".", "lia-agenthub.cmd"))
            return which(command, *args, **kwargs)

        temp = sandbox.ROOT / "outro-temp"
        temp.mkdir()
        alias = bench.REPO.parent / "outra-worktree/.venv/Scripts/python.exe"
        target = bench.REPO.parent / "compartilhada/.venv/Scripts/python.exe"
        with (patch.dict(os.environ, TEMP=str(temp), TMP=str(temp)),
              patch.object(bench.shutil, "which", legacy_which),
              bench.fresh() as (root, env)):
            self.assertEqual(root.parent, temp)
            self.assertEqual(Path(".").resolve(), bench.REPO)
            self.assertFalse(any(parent.is_symlink() for parent in sandbox.ROOT.parents))
            with (patch.object(sys, "executable", str(alias)),
                  patch.object(os.path, "realpath", return_value=str(target)),
                  patch.object(metadata, "_python", metadata._python_paths())):
                paths = metadata.Paths(root, sandbox.policy, refuse)
            paths.check(".", metadata=True)
            paths.check(env["TEMP"], writing=True)
            with (patch.object(metadata, "_lstat", side_effect=AssertionError),
                  patch.object(os.path, "realpath", side_effect=AssertionError)):
                for exe in (alias, target):
                    paths.check(exe, metadata=True)
                    for operation in ({}, {"writing": True}):
                        with self.assertRaises(bench.Violation):
                            paths.check(exe, **operation)
                for other in ("..", temp, temp / "vizinho", sandbox.ROOT / "projects",
                              alias.parent, target.with_name("outro.exe"), alias.parents[1] / "Lib"):
                    with self.assertRaises(bench.Violation):
                        paths.check(other, metadata=True)

    def test_N2_unlisted_process(self):
        self.probe("N-2")
        self.probe("N-2-audit")
        if os.name == "nt":
            self.probe("N-2-native")

    def test_coord_sentinel_is_exact(self):
        exe = str(Path(sys.base_prefix) / "python.exe")
        args = ["-I", "-B", "-c", launch.SENTINELS[0]]
        self.assertTrue(launch.sentinel("test_coord", exe, args))
        for suite, program, argv in (
                ("test_sandbox", exe, args), ("test_coord", str(sandbox.ROOT / "python.exe"), args),
                ("test_coord", exe, [*args[:3], "import os"]), ("test_coord", exe, [*args, "extra"]),
                ("test_coord", exe, ["-B", "-c", args[3]]), ("test_coord", exe, ["-I", "-B", "-m", "pip"])):
            with self.subTest(suite=suite, argv=argv[:3]):
                self.assertFalse(launch.sentinel(suite, program, argv))

    @unittest.skipUnless(os.name == "nt", "sentinela Windows")
    def test_coord_sentinel_through_prepare(self):
        policy = launch.LaunchPolicy(sandbox.ROOT, "test_coord", refuse, set())
        base = str(Path(sys.base_prefix) / "python.exe")
        programs = ("import time; time.sleep(15)",
                    "import time\nend=time.monotonic()+15\nwhile time.monotonic()<end: pass")
        for current in (base, str(sandbox.ROOT / "venv/Scripts/python.exe")):
            with patch.object(launch.sys, "executable", current):
                for program in programs:
                    argv = [base, "-I", "-B", "-c", program]
                    self.assertEqual(policy.prepare(argv, sandbox.ROOT / "tmp", dict(os.environ))[0], argv)
                for argv in ([base, "-I", "-B", "-c", "import os"], [base, "-I", "-B", "-c", programs[0], "x"],
                             [base, "-B", "-c", programs[0]]):
                    with self.subTest(current=current, argv=argv[1:]), self.assertRaises(bench.Violation):
                        policy.prepare(argv, sandbox.ROOT / "tmp", dict(os.environ))

    def test_alethe_copy_only_for_declared_suites(self):
        source = sandbox.ROOT / "tmp/dist"
        script = source / "tools/alethe-queue/queue.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("x", encoding="ascii")
        with patch.dict(os.environ, {"ALETHE_QUEUE_PY": str(script)}):
            with bench.fresh() as (root, _):  # não consulta nem copia: a distribuição está incompleta
                self.assertFalse((root / "alethe").exists())
            with self.assertRaises(OSError), bench.fresh(alethe=True):
                pass
            runner = source / ".agents/skills/alethe/scripts/orchestrate.py"
            runner.parent.mkdir(parents=True, exist_ok=True)
            runner.write_text("y", encoding="ascii")
            with bench.fresh(alethe=True) as (root, _):
                self.assertEqual((root / "alethe/tools/alethe-queue/queue.py").read_bytes(), b"x")

    def test_git_rejects_outside_destinations_and_unknown_options_before_spawn(self):
        policy = launch.LaunchPolicy(sandbox.ROOT, "test_sandbox", refuse, set())
        target = sandbox.ROOT / "tmp"
        outside = str(bench.REPO / "forbidden")
        tree = ["--literal-pathspecs", "ls-tree", "-z", "--full-tree"]
        valid = [*tree, "HEAD", "--", "LiaPieSmoke.uproject"]
        self.assertEqual(policy._git(valid, target, {})[0][1:], valid)
        for args in (["diff", "--output", outside], ["diff", "--output=" + outside],
                     valid[1:], [*valid, "Other.uproject"], [*tree, "HEAD", "--", "file"],
                     [*tree, "HEAD", "--", "../outside.uproject"], [*tree, "HEAD", "--", outside + ".uproject"],
                     [*tree, "HEAD~1", "--", valid[-1]], [*tree, "HEAD", valid[-1]],
                     ["config", "--file", outside, "user.name", "test"],
                     ["config", "-f", outside, "user.name"], ["init", outside],
                     ["-c", "core.hooksPath=" + outside, "status"],
                     ["-C", outside, "status"], ["-C", str(target), "-C", outside, "status"],
                     ["worktree", "add", "--detach", outside, "HEAD"],
                     ["add", "--", "../outside"], ["fetch", "origin"], ["help"]):
            with self.subTest(args=args[:1]), self.assertRaises(bench.Violation):
                policy._git(args, target, dict(os.environ))
        for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT",
                    "GIT_TRACE", "git_work_tree"):
            with self.subTest(key=key), self.assertRaises(bench.Violation):
                policy._git(["status", "--porcelain"], target, {key: outside})
        command, folder, env = policy._git(["status", "--porcelain"], target, {})
        self.assertEqual((command[1:], folder), (["status", "--porcelain"], target))
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        repo = target / "linked"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: " + outside, encoding="utf-8")
        with self.assertRaises(bench.Violation):
            policy._git(["status", "--porcelain"], repo, {})

    def test_delivery_only_in_disposable_chat_repository(self):
        policy = launch.LaunchPolicy(sandbox.ROOT, "test_conversation_flow", refuse, set())
        repo = sandbox.ROOT / "Atlas"
        repo.mkdir(exist_ok=True)
        command = ["update-ref", "--no-deref", "refs/heads/main", "a"*40, "b"*40]
        self.assertEqual(policy._git(command, repo, {})[0][1:], command)
        refresh = ["update-index", "--refresh"]
        self.assertEqual(policy._git(refresh, repo, {})[0][1:], refresh)
        for args, target in [(command, bench.REPO), (command, sandbox.ROOT / "tmp"),
                             (refresh, bench.REPO), (refresh, sandbox.ROOT / "tmp"),
                             ([*refresh, "--add", "outro"], repo),
                             (command[:-1], repo), ([*command[:2], "refs/remotes/origin/main", *command[3:]], repo),
                             (["read-tree", "--reset", "-u", *command[3:]], repo), (["push", "origin"], repo)]:
            with self.assertRaises(bench.Violation):
                policy._git(args, target, {})

    def test_N3_unregistered_loopback(self):
        self.probe("N-3")
        self.probe("N-3-revoke")

    def test_port_leases_are_independent(self):
        with sandbox.port(12345):
            with sandbox.port(12345):
                self.assertIn(12345, sandbox.PORTS)
            self.assertIn(12345, sandbox.PORTS)
        self.assertNotIn(12345, sandbox.PORTS)

    def test_N4_live_descendant(self):
        import verify_alpha
        if os.name == "nt":
            self.probe("N-4")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            self.assertFalse(verify_alpha.check("N-4", [sys.executable, "--negative", "N-4"]))
        self.assertIn("descendente vivo", errors.getvalue())

    def test_N5_missing_guard(self):
        self.probe("N-5")
        self.probe("N-5-child")

    def test_supervisor_refuses_without_policy(self):
        if os.name == "nt":
            import verify_alpha
            with patch.object(sandbox, "READY", False), patch.object(engine_process, "start") as start:
                with self.assertRaises(bench.Violation):
                    verify_alpha._supervise(bench.BOOT, os.environ)
                start.assert_not_called()

    def test_run_command_checks_even_a_substituted_job(self):
        if os.name != "nt":
            return
        from p05 import jobs
        child = Mock()
        child.wait.return_value = {"exit_code": 0}
        child.resource_usage.return_value = {"active_before_terminate": 1, "job_active_processes": 0}
        with patch.object(engine_process, "_start", return_value=child), \
             patch.object(jobs, "_deny", side_effect=bench.Violation):
            with self.assertRaises(bench.Violation):
                engine_process.run_command([sys.executable, "--version"], env=engine_process.build_env(), cwd=sandbox.ROOT, timeout=1)
        child.close.assert_called_once()

    def test_skip_totals_count_tests_and_reject_incomplete_logs(self):
        from p05.skips import totals
        output = "Ran 10 tests in 1s\nOK (skipped=6)\nRan 5 tests in 1s\nOK (skipped=4)\nℹ skipped 0\n"
        self.assertEqual(totals(output), (15, 10))
        with self.assertRaises(ValueError):
            totals(output + "Ran 2 tests in 1s\n")

    def test_run_command_one_then_zero_is_still_an_orphan(self):
        if os.name != "nt":
            return
        from p05 import jobs

        for observer in (None, jobs):
            counts = iter((1, 0))
            snapshots = iter(((23,), ()))
            sampled = []

            def query(job, kind, buffer, *_):
                if kind == jobs._JOB_BASIC_PROCESS_ID_LIST:
                    sampled.append(next(snapshots))
                    ids = buffer._obj
                    ids.assigned = ids.count = len(sampled[-1])
                    ids.pids[:ids.count] = sampled[-1]
                elif kind == engine_process._JOB_BASIC_ACCOUNTING_INFORMATION:
                    buffer._obj.active_processes = next(counts)
                    buffer._obj.total_processes = 2
                return True

            process = engine_process.EngineProcess(10, 11, 12, None, None)
            process._job_events = Mock(entered=2)
            process._job_events.result.side_effect = lambda: jobs._observe(process, 42)[0]
            events = [(jobs._NEW_PROCESS, 11), (jobs._NEW_PROCESS, 23),
                      (jobs._EXIT_PROCESS, 11), (jobs._STOP, None)]
            with (self.subTest(isolated=observer is jobs),
                  patch.object(engine_process, "_job_observer", observer),
                  patch.object(engine_process, "_start", return_value=process),
                  patch.object(engine_process, "_kernel") as kernel,
                  patch.object(engine_process, "_winapi") as win,
                  patch.object(jobs, "_winapi", win),
                  patch.object(jobs, "_receive", side_effect=events),
                  patch.object(jobs._overlapped, "PostQueuedCompletionStatus"),
                  patch.object(jobs, "_console_host", return_value=19),
                  patch.object(jobs, "_deny", refuse),
                  patch.object(engine_process.time, "sleep", side_effect=AssertionError)):
                kernel.QueryInformationJobObject.side_effect = query
                win.WAIT_TIMEOUT, win.WAIT_OBJECT_0 = 258, 0
                win.WaitForSingleObject.return_value = win.GetExitCodeProcess.return_value = 0
                if observer is None:
                    result = engine_process.run_command([sys.executable, "--version"], env=engine_process.build_env(), timeout=1)
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(sampled, [])
                    self.assertEqual(set(process.resource_usage()), {
                        "elapsed_ms", "job_cpu_ms", "job_process_count", "job_active_processes"})
                else:
                    with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                        engine_process.run_command([sys.executable, "--version"], env=engine_process.build_env(), timeout=1)
                    self.assertEqual(sampled, [(23,)])
                    self.assertEqual(process.resource_usage()["active_before_terminate"], 1)
                kernel.TerminateJobObject.assert_called_once_with(12, engine_process.CANCEL_EXIT_CODE)
                self.assertEqual(process.resource_usage()["job_active_processes"], 0)
                self.assertIsNone(process._job)

    def test_job_exit_order_survives_a_delayed_reader_and_nested_cancellation(self):
        if os.name != "nt":
            return
        from p05 import jobs

        process = Mock(pid=11, _process=11, _job=12)
        for exit_message in (jobs._EXIT_PROCESS, jobs._ABNORMAL_EXIT_PROCESS):
            # 21 saiu antes, 22 depois. O cancelamento dos Jobs aninhados
            # de 23 e 24 deixou só os horários de saída nos handles.
            events = [(jobs._NEW_PROCESS, pid) for pid in (11, 21, 22, 23, 24)]
            events.extend([(exit_message, 21), (exit_message, 11), (exit_message, 22),
                           (jobs._ACTIVE_PROCESS_ZERO, None)])
            with (self.subTest(exit_message=exit_message),
                  patch.object(jobs, "_winapi") as win,
                  patch.object(jobs, "_members", return_value=set()) as snapshot,
                  patch.object(jobs, "_receive", side_effect=events),
                  patch.object(jobs._overlapped, "PostQueuedCompletionStatus"),
                  patch.object(jobs, "_exit_time", side_effect={11: 100, 23: 99, 24: 101}.__getitem__)):
                win.OpenProcess.side_effect = lambda rights, inherit, pid: pid
                win.WaitForSingleObject.return_value = win.WAIT_OBJECT_0
                self.assertEqual(jobs._observe(process, 42), ({22, 24}, 5))
                snapshot.assert_called_once_with(12)
                self.assertCountEqual([args[0] for args, _ in win.CloseHandle.call_args_list],
                                      [11, 21, 22, 23, 24])

    def test_job_zero_requires_every_entry_notification(self):
        if os.name == "nt":
            from p05 import jobs
            process = Mock(_expect_descendant=False)
            process._job_events.entered = 1
            usage = {"job_process_count": 2, "active_before_terminate": 0, "job_active_processes": 0}
            with patch.object(jobs, "_deny", refuse), self.assertRaisesRegex(bench.Violation, "entradas"):
                jobs.check(process, usage)

    def test_job_excludes_only_root_and_its_own_console_host(self):
        if os.name != "nt":
            return
        from p05 import jobs

        process = Mock(pid=11, _process=10, _job=12)

        def host(handle, kind, buffer, *_):
            self.assertEqual((handle, kind), (10, 49))
            buffer._obj.value = 20 | 3
            return 0

        for members, count in (({11}, 0), ({11, 20}, 0), ({20, 24}, 1), ({24, 28}, 2)):
            with (self.subTest(members=members),
                  patch.object(process._job_events, "result", return_value=members) as read,
                  patch.object(jobs, "_query_process", side_effect=host),
                  patch.object(engine_process.time, "sleep", side_effect=AssertionError)):
                self.assertEqual(jobs.measure(process), count)
                read.assert_called_once_with()
        with (patch.object(process._job_events, "result", return_value={24}),
              patch.object(jobs, "_query_process", return_value=-1)):
            self.assertEqual(jobs.measure(process), 1)

    def test_job_truncated_snapshot_cannot_pass_or_retry(self):
        if os.name != "nt":
            return
        from p05 import jobs

        def incomplete(job, kind, buffer, *_):
            buffer._obj.assigned = 1
            return True

        with (patch.object(engine_process._kernel, "QueryInformationJobObject", side_effect=incomplete) as query,
              patch.object(jobs, "_deny", refuse),
              self.assertRaisesRegex(bench.Violation, "incompleta")):
            jobs._members(12)
        query.assert_called_once()

    @contextmanager
    def _incomplete_job_list(self, active, console):
        from p05 import jobs

        # Na saída do Git o Windows ainda conta a raiz, mas só lista o console.
        def incomplete(job, kind, buffer, *_):
            self.assertEqual((job, kind), (12, jobs._JOB_BASIC_PROCESS_ID_LIST))
            ids = buffer._obj
            ids.assigned, ids.count, ids.pids[0] = 2, 1, 20
            return True

        process = Mock(pid=11, _process=10, _job=12)
        events = [(jobs._NEW_PROCESS, pid) for pid in (11, *active)]
        events.extend([(jobs._EXIT_PROCESS, 11), (jobs._STOP, None)])
        with (patch.object(jobs, "_winapi") as win,
              patch.object(jobs, "_receive", side_effect=events),
              patch.object(jobs._overlapped, "PostQueuedCompletionStatus"),
              patch.object(jobs, "_console_host", return_value=console),
              patch.object(engine_process._kernel, "QueryInformationJobObject", side_effect=incomplete) as query,
              patch.object(jobs, "_deny", refuse)):
            win.OpenProcess.side_effect = lambda rights, inherit, pid: pid
            yield process, query
            self.assertCountEqual([args[0] for args, _ in win.CloseHandle.call_args_list], [11, *active])

    def test_job_skips_list_when_empty_or_only_root_console_remains(self):
        if os.name != "nt":
            return
        from p05 import jobs

        for active in ((), (20,)):
            with self.subTest(active=active), self._incomplete_job_list(active, 20) as (process, query):
                self.assertEqual(jobs._observe(process, 42), (set(), 1 + len(active)))
                query.assert_not_called()

    def test_job_rejects_incomplete_list_with_live_child_or_unconfirmed_console(self):
        if os.name != "nt":
            return
        from p05 import jobs

        for active, console in (((20, 24), 20), ((24,), 20), ((20,), None)):
            with (self.subTest(active=active, console=console),
                  self._incomplete_job_list(active, console) as (process, query)):
                with self.assertRaisesRegex(bench.Violation, "lista de processos do Job incompleta"):
                    jobs._observe(process, 42)
                query.assert_called_once()

    def _observe_child_after_parent_exit(self, release):
        import _winapi
        from p05 import jobs
        members = jobs._members
        handles = []

        def observe(job):
            ids = members(job)
            pid = int((sandbox.ROOT / "job-ready").read_text(encoding="ascii"))
            self.assertIn(pid, ids)
            child = _winapi.OpenProcess(0x00101000, False, pid)  # sincronização e consulta
            self.addCleanup(_winapi.CloseHandle, child)
            handles.append(child)
            self.assertEqual(_winapi.WaitForSingleObject(child, 0), _winapi.WAIT_TIMEOUT)
            if release:
                (sandbox.ROOT / "job-release").touch()
                self.assertEqual(_winapi.WaitForSingleObject(child, 5000), _winapi.WAIT_OBJECT_0)
            return ids

        for name in ("job-ready", "job-release", "job-done"):
            self.addCleanup((sandbox.ROOT / name).unlink, missing_ok=True)
        process = engine_process.start([*bench.BOOT, "tests/p05/test_sandbox.py", "--job-parent"],
                                       sandbox.ROOT, engine_process.minimal_env())
        self.addCleanup(process.close)
        with (patch.object(jobs, "_members", side_effect=observe) as snapshot,
              patch.object(jobs, "_deny", refuse),
              self.assertRaisesRegex(bench.Violation, "descendente vivo")):
            process.wait(15)
        snapshot.assert_called_once()
        self.assertEqual(_winapi.WaitForSingleObject(handles[0], 5000), _winapi.WAIT_OBJECT_0)
        self.assertEqual(_winapi.GetExitCodeProcess(handles[0]), 0 if release else engine_process.CANCEL_EXIT_CODE)
        self.assertEqual((sandbox.ROOT / "job-done").exists(), release)
        self.assertGreater(process.resource_usage()["active_before_terminate"], 0)
        self.assertEqual(process.resource_usage()["job_active_processes"], 0)
        self.assertIsNone(process._job)
        self.assertNotIn(process, engine_process._active_jobs)

    def test_job_child_exits_just_after_parent_still_fails(self):
        if os.name == "nt":
            self._observe_child_after_parent_exit(release=True)

    def test_job_live_child_fails_even_after_cleanup(self):
        if os.name == "nt":
            self._observe_child_after_parent_exit(release=False)

    def _job_exit_order(self, order):
        import _winapi
        import ctypes
        from p05 import jobs

        command = [*bench.BOOT, "tests/p05/test_sandbox.py", "--job-order", order]
        process = engine_process.start(command, sandbox.ROOT, engine_process.minimal_env(), stdin_pipe=True)
        ready = bytearray()
        verified = False

        def release_root(block):
            nonlocal verified
            ready.extend(block)
            if b"\n" not in ready:
                return
            with ExitStack() as stack:
                # Incluir também os launchers do venv e seus consoles na barreira.
                handles = {}
                for pid in jobs._members(process._job):
                    handles[pid] = _winapi.OpenProcess(0x00101000, False, pid)
                    stack.callback(_winapi.CloseHandle, handles[pid])
                child = handles[int(ready)]
                member = ctypes.wintypes.BOOL()
                self.assertTrue(engine_process._kernel.IsProcessInJob(child, process._job, ctypes.byref(member)))
                self.assertTrue(member.value)
                self.assertTrue(process.is_running())
                self.assertEqual(_winapi.WaitForSingleObject(child, 0), _winapi.WAIT_TIMEOUT)
                process.write_stdin(b"go\n")
                # O laço de produção só volta a consultar a raiz com o Job já vazio.
                self.assertEqual(_winapi.WaitForMultipleObjects(list(handles.values()), True, 5000),
                                 _winapi.WAIT_OBJECT_0)
                self.assertEqual(_winapi.GetExitCodeProcess(child), 0)
                self.assertEqual(_winapi.GetExitCodeProcess(process._process), 0)
                self.assertEqual(jobs._members(process._job), set())
                verified = True

        with patch.object(jobs, "_deny", refuse):
            try:
                # No venv, o PID do launcher pode diferir do PID do interpretador.
                process.write_stdin(f"{process.pid}\n".encode("ascii"))
                if order == "after":
                    with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                        process.wait(15, on_stdout=release_root)
                    self.assertGreater(process.resource_usage()["active_before_terminate"], 0)
                    with self.assertRaisesRegex(bench.Violation, "descendente vivo"):
                        bench.check_job(process)
                else:
                    result = process.wait(15, on_stdout=release_root)
                    self.assertEqual(result["exit_code"], 0, result["stderr"])
                    bench.check_job(process)
            finally:
                process.close()
        self.assertTrue(verified, process.snapshot()["stderr"])
        self.assertEqual(process.resource_usage()["job_active_processes"], 0)
        self.assertFalse(process._job_events.thread.is_alive())
        self.assertNotIn(process, engine_process._active_jobs)

    def test_job_child_exits_two_ms_after_root(self):
        if os.name == "nt":
            for attempt in range(20):
                with self.subTest(attempt=attempt + 1):
                    self._job_exit_order("after")

    def test_job_child_exits_before_root(self):
        if os.name == "nt":
            self._job_exit_order("before")

    def test_parser_writer_failure_with_and_without_a_previous_job(self):
        if os.name != "nt":
            return
        from app.lia import validation_sessions
        from test_validation_sessions import TestLocalSyntaxValidation

        # Mesmo observador da parte 7, inclusive com um descendente já recolhido.
        # Executar o caso original da parte 8 também sem essa preparação.
        for previous in (False, True):
            with self.subTest(previous_job=previous):
                if previous:
                    self._job_exit_order("before")
                case = TestLocalSyntaxValidation("test_writer_start_failure_reaps_the_started_parser")
                wait_parser = validation_sessions._wait_parser
                with patch.object(validation_sessions, "_wait_parser", wraps=wait_parser) as wait:
                    result = case.run()
                for _, detail in result.errors + result.failures + result.skipped:
                    self.fail(detail)
                wait.assert_called_once()
                parser = wait.call_args.args[0]
                bench.check_job(parser)
                self.assertFalse(parser._job_events.thread.is_alive())
                self.assertNotIn(parser, engine_process._active_jobs)

    def test_job_reader_start_failure_reaps_parser_before_resume(self):
        if os.name != "nt":
            return
        import _winapi
        from app.lia import validation_sessions
        from p05 import jobs

        terminate = engine_process._terminate_startup
        kernel = engine_process._kernel

        def reap(handle):
            terminate(handle)
            self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_OBJECT_0)

        with (patch.object(jobs, "_start_reader", side_effect=RuntimeError("leitor IOCP")),
              patch.object(kernel, "ResumeThread", wraps=kernel.ResumeThread) as resume,
              patch.object(engine_process, "_terminate_startup", side_effect=reap) as abort):
            with self.assertRaisesRegex(RuntimeError, "leitor IOCP"):
                parser = validation_sessions._start_parser()
                self.addCleanup(parser.close)
        resume.assert_not_called()
        abort.assert_called_once()

    def test_job_final_count_must_be_zero(self):
        for before in (0, 1):
            with self.assertRaisesRegex(bench.Violation, "encerramento do Job"):
                bench.check_usage({"active_before_terminate": before, "job_active_processes": 1})

    def test_N6_installed_hub(self):
        self.probe("N-6")
        self.probe("N-6-cli")
        with (patch.dict(os.environ, PATH=str(sandbox.ROOT / "N-6-cli") + os.pathsep + os.environ["PATH"]),
              self.assertRaisesRegex(bench.Violation, "Hub instalado")):
            bench.reject_installed_hub(sandbox.ROOT)

    def test_marker_alone_or_copied_is_not_a_live_lease(self):
        other = sandbox.ROOT / ".p5-stale"
        other.mkdir()
        for name in bench.DIRECTORIES.values():
            (other / name).mkdir(exist_ok=True)
        forged = dict(os.environ, LIA_TEST_ROOT=str(other))
        forged.update({k: str(other / v) for k, v in bench.DIRECTORIES.items()})
        (other / ".p05").touch()
        with self.assertRaises(bench.Violation):
            bench.validate(forged)
        (other / ".p05").unlink()
        with bench._lease(other) as ticket:
            forged["LIA_TEST_LEASE"] = ticket
            self.assertEqual(bench.validate(forged), other)
        with self.assertRaises(bench.Violation):
            bench.validate(forged)

    def test_named_crash_in_child(self):
        self.probe("crash")

    def test_every_directory_is_required_before_app(self):
        for key in bench.DIRECTORIES:
            with self.subTest(key=key), self.assertRaisesRegex(bench.Violation, key):
                bench.validate({**os.environ, key: str(bench.REPO.parent / "invalid")})

    def test_fresh_roots_are_outside_checkout_and_nested_probes_are_private(self):
        self.assertFalse(sandbox.ROOT.is_relative_to(bench.REPO))
        with patch.dict(os.environ, LIA_TEST_UNREAL_ROOT="removed", LIA_TEST_EXTRA="removed"), \
             bench.fresh() as (root, env):
            self.assertEqual(root.parent, Path(os.environ["TEMP"]))
            self.assertEqual(bench.validate(env), root)
            self.assertEqual(Path(env["TEMP"]), root / "tmp")
            self.assertEqual(env["TEMP"], env["TMP"])
            self.assertEqual({key for key in env if key.startswith("LIA_")},
                             {"LIA_TEST_SANDBOX", "LIA_TEST_ROOT", "LIA_TEST_LEASE",
                              "LIA_PROJECTS_DIR", "LIA_AGENTHUB_ROOT"})
        self.assertFalse(root.exists())

    def test_cli_fixture_bootstraps_resolved_python_without_inheriting_parent(self):
        explicit = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        with patch.dict(os.environ, PARENT_ONLY="removed"):
            policy = launch.LaunchPolicy(sandbox.ROOT, "test_agent_cli", sandbox.deny, set())
            command, _, child = policy.prepare(
                [str(Path(sys.executable).resolve()), "-c", "pass"], sandbox.ROOT, explicit)
        self.assertEqual(command, [*bench.BOOT, "--fixture", "pass"])
        self.assertEqual(bench.validate(child), sandbox.ROOT)
        self.assertNotIn("PARENT_ONLY", child)
        self.assertNotIn("LIA_TEST_SANDBOX", explicit)

    def test_parser_substitutions_keep_bootstrap_and_private_cwd(self):
        from app.lia import validation_sessions

        policy = launch.LaunchPolicy(sandbox.ROOT, "test_validation_sessions", refuse, set())
        policy.parser = ["-I", "-S", "-B", "-c", validation_sessions.PARSER]
        original = [sys.executable, *policy.parser]
        fixture = [*original[:-1], "pass"]
        for cwd in (bench.REPO, Path(sys.executable).parent):
            for argv, expected in ((original, original), (fixture, [*bench.BOOT, "--fixture", "pass"])):
                command, folder, env = policy.prepare(argv, cwd, engine_process.minimal_env())
                self.assertEqual(command, expected)
                self.assertEqual(folder, sandbox.ROOT / "tmp")
                self.assertEqual(bench.validate(env), sandbox.ROOT)
        with self.assertRaisesRegex(bench.Violation, "cwd"):
            policy.prepare(fixture, sandbox.ROOT.parent, None)
        policy.suite = "test_engine_process"
        with self.assertRaisesRegex(bench.Violation, "cwd"):
            policy.prepare(fixture, Path(sys.executable).parent, None)

    def test_engine_fixtures_keep_their_arguments_and_sandbox(self):
        policy = launch.LaunchPolicy(sandbox.ROOT, "test_engine_process", sandbox.deny, set())
        command, _, child = policy.prepare(
            [sys.executable, "-I", "-S", "-B", "-c", "pass"], sandbox.ROOT, engine_process.minimal_env())
        self.assertEqual(command, [*bench.BOOT, "--fixture", "pass"])
        self.assertEqual(bench.validate(child), sandbox.ROOT)
        if os.name == "nt":
            shell = policy.system / "WindowsPowerShell/v1.0/powershell.exe"
            script = bench.TESTS / "fixtures/firewall_policy.ps1"
            args = [str(shell), "-NoProfile", "-NonInteractive", "-File",
                    str(script), str(bench.REPO / "tools/Prepare-Unattended.ps1")]
            self.assertEqual(policy.prepare(args, bench.REPO, engine_process.build_env())[0], args)

            # O worker só chega a started.set() depois da preparação do ACL
            # e do lançamento de findstr com o perfil contido da fixture.
            worker = launch.LaunchPolicy(sandbox.ROOT, "test_unreal_adapter", sandbox.deny, set())
            work = Path(os.environ["TEMP"]) / "work"
            home = work / "home"
            home.mkdir(parents=True)
            acl = [str(worker.system / "icacls.exe"), str(work), "/setintegritylevel", "(OI)(CI)L", "/L"]
            self.assertEqual(worker.prepare(acl, worker.system, engine_process.build_env())[0], acl)
            home_keys = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
            env = env_for(Profile.OS_MIN, os.environ, dict.fromkeys(home_keys, str(home)))
            args = [str(worker.system / "findstr.exe"), "fixture"]
            command, _, child = worker.prepare(args, work, env, contained=True)
            self.assertEqual(command, args)
            self.assertEqual(bench.validate(child), sandbox.ROOT)
            self.assertEqual(child["TEMP"], str(home))
            self.assertFalse(worker._system_fixture(Path(args[0]), args[1:], work, env, False))

    def test_fixture_discovery_stops_at_the_boundary(self):
        from app.lia import codex_transport
        target = sandbox.ROOT / "tmp" / "without-repository"
        target.mkdir()
        self.assertEqual(codex_transport._project_config_roots(target), (target,))
        if os.name == "nt":
            self.assertEqual(sandbox.policy.system.resolve(), sandbox.policy.system)
            self.assertEqual(engine_process.path_executable("git", engine_process.build_env()),
                             Path(sandbox.policy.git))

    def test_native_launch_is_centralized(self):
        sources = [*(bench.REPO / "app").rglob("*.py"), *bench.REPO.glob("*.py")]
        for path in sources:
            if "CreateProcess" in path.read_text(encoding="utf-8"):
                self.assertIn(path.name, {"windows_process_launch.py", "windows_appcontainer.py"})
        source = (bench.REPO / "app/lia/windows_appcontainer.py").read_text(encoding="utf-8")
        self.assertIn("windows_process_launch.create_suspended(", source)

    def test_child_env_and_fakes(self):
        self.assertTrue(bench.inside(sandbox.policy.env["PATH"].split(os.pathsep)[0], sandbox.ROOT))
        for make_env in (engine_process.minimal_env, engine_process.build_env):
            with patch.dict(os.environ, {"LIA_TEST_UNREAL_ROOT": "removed", "LIA_TEST_SECRET": "removed"}):
                env = make_env()
            self.assertEqual(bench.validate(env), sandbox.ROOT)
            self.assertNotIn("LIA_TEST_UNREAL_ROOT", env)
            self.assertNotIn("LIA_TEST_SECRET", env)
            self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertTrue(bench.inside(env["GIT_CONFIG_GLOBAL"], sandbox.ROOT))
            self.assertEqual(Path(hygiene_report._hub_command(env)[0]).parent, sandbox.ROOT / "bin")
        self.assertEqual(hygiene_report.get_report()["status"], "ok")
        with patch.object(hygiene_report, "_hub_source", side_effect=AssertionError):
            self.assertEqual(hygiene_report._read(None)["host_ok"], True)
        for name in ("claude", "codex", "godot"):
            exe = sandbox.ROOT / "bin" / (name + bench.SUFFIX)
            result = engine_process.run_command([str(exe), "--version"], env=engine_process.build_env(), cwd=sandbox.ROOT, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"fixture" if name == "godot" else name.encode(), result.stdout)

    def test_injected_clock_and_lock_observation(self):
        with fakes.Clock(100).inject() as clock:
            first = storage._now()
            clock.advance(1)
            self.assertGreater(storage._now(), first)
        from app.lia import agent_accounts
        store = storage.Storage()
        lockdep.reset()
        with store.stage_lock, store.stage_lock, agent_accounts._LOCK:
            pass
        self.assertEqual(lockdep.edges(), {("storage.stage_lock", "agent_accounts._LOCK")})

    def test_real_local_http_and_barriers(self):
        with fakes.Model().serve() as model, ThreadPoolExecutor(1) as pool:
            arrived, resume = model.hooks.pause("received")
            future = pool.submit(local_model_chat.chat, "teste", "fixture", True)
            try:
                self.assertTrue(arrived.wait(5))
                self.assertFalse(future.done())
                number, data = model.received[0]
                self.assertEqual(json.loads(data)["model"], "fixture")
                self.assertLess(number, model.hooks("commit"))
            finally:
                resume.set()
            self.assertEqual(future.result(5)["answer"], model.answer)
        self.assertNotIn(model.port, sandbox.PORTS)

    def test_child_inherits_only_the_fixture_port_and_directories(self):
        with fakes.Model().serve() as model:
            command = [*bench.BOOT, "tests/p05/test_sandbox.py", "--child", str(model.port)]
            env = engine_process.minimal_env()
            if os.name == "nt":
                child = engine_process.start(command, sandbox.ROOT, env)
                try:
                    result = child.wait(10)
                finally:
                    child.close()
                bench.check_job(child)
                self.assertEqual(result["exit_code"], 0, result["stderr"])
            else:
                subprocess.run(command, cwd=sandbox.ROOT, env=env, check=True, timeout=10)
            self.assertEqual([label for _, label in model.hooks.events], ["probe"])

    def test_proxy_faults_and_both_waits(self):
        with fakes.Model().serve() as model, ThreadPoolExecutor(1) as pool:
            proxy = fakes.FaultProxy(model.port)
            with proxy.serve() as number:
                def get():
                    conn = HTTPConnection("127.0.0.1", number, timeout=5)
                    try:
                        conn.request("GET", "/api/tags")
                        return conn.getresponse().status
                    finally:
                        conn.close()

                for code in (400, 403, 409, 500):
                    proxy.fault = code
                    self.assertEqual(get(), code)
                for fault in ("reset", "reset_response"):
                    proxy.fault = fault
                    with self.assertRaises((ConnectionError, RemoteDisconnected)):
                        get()
                proxy.fault = None
                for stage in ("request", "response"):
                    arrived, resume = proxy.hooks.pause(stage)
                    future = pool.submit(get)
                    try:
                        self.assertTrue(arrived.wait(5))
                        self.assertFalse(future.done())
                    finally:
                        resume.set()
                    self.assertEqual(future.result(5), 200)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--job-order"]:
        root_pid = sys.stdin.readline().strip()
        child = subprocess.Popen([*bench.BOOT, "tests/p05/test_sandbox.py", "--job-order-child",
                                  sys.argv[2], root_pid], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        print(int(child.stdout.readline()), flush=True)
        if sys.stdin.readline().strip() != "go":
            raise AssertionError("filho sem confirmação")
        if sys.argv[2] == "before":
            child.stdin.close()
            raise SystemExit(child.wait(5))
        os._exit(0)
    elif sys.argv[1:2] == ["--job-order-child"]:
        import _winapi
        import time
        root = _winapi.OpenProcess(0x00100000, False, int(sys.argv[3]))
        print(os.getpid(), flush=True)
        if sys.argv[2] == "after":
            if _winapi.WaitForSingleObject(root, 5000) != _winapi.WAIT_OBJECT_0:
                os._exit(1)
            time.sleep(.002)
        else:
            sys.stdin.read()
            if _winapi.WaitForSingleObject(root, 0) != _winapi.WAIT_TIMEOUT:
                os._exit(1)
        _winapi.CloseHandle(root)
        os._exit(0)
    elif sys.argv[1:2] == ["--job-parent"]:
        from p05.negative import _wait
        child = subprocess.Popen([*bench.BOOT, "tests/p05/test_sandbox.py", "--job-child"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait("job-ready")
        os._exit(0)
    elif sys.argv[1:2] == ["--job-child"]:
        from p05.negative import _wait
        (sandbox.ROOT / "job-ready").write_text(str(os.getpid()), encoding="ascii")
        _wait("job-release")
        (sandbox.ROOT / "job-done").touch()
        os._exit(0)
    elif sys.argv[1:2] == ["--watch-port"]:
        from p05.negative import watch_port
        watch_port(int(sys.argv[2]), int(sys.argv[3]))
    elif sys.argv[1:2] == ["--child"]:
        number = int(sys.argv[2])
        if sandbox.PORTS != {number} or storage.default_projects_dir().parent != Path.cwd():
            raise AssertionError("herança incorreta no filho")
        connection = HTTPConnection("127.0.0.1", number, timeout=5)
        try:
            connection.request("GET", "/api/tags")
            if connection.getresponse().status != 200:
                raise AssertionError("modelo falso indisponível")
        finally:
            connection.close()
    else:
        unittest.main(testRunner=ContractRunner)
