"""Duas rotas iniciais; nenhuma execução de agente ou promoção de gates."""
import os
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import bootstrap, stages, start_routes, storage


class TestStartRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lia_start_routes_")
        self.addCleanup(self.tmp.cleanup)
        self.store = storage.Storage(Path(self.tmp.name))

    def test_each_type_supports_both_routes_without_relaxing_gates(self):
        for kind in ("game", "app", "sdk", "research", "art", "other"):
            for route in ("guided", "brief"):
                with self.subTest(kind=kind, route=route):
                    pid = self.store.create_project("Teste", project_type=kind, start_route=route)["id"]
                    store = storage.Storage(self.store.projects_dir)
                    entry = store.get_entry(pid)
                    self.assertEqual((entry["project_type"], entry["start_route"]), (kind, route))
                    gate = stages.evaluate(store, pid)
                    self.assertEqual(gate["status"], "blocked")
                    self.assertEqual("GDD.md" in str(gate["blockers"]), kind == "game")
                    answers = {"idea": "Organizar referências"}
                    if route == "brief":
                        with self.assertRaises(storage.StorageError):
                            bootstrap.run_bootstrap(store, pid, answers)
                        self.assertFalse(store.list_docs(pid))
                        answers["delivery"] = "Catálogo"
                    result = bootstrap.run_bootstrap(store, pid, answers)
                    journal = store.read_doc(pid, "JOURNAL.md")
                    self.assertIn("Docs iniciais gerados: PROJECT_BRIEF, ", journal)
                    self.assertEqual(journal.count("Etapa 0 (preparação) concluída"), 1)
                    self.assertEqual(set(result["docs"]) | {"JOURNAL.md"}, set(store.list_docs(pid)))
                    self.assertEqual("EXECUTION_BRIEF.md" in result["docs"], route == "brief")
                    self.assertEqual("GDD.md" in store.list_docs(pid), kind == "game")
                    if kind != "game":
                        text = "\n".join(store.read_doc(pid, d) for d in store.list_docs(pid))
                        self.assertNotRegex(text.lower(), "gdd|jogo|jogável|jogador|engine")
                        self.assertNotIn("Engine/perfil", str(store.read_structured(pid, "decisions.json")))
                    self.assertEqual(stages.evaluate(store, pid)["status"], "ready")
                    with self.assertRaises(storage.StorageError):
                        stages.advance(store, pid, "mvp", False, "Sem aprovação")
                    gate = stages.advance(store, pid, "mvp", True, "Revisado")
                    self.assertEqual(gate["stage"], "mvp")
                    self.assertIn("EXECUTION_NOT_VERIFIED", {b["code"] for b in gate["blockers"]})
                    self.assertEqual("jogável" in gate["stage_label"], kind == "game")

    def test_generic_preflight_and_journal_preserve_existing_bytes(self):
        pid = self.store.create_project("Pesquisa", project_type="research")["id"]
        folder = self.store.project_path(pid)
        journal = folder / "JOURNAL.md"
        journal.write_bytes(b"\xff")
        with self.assertRaises(storage.StorageError):
            bootstrap.run_bootstrap(self.store, pid, {"idea": "Estudo"})
        self.assertEqual(list(folder.iterdir()), [journal])
        original = b"linha\r\noutra\nmais\r"
        journal.write_bytes(original)
        with self.assertRaises(storage.StorageError):
            bootstrap.run_bootstrap(self.store, pid, {"idea": "Estudo", "references": [{"name": "\ud800"}]})
        self.assertEqual(list(folder.iterdir()), [journal])
        bootstrap.run_bootstrap(self.store, pid, {"idea": "Estudo"})
        self.assertTrue(journal.read_bytes().startswith(original))
        self.store.write_doc(pid, "SCOPE.md", "")
        self.assertEqual(stages.evaluate(self.store, pid)["status"], "blocked")

    def test_generic_bootstrap_does_not_replace_changed_temp_or_unrelated_gdd(self):
        pid = self.store.create_project("Aplicativo", project_type="app")["id"]
        folder = self.store.project_path(pid)
        unrelated = folder / "GDD.md"
        unrelated.write_bytes(b"\xff\r\n")
        read = Path.read_bytes

        def divergent(path):
            content = read(path)
            return content + b" " if path.suffix == ".tmp" and b"# Brief do Projeto" in content else content

        with patch.object(Path, "read_bytes", divergent), self.assertRaises(storage.StorageError):
            bootstrap.run_bootstrap(self.store, pid, {"idea": "Organizar notas"})
        self.assertEqual(list(folder.iterdir()), [unrelated])
        bootstrap.run_bootstrap(self.store, pid, {"idea": "Organizar notas"})
        self.assertEqual(stages.evaluate(self.store, pid)["status"], "ready")
        self.assertEqual(unrelated.read_bytes(), b"\xff\r\n")

    def test_recommendation_is_advisory_and_requires_explicit_choice(self):
        self.assertEqual(start_routes.recommend("Planejar meu aplicativo")["suggested"], "guided")
        self.assertEqual(start_routes.recommend("Preciso de um prompt para outro executor")["suggested"], "brief")
        self.assertEqual(start_routes.recommend("Organizar minha ideia e escrever GDD")["suggested"], "guided")
        self.assertIsNone(start_routes.recommend("Quero um brief e também organizar minha ideia")["suggested"])
        self.assertIsNone(start_routes.recommend("Quero fazer um jogo")["suggested"])
        self.assertFalse(start_routes.recommend("um prompt")["runtime_connected"])
        with self.assertRaises(storage.StorageError):
            start_routes.recommend("x" * 1001)
        self.assertEqual(self.store.list_projects(), [])

    def test_invalid_route_prevents_creation(self):
        for route in ("auto", "executor", None, 3, ""):
            with self.assertRaises(storage.StorageError):
                self.store.create_project("Jogo", start_route=route)
        self.assertEqual(self.store.list_projects(), [])

    def test_guided_legacy_entry_and_brief_converge_to_same_gate(self):
        guided = self.store.create_project("Guiado")
        self.assertEqual(guided["start_route"], "guided")
        # Índice anterior à seleção de rotas: não exigir migração ou nova coluna.
        index = self.store._read_index()
        index["projects"][0].pop("start_route")
        self.store._write_index(index)
        bootstrap.run_bootstrap(self.store, guided["id"], {"idea": "Explorar ilhas", "delivery": "ignorar no modo guiado"})
        self.assertNotIn("Entrega pretendida", {d["topic"] for d in self.store.read_structured(guided["id"], "decisions.json")})
        self.assertNotIn("EXECUTION_BRIEF.md", self.store.list_docs(guided["id"]))

        entry = self.store.create_project("Ilhas", start_route="brief")
        pid = entry["id"]
        answers = {"idea": "Explorar ilhas", "experience": "curiosidade", "delivery": "Protótipo para testar exploração",
                   "requirements": ["O jogador escolhe o caminho"],
                   "examples": ["Um farol pode orientar"],
                   "delegated": ["Escolher o movimento"], "engine": "Godot",
                   "references": [{"name": "Foto de montanha", "origin": "acervo privado", "use": "silhueta"}]}
        result = bootstrap.run_bootstrap(self.store, pid, answers)
        self.assertEqual(result["start_route"], "brief")
        self.assertEqual(result["phase"], "plan")
        self.assertEqual(self.store.get_entry(pid)["stage"], "preparation")
        self.assertEqual(set(self.store.list_docs(guided["id"])) | {"EXECUTION_BRIEF.md"},
                         set(self.store.list_docs(pid)))
        self.assertEqual({b["code"] for b in stages.evaluate(self.store, pid)["blockers"]},
                         {b["code"] for b in stages.evaluate(self.store, guided["id"])["blockers"]})
        draft = self.store.read_doc(pid, "EXECUTION_BRIEF.md")
        self.assertIn("[REQUISITO] O jogador escolhe o caminho", draft)
        self.assertIn("[EXEMPLO] Um farol pode orientar", draft)
        self.assertIn("[DELEGADO] Escolher o movimento", draft)
        self.assertNotIn("[REQUISITO] Um farol", draft)
        self.assertIn("não constitui instalação ou aprovação", draft)
        decisions = self.store.read_structured(pid, "decisions.json")
        self.assertIn("Entrega pretendida", {d["topic"] for d in decisions})
        self.assertIn("Autonomia delegada", {d["topic"] for d in decisions})
        self.assertEqual(next(d for d in decisions if d["topic"] == "Engine/perfil")["label"], "proposto")
        self.assertFalse(any("approved" in d for d in decisions))
        # Editar documentos canônicos não regenera nem executa o snapshot automaticamente.
        self.store.write_doc(pid, "GDD.md", "# Revisão humana\n")
        before = self.store.read_doc(pid, "EXECUTION_BRIEF.md")
        with self.assertRaises(storage.StorageError):
            bootstrap.run_bootstrap(self.store, pid, answers)
        self.assertEqual(self.store.read_doc(pid, "GDD.md"), "# Revisão humana\n")
        self.assertEqual(self.store.read_doc(pid, "EXECUTION_BRIEF.md"), before)

    def test_missing_decision_and_untrusted_inputs_do_not_become_delegation(self):
        pid = self.store.create_project("Jogo", start_route="brief")["id"]
        for answers in ({"idea": "X"}, {"delivery": "Protótipo"},
                        {"idea": "X", "delivery": "Protótipo", "delegated": "tudo"},
                        {"idea": "X", "delivery": "Protótipo", "requirements": ["x" * 501]},
                        {"idea": "X", "delivery": "Protótipo", "platform": "x" * 201},
                        {"idea": "X", "delivery": "Protótipo", "references": [{"origin": "sem nome"}]},
                        {"idea": "X", "delivery": "Protótipo", "references": [{"name": "n", "token": "não"}]}):
            with self.assertRaises(storage.StorageError):
                bootstrap.run_bootstrap(self.store, pid, answers)
        self.assertEqual(self.store.list_docs(pid), [])
        bootstrap.run_bootstrap(self.store, pid, {"idea": "Explorar ilhas", "delivery": "Protótipo"})
        decs = self.store.read_structured(pid, "decisions.json")
        self.assertEqual(next(d for d in decs if d["topic"] == "Autonomia delegada")["label"], "em aberto")
        text = self.store.read_doc(pid, "EXECUTION_BRIEF.md")
        self.assertIn("_não informado; confirme antes de enviar_", text)
        self.assertNotIn("[DELEGADO] tudo", text)

    def test_brief_symlink_preflight_preserves_all_existing_data(self):
        pid = self.store.create_project("Jogo", start_route="brief")["id"]
        folder = self.store.project_path(pid)
        outside = Path(self.tmp.name) / "private.md"
        outside.write_text("privado", encoding="utf-8")
        try:
            (folder / "EXECUTION_BRIEF.md").symlink_to(outside)
        except (OSError, NotImplementedError):
            if os.environ.get("LIA_EXIGE_LINKS") == "1":
                self.fail("Não foi possível criar o link simbólico exigido.")
            self.skipTest("symlink não disponível")
        with self.assertRaises(storage.StorageError):
            bootstrap.run_bootstrap(self.store, pid, {"idea": "Ilhas", "delivery": "Protótipo"})
        self.assertEqual(outside.read_text(encoding="utf-8"), "privado")
        self.assertFalse((folder / "PROJECT_BRIEF.md").exists())
        self.assertFalse((folder / "decisions.json").exists())

    def test_project_chat_is_passive_and_discussion_leaves_project_unchanged(self):
        # Mesmo a inicialização do armazenamento do servidor fica na pasta descartável.
        with patch.object(storage, "default_projects_dir", return_value=self.store.projects_dir):
            from app import server

        def files():
            return {path.relative_to(self.store.projects_dir): path.read_bytes()
                    for path in self.store.projects_dir.rglob("*") if path.is_file()}

        def request(path, body=None):
            handler = SimpleNamespace(path="/api/" + path, command="GET" if body is None else "POST",
                                      _body=body or {})
            return server.Handler._dispatch_api(handler)

        for kind in ("game", "app", "sdk", "research", "art", "other", None):
            with self.subTest(kind=kind):
                pid = self.store.create_project("Estudo", project_type=kind or "game")["id"]
                if kind is None:
                    index = self.store._read_index()
                    del next(p for p in index["projects"] if p["id"] == pid)["project_type"]
                    self.store._write_index(index)
                # Nomes históricos não autorizam reutilizar nem reclassificar dados do usuário.
                module = server.planning.create_module(self.store, pid, {"name": "Conversas"})
                server.planning.create_task(self.store, pid, module["id"], {"name": "Conversa livre"})
                before = files()
                gate = stages.evaluate(self.store, pid)
                with (patch.object(server, "storage", self.store),
                      patch.object(self.store, "_atomic_write", side_effect=AssertionError("escrita")),
                      patch.object(server.agent_runtime, "discover_clis", side_effect=AssertionError("CLI")),
                      patch.object(server.agent_accounts, "list_accounts", side_effect=AssertionError("contas")),
                      patch.object(server.agent_runtime, "list_runs", side_effect=AssertionError("execuções")),
                      patch.object(server.local_model_discovery, "probe_local_model", side_effect=AssertionError("sondagem")),
                      patch.object(server.local_model_chat, "chat", return_value={"answer": "OK"}) as chat):
                    request("projects")
                    project = request("projects/" + pid)
                    self.assertEqual(project["entry"]["id"], pid)
                    self.assertEqual(project["stage_gate"], gate)
                    chat.assert_not_called()
                    result = request("providers/local-model/chat",
                                     {"model": "fictício", "prompt": "Teste", "confirm": True})
                    self.assertEqual(result, ({"answer": "OK"}, 200))
                    chat.assert_called_once_with("Teste", "fictício", True)
                    self.assertEqual(stages.evaluate(self.store, pid), gate)
                    self.assertEqual(files(), before)

    def test_http_suggestion_creation_and_bootstrap(self):
        from app import server
        with patch.object(server, "storage", self.store):
            http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            base = f"http://127.0.0.1:{http.server_address[1]}"
            def post(path, body):
                with urlopen(Request(base + path, json.dumps(body).encode(),
                          {"Content-Type": "application/json"}, method="POST"), timeout=5) as reply:
                    return json.load(reply)
            try:
                info = post("/api/start-routes/recommend", {"intent": "prompt para outro executor"})
                self.assertEqual(info["suggested"], "brief")
                self.assertEqual(self.store.list_projects(), [])
                with self.assertRaises(HTTPError) as invalid:
                    post("/api/projects", {"name": "Errado", "start_route": "auto"})
                with invalid.exception as response:
                    self.assertEqual(response.code, 400)
                self.assertEqual(self.store.list_projects(), [])
                with self.assertRaises(HTTPError) as bad_type:
                    post("/api/projects", {"name": "Errado", "project_type": None})
                with bad_type.exception as response:
                    self.assertEqual(response.code, 400)
                self.assertEqual(self.store.list_projects(), [])
                generic = post("/api/projects", {"name": "Catálogo", "project_type": "app"})
                self.assertEqual(generic["project_type"], "app")
                self.assertEqual(generic["start_route"], "guided")
                with patch.object(server.engines, "get_profile", side_effect=AssertionError("engine")):
                    with urlopen(base + "/api/projects/" + generic["id"], timeout=5) as reply:
                        opened = json.load(reply)
                    self.assertEqual(opened["entry"]["project_type"], "app")
                    self.assertIsNone(opened["engine"])
                p = post("/api/projects", {"name": "Ilhas", "start_route": "brief"})
                self.assertEqual(p["project_type"], "game")
                self.assertEqual(p["start_route"], "brief")
                pid = p["id"]
                with self.assertRaises(HTTPError) as missing:
                    post(f"/api/projects/{pid}/bootstrap", {"answers": {"idea": "Ilhas"}})
                with missing.exception as response:
                    self.assertEqual(response.code, 400)
                result = post(f"/api/projects/{pid}/bootstrap", {"answers": {"idea": "Ilhas", "delivery": "Demo"}})
                self.assertIn("EXECUTION_BRIEF.md", result["docs"])
                with urlopen(base + f"/api/projects/{pid}", timeout=5) as reply:
                    detail = json.load(reply)
                self.assertEqual(detail["entry"]["start_route"], "brief")
                self.assertEqual(detail["stage_gate"]["stage"], "preparation")
                self.assertEqual(detail["recent_sessions"], [])
                # Índice antigo e decisões sem envelope. A consulta não faz migração.
                path = self.store.projects_dir / storage.INDEX_FILE
                index = json.loads(path.read_bytes())
                index["version"] = 1
                legacy = next(item for item in index["projects"] if item["id"] == pid)
                del legacy["project_type"], legacy["start_route"]
                original = json.dumps(index, indent=1).encode() + b"\r\n"
                path.write_bytes(original)
                decisions = self.store.project_path(pid) / "decisions.json"
                old_decisions = json.dumps(detail["decisions"]).encode()
                decisions.write_bytes(old_decisions)
                with patch.object(self.store, "_atomic_write", side_effect=AssertionError("escrita em GET")):
                    with urlopen(base + f"/api/projects/{pid}", timeout=5) as reply:
                        reopened = json.load(reply)
                self.assertEqual(reopened["entry"]["project_type"], "game")
                self.assertEqual(reopened["decisions"], detail["decisions"])
                self.assertEqual(reopened["stage_gate"], detail["stage_gate"])
                self.assertEqual((path.read_bytes(), decisions.read_bytes()), (original, old_decisions))
            finally:
                http.shutdown()
                http.server_close()
                worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
