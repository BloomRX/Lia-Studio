"""Exercise the delegation CLI against a disposable loopback coordinator."""
from contextlib import redirect_stderr, redirect_stdout
import io
import inspect
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run
from app import server
from app.lia.env_contract import Profile as EnvProfile, env_for
from app.lia import agent_accounts, agent_runtime, engine_process, headless, headless_request_cli, local_server, planning
from app.lia import editor_runs, godot_runs, project_source, resource_admission, unreal_adapter, unreal_worker_inputs, windows_unattended
from app.lia.storage import Storage, StorageError
from test_agent_runtime import FakeProcess


class GitProjectTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Storage(root / "studio")
        self.repo = root / "SDK local"
        self.repo.mkdir()
        engine_process.run_command(["git", "init", "-q"], cwd=self.repo, timeout=15,
                                   env=env_for(EnvProfile.GIT, os.environ)).check_returncode()
        self.body = {"path": str(self.repo)}

    def test_generic_link_creation_and_digest(self):
        initial = project_source.inspect_link(self.store, str(self.repo))
        self.assertEqual(initial[:3], (self.repo, "generic", self.repo))
        (self.repo / "README.md").write_bytes(b"local")
        self.assertEqual(initial, project_source.inspect_link(self.store, str(self.repo)))
        with patch.object(self.store, "create_project", return_value={"id": "fixture"}) as create:
            with self.assertRaisesRegex(StorageError, "mudou"):
                project_source.link(self.store, self.body, expected_digest="wrong")
            create.assert_not_called()
            project_source.link(self.store, self.body, expected_digest=initial[3])
            create.assert_called_once_with(self.repo.name, project_type="other",
                                           source={"engine": "generic", "descriptor": str(self.repo)})

    def test_root_identity_context_and_relink(self):
        doc = self.repo / "README.md"
        doc.write_bytes(b"referencia")
        with patch.object(project_source.engine_inspection, "inspect_external") as inspect_engine:
            linked = project_source.link(self.store, self.body)
            pid = linked["project_id"]
            self.assertTrue(linked["created"])
            entry = self.store.get_entry(pid)
            self.assertEqual((entry["name"], entry["project_type"]), (self.repo.name, "other"))
            self.assertEqual(entry["source"], {"engine": "generic", "descriptor": str(self.repo)})
            self.assertEqual(project_source.project_details(entry)["origin"], str(self.repo))
            self.assertTrue(self.store.project_path(pid).is_relative_to(self.store.projects_dir))
            index = self.store.projects_dir / "lia_index.json"
            before = index.read_bytes()
            reopened = Storage(self.store.projects_dir)
            doc.write_bytes(b"atualizada")
            self.assertEqual(project_source.link(reopened, self.body), {**linked, "created": False})
            self.assertEqual(headless_request_cli._linked_project(reopened, self.repo), pid)
            context = project_source.context(reopened, pid, ["README.md"])
            self.assertEqual(context["engine"]["id"], "generic")
            self.assertEqual(context["git"]["root"], str(self.repo))
            self.assertEqual(context["documents"][0]["content"], "atualizada")
            self.assertEqual(index.read_bytes(), before)
            self.assertEqual({p.name for p in self.repo.iterdir()}, {".git", "README.md"})
            inspect_engine.assert_not_called()
        with self.assertRaises(StorageError):
            headless.engine_readiness(self.store, pid)
        (self.repo / "project.godot").write_bytes(b"config_version=5")
        with self.assertRaises(StorageError):
            project_source.source_of(self.store, pid)

    def test_existing_engine_index_is_byte_identical(self):
        index = self.store.projects_dir / "lia_index.json"
        for name, engine, content in (("A.uproject", "unreal", b'{"FileVersion":3}'),
                                      ("project.godot", "godot", b"config_version=5"),
                                      ("ProjectSettings/ProjectVersion.txt", "unity", b"m_EditorVersion: 2022.3.1f1")):
            file = self.repo / name
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(content)
            selected = project_source.inspect_link(self.store, str(self.repo))
            self.assertEqual(selected[:3], (file, engine, self.repo))
            self.assertEqual(project_source.inspect_link(self.store, str(file)), selected)
            entry = {"id": "abcdef123456", "folder": "old", "source": {"engine": engine, "descriptor": str(file)}}
            original = json.dumps({"projects": [entry]}, indent=4).encode() + b"\r\n"
            index.write_bytes(original)
            self.assertEqual(project_source.link(self.store, self.body),
                             {"project_id": entry["id"], "created": False, "archived": False})
            self.assertEqual(headless_request_cli._linked_project(self.store, file), entry["id"])
            self.assertEqual(index.read_bytes(), original)
            file.write_bytes(b"")
            with self.assertRaises(StorageError):
                project_source.inspect_link(self.store, str(self.repo))
            file.unlink()

    def test_limits_and_reparse_points_before_git(self):
        original = Path.lstat
        with patch.object(project_source, "repository") as git:
            with patch.object(Path, "iterdir", return_value=iter([self.repo] * 4097)):
                with self.assertRaisesRegex(StorageError, "muitas entradas"):
                    project_source.inspect_link(self.store, str(self.repo))
            for path in ("x" * 4097, "relativo", str(self.repo / ".." / self.repo.name)):
                with self.assertRaises(StorageError):
                    project_source.inspect_link(self.store, path)
            for redirected in (self.repo, self.repo / ".git"):
                def lstat(path):
                    info = original(path)
                    return Mock(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT) \
                        if path == redirected else info
                with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(StorageError, "junctions"):
                    project_source.inspect_link(self.store, str(self.repo))
            git.assert_not_called()

    def test_git_root_required_and_rechecked(self):
        folder = self.repo / "docs"
        folder.mkdir()
        fake = self.repo.parent / "falso"
        (fake / ".git").mkdir(parents=True)
        for path in (folder, self.repo.parent / "sem projeto", fake):
            path.mkdir(exist_ok=True)
            with self.assertRaisesRegex(StorageError, "raiz.*Git"):
                project_source.inspect_link(self.store, str(path))
        with patch.object(project_source, "repository", return_value=str(self.repo.parent)):
            with self.assertRaises(StorageError):
                project_source.inspect_link(self.store, str(self.repo))
        with patch.object(agent_runtime, "boundary_problem", return_value="perfil"):
            with self.assertRaises(StorageError):
                project_source.inspect_link(self.store, str(self.repo))
        for path in (self.repo, self.repo.parent, folder):
            with self.assertRaisesRegex(StorageError, "separadas"):
                project_source.inspect_link(Storage(path), str(self.repo))
        self.assertEqual(self.store.list_projects(), [])

    def test_generic_index_refuses_engine_routes_and_stale_origins(self):
        pid = "0123456789ab"
        entry = {"id": pid, "name": self.repo.name, "folder": "sdk", "project_type": "other",
                 "location": str(self.store.projects_dir / "sdk"),
                 "source": {"engine": "generic", "descriptor": str(self.repo)}}
        index = self.store.projects_dir / "lia_index.json"
        original = json.dumps({"projects": [entry]}).encode()
        index.write_bytes(original)
        self.assertEqual(project_source.link(self.store, self.body),
                         {"project_id": pid, "created": False, "archived": False})
        self.assertEqual(headless_request_cli._linked_project(self.store, self.repo), pid)
        handler = Mock(client_address=("127.0.0.1", 1234))
        handler.server.server_address = ("127.0.0.1", 8080)
        with patch.object(server, "storage", self.store):
            for method, route in (("POST", "engine-inspection/external"), ("POST", "engines"),
                                  ("PUT", "editor-runs/unity"), ("POST", "godot/runs"), ("POST", "unreal/run"),
                                  ("POST", "agent-runs/run/editor"), ("POST", "agent-runs/run/unreal"),
                                  ("GET", "engine-readiness")):
                with self.subTest(route=route), self.assertRaisesRegex(StorageError, "projeto genérico"):
                    server.api_projects(handler, pid, route.split("/"), method, {}, {})
        with (patch.object(windows_unattended, "firewall_states", return_value={}),
              patch.object(editor_runs, "binding_status") as binding):
            project, = windows_unattended.preparation(self.store, [str(self.repo)])["projects"]
            self.assertEqual((project["status"], project["engine"]), ("checked", "generic"))
            binding.assert_not_called()
        with patch.object(project_source, "repository", return_value=None), self.assertRaises(StorageError):
            project_source.source_of(self.store, pid)
        self.assertEqual(index.read_bytes(), original)

    def test_git_never_supersedes_a_descriptor(self):
        for name in ("A.uproject", "B.uproject"):
            (self.repo / name).write_bytes(b'{"FileVersion":3}')
        with self.assertRaisesRegex(StorageError, "descritor"):
            project_source.inspect_link(self.store, str(self.repo))
        self.assertEqual(self.store.list_projects(), [])

    def test_policy_errors_match_the_cli(self):
        self.enterContext(patch.object(headless, "_owner_generation", return_value=None))
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value={}))
        policy = {**self.body, "accounts": ["Fixture"], "write_roots": ["docs"], "engine_actions": []}

        def rejected(body, reason):
            with self.assertRaisesRegex(StorageError, reason) as caught:
                headless.development_policy(self.store, body)
            error = caught.exception
            response = Mock()
            response.read.return_value = json.dumps(getattr(error, "payload", {"error": str(error)})).encode()
            self.assertEqual(run._policy_bad_request(response, 65536), str(error))

        folder = self.repo / "docs"
        folder.mkdir()
        rejected({**policy, "path": str(folder)}, "projeto reconhecido")
        rejected(policy, "não está cadastrada")
        agent_accounts.create(self.store, {"agent": "codex", "name": "Fixture"})
        rejected(policy, "autenticada")
        with patch.object(agent_accounts, "policy_accounts", return_value=[("a" * 32, {"agent": "codex"})]):
            rejected(policy, "executável oficial")
            rejected({**policy, "write_roots": ["../docs"]}, "caminho de edição inválido")

    def test_policy_and_delegate_without_engine(self):
        exe = self.repo.parent / "codex.exe"
        exe.touch(mode=0o700)
        account = {"name": "Fixture", "agent": "codex"}
        aid = "a" * 32
        self.enterContext(patch.object(headless, "_owner_generation", return_value=None))
        self.enterContext(patch.object(agent_accounts, "policy_accounts", return_value=[(aid, account)]))
        self.enterContext(patch.object(agent_accounts, "get_selection", return_value={"subscription_only": True}))
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value={"codex": str(exe)}))
        policy = {**self.body, "accounts": ["Fixture"], "write_roots": ["docs"], "engine_actions": []}
        for action in ("build", "test", "mcp_read", "mcp_add_tag"):
            with self.assertRaisesRegex(StorageError, "Unreal"):
                headless.development_policy(self.store, {**policy, "engine_actions": [action]})
        preview = headless.development_policy(self.store, policy)
        self.assertEqual(preview["workspace"], str(self.repo))
        self.assertEqual(self.store.list_projects(), [])
        apply = {**policy, "confirm": True, "revision": preview["revision"]}
        game = self.repo / "project.godot"
        game.write_bytes(b"config_version=5")
        with self.assertRaisesRegex(StorageError, "mudou"):
            headless.development_policy(self.store, apply)
        game.unlink()
        pid = headless.development_policy(self.store, apply)["project_id"]
        self.assertEqual(headless_request_cli._linked_project(self.store, self.repo), pid)
        with (patch.object(headless.skills, "list_skills", return_value=[]),
              patch.object(resource_admission, "status", return_value={}),
              patch.object(agent_accounts, "list_accounts", return_value={"agents": [], "accounts": []})):
            capabilities = headless.capabilities(self.store, pid)
        self.assertEqual(capabilities["engine"], "generic")
        self.assertEqual((capabilities["engine_operations"], capabilities["engine_tools"]), ([], []))
        with patch.object(headless, "_start", return_value={"id": "run"}) as start:
            headless.delegate(self.store, pid, {**headless_request_cli.request_body("Ler documentação", "", []),
                               "agent": "codex", "account_id": aid, "request_id": "fixture-git"})
            self.assertEqual(start.call_args.args[3], self.repo)


class GitLinkMutants(unittest.TestCase):
    def test_rejected_mutants(self):
        from test_development_policy_cli import DevelopmentPolicyCLI

        cases = [
            (project_source, "_descriptor", "if not matches:", "if len(matches) != 1:",
             GitProjectTests("test_git_never_supersedes_a_descriptor")),
            (project_source, "_descriptor", "repository(path) != str(path)", "not repository(path)",
             GitProjectTests("test_git_root_required_and_rechecked")),
            (project_source, "_descriptor", "godot._local_path(marker)", "pass",
             GitProjectTests("test_limits_and_reparse_points_before_git")),
            (project_source, "link", 'project_type="other"', 'project_type="game"',
             GitProjectTests("test_generic_link_creation_and_digest")),
            (run, "_policy_bad_request", "and reason in public", "",
             DevelopmentPolicyCLI("test_bad_request_ignores_arbitrary_or_invalid_bodies")),
            (run, "_policy_bad_request", "and reason in public", "and False",
             DevelopmentPolicyCLI("test_bad_request_identifies_only_public_policy_reasons")),
        ]
        for module, name, old, new, case in cases:
            with self.subTest(function=name, mutation=new):
                source = inspect.getsource(getattr(module, name))
                self.assertEqual(source.count(old), 1)
                namespace = {}
                exec(compile(source.replace(old, new), "<mutante>", "exec"), vars(module), namespace)
                with patch.object(module, name, namespace[name]):
                    result = case.run()
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(result.failures, "mutante sobreviveu")


class HeadlessRequestBodyTests(unittest.TestCase):
    def test_interruption_waits_for_confirmation_without_fetching_a_reply(self):
        run = {"id": "abcdef012345", "agent": "codex", "account": {"name": "Teste"}, "status": "interrupted"}
        with patch.object(headless_request_cli, "_json_request") as request:
            summary, code = headless_request_cli._result(0, "", run, reused=True)
        request.assert_not_called()
        self.assertEqual((summary["status"], code), ("interrupted", 1))
        self.assertIn("confirmação", summary["mensagem"])

    def test_idempotency_canonicalizes_scope_and_distinguishes_accounts_and_labels(self):
        make = headless_request_cli.request_body
        first = make("Verifique o jogo", " ", ["Source/B.cpp", "Source/A.cpp"])
        self.assertEqual(first, make(" Verifique o jogo ", "", ["Source/A.cpp", "Source/B.cpp"]))
        key = headless_request_cli._request_id
        self.assertNotEqual(key(first, "", "account-1"), key(first, "outro", "account-1"))
        self.assertNotEqual(key(first, "", "account-1"), key(first, "", "account-2"))
        self.assertEqual(first["mode"], "edit")
        self.assertEqual(make(first["instruction"], "", [])["mode"], "read_only")

    def test_rejects_store_claimed_by_an_unrecognized_service(self):
        with (patch.object(run, "_service_port", return_value=8123),
              patch.object(run, "_headless_status", return_value={"mode": "other"})):
            with self.assertRaisesRegex(ValueError, "instância local ativa"):
                run._request_port(Path.cwd(), 8080)

    def test_edits_select_tools_for_unreal_and_pin_specifications_to_the_linked_commit(self):
        capabilities = {"engine": "unreal", "agents": [{"id": "codex", "billing": "subscription"}]}
        with patch.object(headless_request_cli, "_json_request", return_value={"git": {"head": "a" * 40}}) as http:
            options = headless_request_cli._submit_options(5050, "/project", {"agent": "codex"}, capabilities,
                                                          {"mode": "edit"}, ["docs/game.md"])
            self.assertEqual(options, {"transport": "app_server", "specs": [{"path": "docs/game.md", "revision": "a" * 40}]})
            http.assert_called_once_with(5050, "GET", "/project/context")
            for agent, engine, mode in [("claude", "unreal", "edit"), ("codex", "godot", "edit"),
                                        ("codex", "unreal", "read_only")]:
                self.assertEqual(headless_request_cli._submit_options(5050, "/project", {"agent": agent},
                                 dict(capabilities, engine=engine), {"mode": mode}, []), {})
            http.return_value = {"git": None}
            with self.assertRaisesRegex(ValueError, "commit Git"):
                headless_request_cli._submit_options(5050, "/project", {"agent": "codex"}, capabilities,
                                                     {"mode": "edit"}, ["docs/game.md"])


@unittest.skipUnless(os.name == "nt", "o Agent Runtime exige Windows")
class UnattendedCLITests(unittest.TestCase):
    """A preparação offline precisa de uma raiz sem coordenador ativo."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Mesmo sem o bootstrap da bancada, o filho filtrado deve resolver
        # o diretório padrão dentro do perfil descartável.
        self.store = Storage(root / "LiaStudioProjects")
        self.game = root / "fixture"
        self.game.mkdir()
        (self.game / "project.godot").write_text("config_version=5\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, LIA_PROJECTS_DIR=str(self.store.projects_dir)))
        self.enterContext(patch.object(run.owner_guard, "_state", None))
        run.resolve_root()
        self.enterContext(patch.object(engine_process, "_shutting_down", False))

    def test_unattended_preparation_reports_missing_project_without_skipping_next(self):
        pid = project_source.link(self.store, {"path": str(self.game)})["project_id"]
        absent = str(self.game / "projeto ausente 漢")
        entry = Path(run.__file__).resolve()
        parent = dict(os.environ, USERPROFILE=str(self.store.projects_dir.parent), PYTHONIOENCODING="ascii")
        env = run.coordinator_environment(parent, 8080)
        cli = engine_process.run_command([sys.executable, "-B", str(entry), "--prepare-unattended", absent, str(self.game)],
                                         cwd=entry.parent, env=env, timeout=20)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        result = json.loads(cli.stdout.decode("ascii"))
        failed, checked = result["projects"]
        self.assertEqual(failed["status"], "blocked")
        self.assertEqual(failed["project"], absent)
        self.assertEqual((checked["status"], checked["engine"]), ("checked", "godot"))
        self.assertEqual(checked["engine_installation"]["state"], "binding_required")
        self.assertEqual(result["coordinator_bind"], "127.0.0.1")
        self.assertEqual(result["firewall"], [])
        host_launch = "unelevated_session_required" if engine_process.windows_process_launch.elevated() else "available"
        self.assertEqual(result["host"], {"git_for_edits": "available", "worker_launch": host_launch})
        self.assertEqual([item["id"] for item in self.store.list_projects()], [pid])

    def test_interrupting_inspection_returns_a_report_and_restores_the_signal_handler(self):
        project_source.link(self.store, {"path": str(self.game)})
        original = signal.getsignal(signal.SIGINT)

        def interrupted(_storage, _paths, *, warm_toolchain, is_cancelled, progress):
            self.assertFalse(warm_toolchain)
            signal.raise_signal(signal.SIGINT)
            return {"cancelled": is_cancelled()}

        with (patch.object(sys, "argv", ["run.py", "--prepare-unattended", str(self.game)]),
              patch.object(windows_unattended, "preparation", side_effect=interrupted),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(run.main(), 130)
        self.assertEqual(json.loads(output.getvalue()), {"cancelled": True})
        self.assertEqual(signal.getsignal(signal.SIGINT), original)


@unittest.skipUnless(os.name == "nt", "o Agent Runtime exige Windows")
class HeadlessRequestCLITests(unittest.TestCase):
    def test_preparation_classifies_interactive_clients_and_missing_dependencies_without_launching(self):
        project_source.link(self.store, {"path": str(self.game)})
        contract = {"enabled": True, "agents": {
            "codex": {"executable": str(self.game / "missing.exe"), "billing": "subscription"},
            "claude": {"executable": sys.executable, "billing": "subscription"},
        }}
        with (patch.object(agent_runtime, "get_contract", return_value=contract),
              patch.object(engine_process, "path_executable", return_value=None),
              patch.object(engine_process.windows_process_launch, "elevated", return_value=True),
              patch.object(engine_process, "start") as launch):
            report = windows_unattended.preparation(self.store, [str(self.game)])
        self.assertEqual(report["host"], {"git_for_edits": "unavailable", "worker_launch": "unelevated_session_required"})
        project, = report["projects"]
        self.assertEqual({row["agent"]: row["readiness"] for row in project["clients"]},
                         {"codex": "executable_unavailable", "claude": "official_console_required"})
        launch.assert_not_called()

    def test_preparation_reports_only_authorized_subscription_accounts_without_opening_profiles(self):
        self.add_account("fora da política")
        self.update_account(self.other, "Desabilitada", enabled=False)
        agent_accounts.update(self.store, self.aid, {"name": "Principal", "enabled": True, "default": False,
                                                     "subscription_only": False})
        with (patch.object(agent_accounts, "probe") as probe,
              patch.object(agent_accounts, "profile_path") as profiles):
            def accounts():
                project, = windows_unattended.preparation(self.store, [str(self.game)])["projects"]
                client, = project["clients"]
                return client["authorized_accounts"]

            self.assertEqual(accounts(), [{"name": "Desabilitada", "readiness": "account_disabled"},
                                          {"name": "Principal", "readiness": "subscription_confirmation_required"}])
            self.update_account(self.aid, "Principal")
            self.assertIn({"name": "Principal", "readiness": "authentication_check_at_launch"}, accounts())
            grant, = headless.approval_status(self.store, self.pid)["requests"]
            headless.decide_approval(self.store, self.pid, grant["id"], {"decision": "revoke"})
            self.assertEqual(accounts(), [])
            probe.assert_not_called()
            profiles.assert_not_called()

    def test_engine_preparation_checks_the_selected_descriptor_and_executable_without_opening_an_editor(self):
        for kind, relative, content, exe in (
                ("godot", "project.godot", "config_version=5\n", "Godot.exe"),
                ("unity", "ProjectSettings/ProjectVersion.txt", "m_EditorVersion: 6000.0.1f1\n", "Unity.exe")):
            with self.subTest(engine=kind), patch.object(engine_process, "start") as launch:
                source = self.game / kind / "linked" / relative
                other = self.game / kind / "worktree" / relative
                for path in (source, other):
                    path.parent.mkdir(parents=True)
                    path.write_text(content, encoding="utf-8")
                editor = self.game / kind / exe
                editor.touch()
                pid = project_source.link(self.store, {"path": str(source)})["project_id"]
                def bind(path):
                    config = {"project_path": str(path), "executable": str(editor)}
                    if kind == "godot":
                        godot_runs.save_config(self.store, pid, config)
                    else:
                        editor_runs.save_config(self.store, pid, kind, {**config, "confirm": True})

                def inspect():
                    project, = windows_unattended.preparation(self.store, [str(source)])["projects"]
                    return project["engine_installation"]

                bind(other)
                self.assertEqual(inspect(), {"state": "project_mismatch", "binding_matches": False})
                bind(source)
                self.assertEqual(inspect(), {"state": "configured", "binding_matches": True})
                with patch.object(project_source, "context", return_value={"engine": {"id": kind, "descriptor": str(source)}}):
                    self.assertEqual(headless.engine_readiness(self.store, pid)["engine_installation"], inspect())
                    nested = headless.engine_readiness(self.store, pid, workspace=self.game / kind / "linked",
                                                       worktree=self.game / kind / "worktree")
                    self.assertFalse(nested["binding_matches"])
                    self.assertEqual(nested["engine_installation"]["state"], "project_mismatch")
                editor.unlink()
                report = inspect()
                self.assertEqual(report["state"], "unavailable")
                self.assertTrue(report["binding_matches"])
                self.assertTrue(report["reason"])
                launch.assert_not_called()

    def test_toolchain_preparation_uses_existing_owner_scope_without_starting_agent(self):
        game = self.game / "unreal"
        game.mkdir()
        descriptor = game / "Game.uproject"
        descriptor.write_text('{"FileVersion":3,"EngineAssociation":"5.9"}', encoding="utf-8")
        pid = project_source.link(self.store, {"path": str(descriptor)})["project_id"]
        install = {"verified": True, "version": "5.9.0", "label": "5.9", "root": str(game)}
        matching = {"action": headless.DEVELOPMENT, "state": "approved", "contract_matches": True,
                    "scope": {"engine_actions": ["build"]}, "workspace": str(self.game)}
        with (patch.object(agent_runtime, "get_contract", return_value={"enabled": True, "agents": {}}),
              patch.object(unreal_adapter, "discover_installs", return_value=[install]),
              patch.object(unreal_worker_inputs, "discover") as inputs,
              patch.object(engine_process.windows_process_launch, "elevated", return_value=False) as elevated,
              patch.object(headless, "approval_status", return_value={"requests": [{**matching, "state": "revoked"}]}) as policy,
              patch.object(engine_process, "start") as process):
            prepare = inputs.return_value.prepare
            denied, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(denied["worker_toolchain"], "development_scope_required")
            prepare.assert_not_called()
            policy.return_value = {"requests": [matching]}
            elevated.return_value = True
            denied, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(denied["worker_toolchain"], "unelevated_session_required")
            prepare.assert_not_called()
            elevated.return_value = False
            granted, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(granted["worker_toolchain"], "prepared")
            self.assertEqual(prepare.call_args.args[0], self.store.project_path(pid))
            policy.return_value = {"requests": [{**matching, "workspace": str(game)}]}
            wrong_scope, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(wrong_scope["worker_toolchain"], "development_scope_required")
            policy.return_value = {"requests": [matching]}

            def revoke_before_ready(_folder, _stopped, *, confirm_ready, progress):
                policy.return_value = {"requests": [{**matching, "state": "revoked"}]}
                confirm_ready()
                self.fail("a preparação prosseguiu após a revogação")

            prepare.side_effect = revoke_before_ready
            report = windows_unattended.preparation(self.store, [str(descriptor), str(self.game)], warm_toolchain=True)
            self.assertEqual(report["projects"][0]["worker_toolchain"], "development_scope_required")
            self.assertEqual(report["projects"][1]["status"], "checked")
            self.assertFalse(report["cancelled"])
            policy.return_value = {"requests": [matching]}

            def revoke_during_copy(_folder, stopped, **_options):
                self.assertFalse(stopped())
                policy.return_value = {"requests": [{**matching, "state": "revoked"}]}
                with patch.object(windows_unattended, "monotonic", return_value=float("inf")):
                    self.assertTrue(stopped())
                policy.return_value = {"requests": [matching]}
                self.assertTrue(stopped())
                raise StorageError("cópia interrompida")

            prepare.side_effect = revoke_during_copy
            revoked, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(revoked["worker_toolchain"], "development_scope_required")
            prepare.side_effect = StorageError("espaço local insuficiente para preparar a Unreal e guardar os artefatos")
            failed, = windows_unattended.preparation(self.store, [str(descriptor)], warm_toolchain=True)["projects"]
            self.assertEqual(failed["worker_toolchain"], "preparation_blocked")
            self.assertIn("espaço local insuficiente", failed["reason"])
            process.assert_not_called()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="lia-cli-request-"))).resolve()
        self.store = Storage(root / "studio")
        self.game = root / "Jogo de fixture"
        self.game.mkdir()
        (self.game / "project.godot").write_text('config_version=5\n[application]\nconfig/name="Fixture"\n', encoding="utf-8")
        for args in (("init", "-q"), ("add", "--", "."),
                     ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")):
            step = engine_process.run_command(["git", *args], cwd=self.game, env=env_for(EnvProfile.GIT, os.environ), timeout=20)
            self.assertEqual(step.returncode, 0, step.stderr)

        exe = root / "codex.exe"
        exe.touch()
        self.aid = self.add_account("Codex de trabalho")
        self.other = self.add_account("Outra conta")
        self.enterContext(patch.object(agent_runtime, "discover_clis", return_value={"codex": str(exe)}))
        self.enterContext(patch.object(agent_accounts, "probe", return_value={
            "state": "connected", "_identity": "a" * 64, "limits": [{"used_percent": 15}],
        }))
        self.enterContext(patch.object(resource_admission, "_sample", return_value=resource_admission.Sample(
            16 * 1024**3, 8 * 1024**3, 8,
        )))
        local_server.enroll_owner(self.store.projects_dir)
        request = {"path": str(self.game), "accounts": ["Codex de trabalho", "Outra conta"],
                   "write_roots": ["Source"], "engine_actions": []}
        preview = headless.development_policy(self.store, request)
        self.pid = headless.development_policy(self.store, {**request, "confirm": True, "revision": preview["revision"]})["project_id"]
        self.http = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        self.http.coordinator_only = True
        self.http.coordinator_mutation = threading.Lock()
        self.http.coordinator_stopping = False
        self.enterContext(patch.object(server, "storage", self.store))
        self.enterContext(patch.object(run, "default_projects_dir", return_value=self.store.projects_dir))
        self.ensure = self.enterContext(patch.object(run, "ensure"))
        self.addCleanup(self.ensure.assert_not_called)
        self.credentials = self.enterContext(patch.object(run.getpass, "getpass"))
        self.addCleanup(self.credentials.assert_not_called)
        self.enterContext(local_server.claim(self.store.projects_dir, self.http.server_address))
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.http.shutdown)
        stream = "\n".join(map(json.dumps, (
            {"type": "thread.started", "thread_id": "private-provider-session"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Resultado da fixture."}},
            {"type": "turn.completed"},
        )))
        self.start = self.enterContext(patch.object(engine_process, "start", return_value=FakeProcess(stdout=stream)))
        self.objective = "Confira a documentação do jogo."

    def add_account(self, name):
        aid = agent_accounts.create(self.store, {"name": name, "agent": "codex"})["id"]
        agent_accounts._remember_identity(self.store, aid, {"state": "connected", "_identity": "a" * 64})
        self.update_account(aid, name)
        return aid

    def update_account(self, aid, name, *, enabled=True):
        agent_accounts.update(self.store, aid, {"name": name, "enabled": enabled, "default": False, "subscription_only": True})

    def cli(self, mode, *, account="Codex de trabalho", label=None, paths=(), specs=()):
        cmd = ["run.py", mode, str(self.game), "--account", account, "--objective", self.objective]
        if label is not None:
            cmd.extend(("--request-label", label))
        for path in paths:
            cmd.extend(("--write-path", path))
        for path in specs:
            cmd.extend(("--spec", path))
        with (patch.object(sys, "argv", cmd), redirect_stdout(io.StringIO()) as out,
              redirect_stderr(io.StringIO()) as err):
            code = run.main()
        return code, json.loads(out.getvalue() or err.getvalue())

    def finish(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            found = agent_runtime.list_runs(self.store, self.pid)
            if found and all(item["finished_at"] for item in found):
                return found
            time.sleep(.025)
        self.fail("the fixture run did not finish")

    def test_delegates_reads_result_and_preserves_identity_after_a_rename_or_disable(self):
        self.assertEqual(self.cli("--result")[0], 1)
        self.assertEqual(planning.get_modules(self.store, self.pid), [])
        code, submitted = self.cli("--delegate")
        self.assertEqual(code, 0, submitted)
        self.assertFalse(submitted["reutilizada"])
        original, = self.finish()
        self.assertEqual(original["account"]["id"], self.aid)
        self.update_account(self.aid, "Renomeada", enabled=False)
        before = {path: path.read_bytes() for path in self.store.project_path(self.pid).glob("*.json")}
        for mode, name in (("--result", "Renomeada"), ("--delegate", "Renomeada"), ("--result", "Codex de trabalho")):
            code, result = self.cli(mode, account=name)
            self.assertEqual(code, 0, result)
            self.assertEqual((result["status"], result["conta"], result["resposta"], result["reutilizada"]),
                             ("completed", "Codex de trabalho", "Resultado da fixture.", True))
            rendered = json.dumps(result)
            self.assertNotIn(self.aid, rendered)
            self.assertNotIn("private-provider-session", rendered)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.start.assert_called_once()

    def test_separate_accounts_can_receive_the_same_goal_and_are_reused_independently(self):
        self.assertEqual(self.cli("--delegate")[0], 0)
        self.finish()
        code, submitted = self.cli("--delegate", account="Outra conta")
        self.assertEqual(code, 0, submitted)
        self.assertFalse(submitted["reutilizada"])
        records = self.finish()
        self.assertEqual([item["account"]["id"] for item in records], [self.aid, self.other])
        code, previous = self.cli("--delegate", account="Outra conta")
        self.assertEqual(code, 0, previous)
        self.assertTrue(previous["reutilizada"])
        self.assertEqual(self.start.call_count, 2)

    def test_scope_and_account_ambiguity_follow_the_existing_authority(self):
        code, error = self.cli("--delegate", paths=("Config/Outside.ini",))
        self.assertEqual(code, 1)
        self.assertIn("autoridade", error["erro"])
        with self.assertRaises(StorageError):
            agent_accounts.create(self.store, {"name": "Codex de trabalho", "agent": "claude"})
        # Um cadastro antigo ainda pode conter homônimos. A autorização tem de recusá-los.
        other = agent_accounts.create(self.store, {"name": "Conta legada", "agent": "claude"})
        legacy = self.store.read_structured_global(agent_accounts.NAME)
        legacy["accounts"][other["id"]]["name"] = "Codex de trabalho"
        self.store.write_structured_global(agent_accounts.NAME, legacy)
        code, error = self.cli("--delegate")
        self.assertEqual(code, 1)
        self.assertIn("mais de uma conta", error["erro"])
        self.start.assert_not_called()

    def test_edit_uses_versioned_spec_and_consults_previous_delivery_after_checkout_advances(self):
        spec = self.game / "design.md"
        spec.write_text("Critério de combate.\n" * 50, encoding="utf-8")
        def commit_spec():
            for args in (("add", "--", spec.name), ("-c", "user.name=Fixture", "-c",
                         "user.email=fixture@example.invalid", "commit", "-qm", "Critérios")):
                engine_process.run_command(["git", *args], cwd=self.game, env=env_for(EnvProfile.GIT, os.environ),
                                           timeout=20).check_returncode()
        commit_spec()
        request = {"paths": ["Source/Combat.cpp"], "specs": [spec.name]}
        code, submitted = self.cli("--delegate", **request)
        self.assertEqual(code, 0, submitted)
        first, = self.finish()
        refs = first["execution_policy"]["specs"]
        self.assertEqual([ref["path"] for ref in refs], [spec.name])
        spec.write_text("Novo critério.", encoding="utf-8")
        commit_spec()
        code, previous = self.cli("--result", **request)
        self.assertEqual(code, 0, previous)
        self.assertTrue(previous["reutilizada"])
        self.assertEqual(self.finish()[0]["execution_policy"]["specs"], refs)
        self.start.assert_called_once()

    def test_no_fallback_after_account_quota_error(self):
        with patch.object(agent_accounts, "probe", return_value={"state": "limited", "_identity": "a" * 64,
                                                                "limits": [{"used_percent": 100}]}):
            code, error = self.cli("--delegate")
        self.assertEqual(code, 1)
        self.assertIn("franquia", error["erro"])
        self.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
