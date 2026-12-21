"""Regressões de interoperabilidade. test_kernel fornece HTTP e a raiz da C0."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from http.client import HTTPConnection
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import textwrap
from unittest.mock import call, patch

from app.lia import kernel, lifecycle_registry as reg, local_server, project_folders, runtime_owner, storage
import run


class RecoveryCases:
    route = "/api/storage/accept-index"
    fake = "X" * 43

    def post(self, path, body):
        self.http.owner_verifier = local_server._digest_owner_token(self.fake)
        conn = HTTPConnection(*self.http.server_address, timeout=10)
        try:
            conn.request("POST", path, json.dumps(body), {"Authorization": "Bearer " + self.fake})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def change(self, **fields):
        with self.store.stage_lock:
            self.store._update_entry(self.pid, {"archived": False, "status": "ativo", **fields})
        self.store.kernel.attach()

    def divergent(self):
        self.store.archive_project(self.pid)
        self.change(name="Outro")
        issues = self.store.lifecycle_issues()
        self.assertEqual([i["code"] for i in issues], ["diverged"], "divergencia invisivel")
        return dict(project_id=self.pid, revision=issues[0]["revision"], confirm=True)

    def test_legacy(self):
        store = self.store
        beta = store.create_project("Beta")["id"]
        gamma = store.create_project("Gama")["id"]
        store.archive_project(self.pid)
        token = store.kernel.current(self.pid)["token"]
        with store.stage_lock:
            store._update_entry(beta, {"archived": True, "status": "arquivado"})
        store.write_doc(gamma, "GDD.md", "texto")
        self.change()
        self.assertEqual(store.kernel.current(self.pid)["state"], "open", "reabertura nao reconhecida")
        self.assertNotEqual(store.kernel.current(self.pid)["token"], token, "token reutilizado")
        self.assertEqual(store.kernel.current(beta)["state"], "archived")
        self.assertEqual(store.read_doc(gamma, "GDD.md"), "texto")
        path = store.kernel.registry.path
        before = path.read_bytes()
        log = json.loads(before).get("recovery_log", [])
        self.assertEqual({e["pid"] for e in log if e["action"] == "legacy-index"}, {self.pid, beta}, "sem auditoria")
        store.kernel.attach()
        self.assertEqual(path.read_bytes(), before)
        store.write_doc(self.pid, "GDD.md", "ok")
        store.reopen_project(beta)

    def test_legacy_index_only(self):
        store = self.store
        original = store._index_path.read_bytes()
        store.archive_project(self.pid)
        store._index_path.write_bytes(original)
        store.kernel.attach()
        self.assertEqual(store.kernel.current(self.pid)["state"], "open")
        registry = store.kernel.registry
        data = json.loads(registry.path.read_bytes())
        event = data["recovery_log"][-1]
        self.assertEqual((event["action"], event.get("evidence"), event.get("origin")),
                         ("legacy-index", "same-directory", "unknown"), "atribuiu autoria")
        expected = [dict(project_id=self.pid, seq=data["seq"], prior="archived", target="open",
                         evidence="same-directory", origin="unknown")]
        for _ in range(2):
            status, health = self.api_request("GET", "/api/storage/health", None)
            self.assertEqual((status, health["issues"]), (200, []))
            self.assertEqual(health.get("legacy_index_evidence"), expected, "sem evidencia do indice")
            store.kernel.attach()
        with patch.object(self.server, "_local_engine_access", return_value=False):
            self.assertEqual(self.api_request("GET", "/api/storage/health", None)[1]["legacy_index_evidence"], [])
        self.assertEqual(store._index_path.read_bytes(), original)
        store.write_doc(self.pid, "GDD.md", "ainda aberto")

    def test_legacy_trust(self):
        store = self.store
        original = store._index_path.read_bytes()
        store.archive_project(self.pid)
        registry = store.kernel.registry
        store._index_path.write_bytes(original)
        base = registry.path.read_bytes()
        reference = registry.reference.read_bytes()
        backup = registry.backup.read_bytes()
        for scenario in ("referencia diferente", "encerramento sujo", "backup avancado"):
            ref = json.loads(reference)
            registry.path.write_bytes(base)
            registry.backup.write_bytes(backup)
            if scenario == "referencia diferente":
                ref["anchor"]["generation"] = "f" * 32
            elif scenario == "encerramento sujo":
                raw = reg._encode(dict(json.loads(base), unclean_shutdown=True))
                registry.path.write_bytes(raw)
                ref["sha256"] = sha256(raw).hexdigest()
            else:
                registry.backup.write_bytes(reg._encode(dict(json.loads(base), seq=ref["seq"] + 1)))
            registry.reference.write_bytes(reg._encode(ref))
            store.kernel.attach()
            self.assertEqual(store.kernel.current(self.pid)["state"], "diverged", scenario)

    def test_registry_retry(self):
        store = self.store
        registry = store.kernel.registry
        atomic = registry._atomic
        store.write_doc(self.pid, "GDD.md", "preservar")
        attempts = []

        def once(path, raw, **kwargs):
            if path == registry.path:
                attempts.append(raw)
                if len(attempts) == 1:
                    raise OSError("fixture")
            atomic(path, raw, **kwargs)

        with (patch.object(registry, "_atomic", once), patch.object(reg.time, "sleep") as sleep,
              self.assertLogs(reg.__name__, "WARNING")):
            self.assertEqual(self.request("POST", "/archive")[0], 200, "nao recuperou a primeira troca")
        self.assertEqual(sleep.call_args_list, [call(0.02)], "sem espera")
        self.assertEqual(attempts[0], attempts[1])
        facts = registry._facts()
        self.assertEqual(facts.registry.version, facts.reference.version)
        self.assertEqual([e.get("retries") for e in facts.registry.data.get("recovery_log", [])
                          if e["action"] == "registry-retry"], [1], "sem auditoria da retomada")
        self.assertFalse(store.kernel.recovery_required)
        store.reopen_project(self.pid)
        self.assertEqual(store.read_doc(self.pid, "GDD.md"), "preservar")
        store.write_doc(self.pid, "GDD.md", "depois")
        store.create_project("Outro")
        store.archive_project(self.pid)

    def test_retry_phases(self):
        store = self.store
        store.archive_project(self.pid)
        registry = store.kernel.registry
        atomic = registry._atomic
        for i, (target, nth, after) in enumerate((
                (registry.path, 1, False), (registry.path, 1, True), (registry.path, 2, False),
                (registry.path, 2, True), (registry.reference, 1, False), (registry.backup, 1, False))):
            seen = []
            points = []

            def interrupt(path, raw, **kwargs):
                if path == target:
                    seen.append(raw)
                    if len(seen) == nth:
                        if after:
                            atomic(path, raw, **kwargs)
                        raise OSError("fixture")
                atomic(path, raw, **kwargs)

            change = store.archive_project if i % 2 else store.reopen_project
            token = store.kernel.current(self.pid)["token"]
            request = f"retry-{i}"
            with (patch.object(registry, "_atomic", interrupt), patch.object(registry, "hook", points.append),
                  self.assertLogs(reg.__name__, "WARNING")):
                result = change(self.pid, token=token, request_id=request)
            self.assertEqual(points, ["P1", "P2", "P3", "P4"], "fase repetida")
            if after:
                self.assertEqual(seen.count(seen[nth - 1]), 1, "replace repetido")
            facts = registry._facts()
            self.assertEqual(facts.registry.version, facts.reference.version)
            self.assertEqual(len(facts.registry.data["replay"][self.pid]), i + 2)
            self.assertEqual(result["current"]["state"], reg._state(store.get_entry(self.pid)))
            self.assertTrue(change(self.pid, token=token, request_id=request)["replayed"])
            self.assertFalse(store.kernel.recovery_required)

    def test_retry_persistent(self):
        store = self.store
        store.archive_project(self.pid)
        registry = store.kernel.registry
        atomic = registry._atomic
        before = registry.path.read_bytes(), store._index_path.read_bytes()
        attempts = []

        def fail(path, raw, **kwargs):
            if path == registry.path:
                attempts.append(raw)
                raise OSError("fixture")
            atomic(path, raw, **kwargs)

        with (patch.object(registry, "_atomic", fail), patch.object(reg.time, "sleep") as sleep,
              self.assertLogs(reg.__name__, "WARNING")):
            for _ in range(2):
                status, body = self.request("POST", "/reopen")
                self.assertEqual((status, body.get("code")), (409, "recovery_required"), "falha sem bloqueio")
                self.assertIn("reinicie o Studio", body["error"])
            self.assertEqual(len(attempts), 3, "tentativas ilimitadas")
            self.assertEqual(sleep.call_args_list, [call(0.02), call(0.05)], "backoff incorreto")
        self.assertTrue(store.kernel.recovery_required)
        self.assertFalse(store.kernel._pending)
        self.assertEqual(before, (registry.path.read_bytes(), store._index_path.read_bytes()))
        with self.assertRaisesRegex(storage.ProjectTransitionError, "recovery_required"):
            store.create_project("Bloqueado")
        issue, = store.lifecycle_issues()
        self.assertEqual((issue["code"], issue["message"]), ("recovery_required", storage.RECOVERY_ACTION))
        store.kernel.attach()
        store.reopen_project(self.pid)

    def test_retry_concurrent(self):
        store = self.store
        store.archive_project(self.pid)
        registry = store.kernel.registry
        atomic = registry._atomic
        for changed in (store._index_path, registry.path, registry.backup, registry.reference):
            before = changed.read_bytes()
            interrupted = False

            def fail(path, raw, **kwargs):
                nonlocal interrupted
                if path == registry.path and not interrupted:
                    interrupted = True
                    changed.write_bytes(before + b" ")
                    raise OSError("fixture")
                atomic(path, raw, **kwargs)

            with patch.object(registry, "_atomic", fail), self.assertLogs(reg.__name__, "WARNING"):
                status, body = self.request("POST", "/reopen")
            self.assertEqual((status, body.get("code")), (409, "recovery_required"), "retomada sem CAS")
            self.assertEqual(changed.read_bytes(), before + b" ", "perdeu alteracao concorrente")
            self.assertTrue(store.kernel.recovery_required)
            changed.write_bytes(before)
            store.kernel.attach()

    def test_retry_final_check(self):
        store = self.store
        store.archive_project(self.pid)
        registry = store.kernel.registry
        atomic = registry._atomic
        before = store._index_path.read_bytes()
        writes = []

        def change_after_retry(path, raw, **kwargs):
            if path == registry.path:
                writes.append(raw)
                if len(writes) == 1:
                    raise OSError("fixture")
            atomic(path, raw, **kwargs)
            if len(writes) == 2:
                store._index_path.write_bytes(before + b" ")

        with patch.object(registry, "_atomic", change_after_retry), self.assertLogs(reg.__name__, "WARNING"):
            status, body = self.request("POST", "/reopen")
        self.assertEqual((status, body.get("code")), (409, "recovery_required"), "liberou sem reler")
        self.assertTrue(store.kernel.recovery_required)
        self.assertEqual(store._index_path.read_bytes(), before + b" ")

    def test_changed_directory(self):
        self.store.archive_project(self.pid)
        folder = self.store.project_path(self.pid)
        folder.rename(folder.with_name("antes"))
        folder.mkdir()
        self.change()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged", "aceitou outra pasta")
        with self.assertRaises(storage.ProjectTransitionError):
            self.store.write_doc(self.pid, "GDD.md", "bloquear")
        self.change(status="arquivado")
        self.assertNotIn("revision", self.store.lifecycle_issues()[0])

    def test_manual(self):
        body = self.divergent()
        store = self.store
        registry = store.kernel.registry
        before = [p.read_bytes() for p in (registry.path, registry.backup, registry.reference)]
        self.assertEqual(self.api_request("POST", self.route, body)[0], 403, "sem proprietario")
        with patch.object(self.server, "_local_engine_access", return_value=False):
            self.assertEqual(self.post(self.route, body)[0], 403, "fora de loopback")
        self.assertEqual(self.post(self.route, dict(body, confirm=1))[0], 400, "sem confirmacao")
        self.assertEqual(self.post(self.route, dict(body, revision="0" * 64))[0], 409, "sem CAS")
        self.assertEqual(self.post(self.route, dict(body, extra=True))[0], 400, "corpo com extras")
        self.assertEqual(self.post(self.route, body), (200, dict(project_id=self.pid, state="open", replayed=False)))
        event = json.loads(registry.path.read_bytes())["recovery_log"][-1]
        self.assertEqual(event["action"], "accept-index")
        base = registry.reference.parent / (registry.reference.stem + ".recovery-" + event["backup"])
        self.assertTrue((base / "reference.json").is_file(), "referencia sem backup")
        self.assertEqual([(base / n).read_bytes() for n in ("registry.json", "registry.json.bak", "reference.json")],
                         before, "backup inexato")
        store.kernel.attach()
        self.assertEqual(self.post(self.route, body), (200, dict(project_id=self.pid, state="open", replayed=True)))
        self.assertEqual(len(list(base.parent.glob(registry.reference.stem + ".recovery-*"))), 1)
        store.write_doc(self.pid, "GDD.md", "ok")

    def test_precondition(self):
        body = self.divergent()
        for revision in ("z" * 64, "f" * 63, "f" * 65, "F" * 64, None, False):
            status, result = self.post(self.route, dict(body, revision=revision))
            self.assertEqual((status, result.get("code")), (428, "precondition_required"), "revisao malformada")
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")

    def test_health_loopback(self):
        body = self.divergent()
        path = "/api/storage/health"
        self.assertEqual(self.api_request("GET", path, None)[1]["issues"][0]["revision"], body["revision"])
        with patch.object(self.server, "_local_engine_access", return_value=False):
            status, health = self.api_request("GET", path, None)
        self.assertEqual(status, 200)
        self.assertNotIn("revision", health["issues"][0], "revisao fora de loopback")
        self.assertNotIn(body["revision"], str(health))

    def test_health_exclusions(self):
        self.divergent()
        store = self.store
        root = store._root_state
        for obj, name, value in ((store.kernel, "recovery_required", True), (root, "pending_deletes", {self.pid}),
                                 (root, "delete_blocked", {self.pid})):
            with patch.object(obj, name, value):
                self.assertFalse(any("revision" in i for i in store.lifecycle_issues()), name)
        registry = store.kernel.registry
        facts = registry._facts()
        for other, reason in ((replace(facts, terminal={self.pid: {}}), "terminal com revisao"),
                              (replace(facts, reference=reg._File(None)), "referencia ausente")):
            with patch.object(registry, "_facts", return_value=other):
                self.assertNotIn("revision", store.lifecycle_issues()[0], reason)
        with patch.object(store, "list_projects", return_value=store.list_projects() * 2):
            self.assertNotIn("revision", store.lifecycle_issues()[0], "id repetido")

    def test_backup_exclusive(self):
        self.divergent()
        registry = self.store.kernel.registry
        fixed = SimpleNamespace(hex="a" * 32)
        with self.store.stage_lock, patch.object(reg.uuid, "uuid4", return_value=fixed):
            facts = registry._facts()
            key = registry._preserve(facts)
            path = registry.reference.with_suffix(".recovery-" + key) / "registry.json"
            path.write_bytes(b"original")
            with self.assertRaises(FileExistsError, msg="backup reutilizado"):
                registry._preserve(facts)
            self.assertEqual(path.read_bytes(), b"original")

    def test_backup_location(self):
        self.divergent()
        registry = self.store.kernel.registry
        inside = self.store.projects_dir / "ref" / "reference.json"
        with self.store.stage_lock, patch.object(registry, "reference", inside):
            with self.assertRaisesRegex(reg.RegistryError, "dentro da raiz", msg="backup interno"):
                registry._preserve(registry._facts())
        self.assertFalse(inside.parent.exists())

    def test_backup_race(self):
        self.divergent()
        registry = self.store.kernel.registry
        before = registry.path.read_bytes()
        atomic = registry._atomic

        def concurrent(path, raw, **options):
            atomic(path, raw, **options)
            if path.name == "reference.json":
                registry.path.write_bytes(before + b" ")

        with self.store.stage_lock, patch.object(registry, "_atomic", concurrent):
            with self.assertRaisesRegex(reg.RegistryError, "durante o backup", msg="backup sem CAS"):
                registry._preserve(registry._facts())
        self.assertEqual(registry.path.read_bytes(), before + b" ")

    def test_accept_request(self):
        body = self.divergent()
        registry = self.store.kernel.registry
        token = self.store.kernel.current(self.pid)["token"]
        wrong = "accept-index-" + ("0" if body["revision"][0] != "0" else "1") + body["revision"][1:]
        before = registry.path.read_bytes()
        with self.store.stage_lock:
            with self.assertRaisesRegex(reg.RegistryError, "antes do aceite", msg="request sem revisao"):
                registry.transition(storage._IndexProjection(self.store), self.pid, "accept-index", token, wrong)
        self.assertEqual(registry.path.read_bytes(), before)
        self.assertEqual(self.post(self.route, body)[0], 200)
        self.assertEqual(self.post(self.route, dict(body, revision=wrong[-64:]))[0], 409)
        self.assertTrue(self.post(self.route, body)[1]["replayed"])

    def test_failed_backup(self):
        body = self.divergent()
        registry = self.store.kernel.registry
        before = registry.path.read_bytes()
        with patch.object(registry, "_preserve", side_effect=OSError):
            self.assertEqual(self.post(self.route, body)[0], 500)
        self.assertEqual(registry.path.read_bytes(), before)
        self.store.kernel.attach()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")

    def test_stale_confirmation(self):
        body = self.divergent()
        registry = self.store.kernel.registry
        path = self.store._index_path
        before = path.read_bytes()
        changed = before.replace(b"Outro", b"Novo")
        path.write_bytes(changed)
        self.assertEqual(self.post(self.route, body)[0], 409, "indice alterado aceito")
        path.write_bytes(before)

        def crash(point):
            if point == "P1":
                raise OSError

        with patch.object(registry, "hook", crash):
            self.assertEqual(self.post(self.route, body)[0], 500)
        path.write_bytes(changed)
        self.store.kernel.attach()
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged", "aceitou outro indice apos P1")
        self.assertEqual(json.loads(registry.path.read_bytes())["recovery_log"][-1]["action"], "accept-stale")
        self.assertEqual(self.post(self.route, body)[0], 409)

    def test_cli(self):
        self.divergent()
        root = self.store.projects_dir
        owner = SimpleNamespace(storage=self.store)
        with (patch.object(runtime_owner, "owned_runtime", return_value=nullcontext(owner)),
              patch.object(local_server, "owner_verifier", return_value=local_server._digest_owner_token(self.fake)),
              patch.object(run.getpass, "getpass", side_effect=["bad", "Y" * 43, self.fake, self.fake, self.fake]),
              patch("builtins.input", side_effect=["", "ACEITAR"]), patch("builtins.print")):
            with self.assertRaises(ValueError, msg="formato aceito"):
                run._private_owner_token()
            with self.assertRaises(storage.StorageError, msg="CLI sem dono"):
                run._accept_index(root, self.pid)
            self.assertEqual(run._accept_index(root, self.pid), 1, "CLI sem confirmacao")
            self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")
            self.assertEqual(run._accept_index(root, self.pid), 0)
            self.assertEqual(run._accept_index(root, self.pid), 0)
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "open")

    def test_cli_owner_change(self):
        self.divergent()
        owner = SimpleNamespace(storage=self.store)
        first = local_server._digest_owner_token(self.fake)
        with (patch.object(runtime_owner, "owned_runtime", return_value=nullcontext(owner)),
              patch.object(local_server, "owner_verifier", side_effect=[first, None]),
              patch.object(run, "_private_owner_token", return_value=self.fake),
              patch("builtins.input", return_value="ACEITAR"), patch("builtins.print")):
            with self.assertRaisesRegex(storage.StorageError, "mudou", msg="dono nao revalidado"):
                run._accept_index(self.store.projects_dir, self.pid)
        self.assertEqual(self.store.kernel.current(self.pid)["state"], "diverged")

    def test_cli_terminal(self):
        for stream in ("stdin", "stdout"):
            with (patch.object(run.sys, "argv", ["run.py", "--accept-index", self.pid]),
                  patch.object(run, "resolve_root", return_value=self.store.projects_dir),
                  patch.object(run.sys.stdin, "isatty", return_value=stream != "stdin"),
                  patch.object(run.sys.stdout, "isatty", return_value=stream != "stdout"),
                  patch.object(run, "_accept_index", return_value=0), patch.object(run.sys, "stderr")):
                with self.assertRaises(SystemExit, msg="CLI sem terminal") as error:
                    run.main()
                self.assertEqual(error.exception.code, 2)

    def test_registry_validation(self):
        self.store.archive_project(self.pid)
        data = self.store.kernel.registry._facts().registry.data
        for key, value in (("index", "x" * 64), ("confirmed", ""), ("root", [1, False]),
                           ("generation", "x"), ("entries", {"ausente": data["anchor"]["entries"][self.pid]})):
            with self.assertRaises(ValueError, msg="ancora invalida"):
                reg._validate(dict(data, anchor=dict(data["anchor"], **{key: value})), reference=False)
        for key, value in (("fields", "x"), ("internal", 1), ("disk", [1]), ("disk", [1, -1])):
            item = deepcopy(data)
            item["anchor"]["entries"][self.pid][key] = value
            with self.assertRaises(ValueError, msg="testemunha invalida"):
                reg._validate(item, reference=False)
        with self.assertRaises(ValueError, msg="quarentena desconhecida"):
            reg._validate(dict(data, quarantined=["ausente"]), reference=False)
        for i in range(65):
            reg._audit(data, "fixture", n=i)
        self.assertEqual([e["n"] for e in data["recovery_log"]], list(range(1, 65)), "log sem limite")
        with self.assertRaises(ValueError, msg="aceitou log excessivo"):
            reg._validate(dict(data, recovery_log=[{}] * 65), reference=False)

    def test_revision_inputs(self):
        self.store.archive_project(self.pid)
        with self.store.stage_lock:
            evidence = storage._IndexProjection(self.store).evidence({})
        original = reg.accept_revision(self.pid, evidence, "a" * 64)
        for key, value in (("root", [0, 0]), ("index", "b" * 64), ("entries", {})):
            self.assertNotEqual(original, reg.accept_revision(self.pid, dict(evidence, **{key: value}), "a" * 64),
                                "revisao sem evidencia")
        self.assertNotEqual(original, reg.accept_revision(self.pid, evidence, "b" * 64), "revisao sem registro")
        self.assertNotEqual(reg.accept_revision("um", evidence, ""), reg.accept_revision("dois", evidence, ""),
                            "revisao sem pid")

    def test_root_only(self):
        store = self.store
        root = store.projects_dir
        other = store.create_project("Segundo")["id"]
        store.write_doc(other, "GDD.md", "original")
        snap = root.with_name(root.name + "-saved")
        shutil.copytree(root, snap)
        store.archive_project(self.pid)
        previous = json.loads(store.kernel.registry.reference.read_bytes())
        root.rename(root.with_name(root.name + "-after"))
        snap.rename(root)
        fresh = storage.Storage(root)
        fresh.kernel.attach()
        data = json.loads(fresh.kernel.registry.path.read_bytes())
        self.assertEqual([p["state"] for p in data["projects"].values()], ["open", "open"], "falsa divergencia")
        self.assertGreater(data["seq"], previous["seq"])
        self.assertNotEqual(data["anchor"]["generation"], previous["anchor"]["generation"])
        self.assertEqual(data["recovery_log"][-1]["action"], "restore-root")
        self.assertEqual(fresh.read_doc(other, "GDD.md"), "original")
        fresh.write_doc(self.pid, "GDD.md", "depois")
        fresh.archive_project(other)

    def moved_reconcile(self, pid, **fields):
        """Raiz trocada (restauracao do par) com reabertura por escritor antigo. Devolve o estado final."""
        store = self.store
        store.archive_project(pid)
        with store.stage_lock:
            registry = store.kernel.registry
            facts = registry._facts()
            anchor = facts.registry.data["anchor"]
            self.assertIn("confirmed", anchor)
            self.assertIn(pid, anchor["entries"])
            store._update_entry(pid, {"archived": False, "status": "ativo", **fields})
            projection = storage._IndexProjection(store)
            observed = projection.evidence({})
            observed.update(root=[0, 0], previous=anchor["confirmed"])
            data = registry._reconcile(facts.registry, reg._entries(projection), facts,
                                       observed=observed, legacy=True).data
        return data["projects"][pid]["state"], data

    def test_moved_root_proof(self):
        """Raiz movida aceita a reabertura so com os mesmos campos (M07) e pasta interna (M17)."""
        state, data = self.moved_reconcile(self.pid)
        self.assertEqual(state, "open", "raiz movida nao aceitou reabertura comprovada")
        self.assertEqual(data["recovery_log"][-2]["action"], "restore-pair")
        self.assertEqual(data["recovery_log"][-1]["evidence"], "restored-pair")

    def test_moved_root_fields_differ(self):
        state, _ = self.moved_reconcile(self.pid, name="Outro")
        self.assertEqual(state, "diverged", "raiz movida aceitou campos diferentes")

    def test_moved_root_external_folder(self):
        outside = self.store.projects_dir.parent / "externa-g11"
        other = self.store.create_project("Externo", str(outside))["id"]
        with self.store.stage_lock:
            entry = self.store._read_index()["projects"][-1]
        self.assertNotEqual(self.store.project_path(other).parent, self.store.projects_dir, "fixture interna")
        state, _ = self.moved_reconcile(other)
        self.assertEqual(state, "diverged", "raiz movida aceitou pasta externa")

    def test_terminal_witness_in_backup(self):
        """Um PID terminal visto so no .bak nao e revivido pela reabertura do indice (cenario do M06)."""
        store = self.store
        original = store._index_path.read_bytes()
        store.archive_project(self.pid)
        registry = store.kernel.registry
        data = json.loads(registry.path.read_bytes())
        forged = reg.mark_deleted(data, self.pid)
        forged["seq"] = forged["deleted"][self.pid]["seq"] = data["seq"] - 1
        registry.backup.write_bytes(reg._encode(forged))
        self.assertEqual(reg._read(registry.backup).version.seq, data["seq"] - 1, "fixture do .bak invalida")
        store._index_path.write_bytes(original)
        store.kernel.attach()
        self.assertNotEqual(store.kernel.current(self.pid)["state"], "open", "revive PID terminal")

    def test_terminal_restore(self):
        root = self.store.projects_dir
        saved = root.with_name(root.name + "-saved")
        shutil.copytree(root, saved)
        self.store.delete_project(self.pid, True)
        root.rename(root.with_name(root.name + "-after"))
        saved.rename(root)
        fresh = storage.Storage(root)
        fresh.kernel.attach()
        self.assertEqual(fresh.kernel.current(self.pid)["state"], "deleted")
        with self.assertRaises(storage.ProjectTransitionError):
            fresh.write_doc(self.pid, "GDD.md", "bloquear")

    def test_restore_proof(self):
        store = self.store
        store.archive_project(self.pid)
        with store.stage_lock:
            registry = store.kernel.registry
            facts = registry._facts()
            observed = storage._IndexProjection(store).evidence({})
        ref = facts.reference.data
        pid = self.pid
        initial = replace(facts, registry=reg._File(None), backup=reg._File(None))
        observed["index"] = ref["anchor"]["index"]
        self.assertEqual(reg._restored_projects(initial, observed), {pid})
        changed = deepcopy(observed)
        changed["entries"][pid]["fields"] = "0" * 64
        self.assertEqual(reg._restored_projects(initial, changed), set(), "restaurou campos alterados")
        changed = deepcopy(observed)
        changed["entries"][pid].update(disk=[0, 0], internal=False)
        self.assertEqual(reg._restored_projects(initial, changed), set(), "restaurou pasta externa")
        self.assertEqual(reg._restored_projects(replace(initial, terminal={pid: {"seq": 1}}), observed),
                         set(), "contou exclusao terminal")
        self.assertEqual(reg._restored_projects(replace(initial, tombstones={pid: {"phase": "blocked"}}), observed),
                         set(), "contou exclusao pendente")
        blocked = replace(initial.reference, data=dict(ref, quarantined=[pid]))
        self.assertEqual(reg._restored_projects(replace(initial, reference=blocked), observed),
                         set(), "ignorou quarentena da referencia")
        other = dict(observed, index="0" * 64)
        self.assertEqual(reg._restored_projects(initial, other), set(), "indice desconhecido")
        previous = deepcopy(facts)
        previous.registry.data["seq"] -= 1
        self.assertEqual(reg._restored_projects(previous, other), set(), "raiz nao substituida")
        other["root"] = [0, 0]
        self.assertEqual(reg._restored_projects(previous, other), {pid})
        previous.registry.data["anchor"]["generation"] = "0" * 32
        self.assertEqual(reg._restored_projects(previous, other), set(), "geracao desconhecida")

    def test_previous_fields(self):
        store = self.store
        root = store.projects_dir
        store.archive_project(self.pid)
        saved = root.with_name(root.name + "-changed")
        shutil.copytree(root, saved)
        index = saved / storage.INDEX_FILE
        data = json.loads(index.read_bytes())
        data["projects"][0]["name"] = "Mudou"
        index.write_text(json.dumps(data), encoding="utf-8")
        store.reopen_project(self.pid)
        root.rename(root.with_name(root.name + "-original"))
        saved.rename(root)
        fresh = storage.Storage(root)
        fresh.kernel.attach()
        event = fresh.kernel.registry._facts().registry.data["recovery_log"][-1]
        self.assertEqual(event["recovered"], 0, "restaurou metadados trocados")
        self.assertEqual(fresh.get_entry(self.pid)["name"], "Mudou")

    def test_evidence_guards(self):
        store = self.store
        other = store.create_project("Outro")["id"]
        folder = store.project_path(self.pid)
        nested = folder / "aninhado"
        nested.mkdir()
        reserved = folder.with_name(".A.pending-delete-0123abcd")
        reserved.mkdir()
        projection = storage._IndexProjection(store)
        with store.stage_lock:
            def entries(**options):
                return set(projection.evidence({}, **options)["entries"])

            original = store._read_index()
            self.assertEqual(entries(only=self.pid), {self.pid}, "ignorou filtro")
            for target, reason in ((folder, "alias fisico"), (nested, "aninhamento")):
                index = deepcopy(original)
                index["projects"][1].update(folder=str(target), location=str(target))
                store._write_index(index)
                self.assertEqual(entries(), set(), reason)
                self.assertEqual(entries(only=self.pid), set(), "alias individual")
            index = deepcopy(original)
            index["projects"][0].update(folder=str(reserved), location=str(reserved))
            store._write_index(index)
            self.assertEqual(entries(), {other}, "pasta em quarentena")
            index = deepcopy(original)
            index["projects"][0]["updated"] = "2000-01-01T00:00:00+00:00"
            store._write_index(index)
            self.assertEqual(entries(), {other}, "data anterior")
            self.assertEqual(entries(manual=True), {self.pid, other})
            store._write_index(original)
            stone = dict(original=str(nested), staged=str(reserved))
            self.assertEqual(set(projection.evidence({self.pid: dict(stone, original=str(reserved))})["entries"]),
                             {other}, "pid reservado")
            self.assertEqual(set(projection.evidence({other: stone})["entries"]), set(), "reserva sobreposta")
            with patch.object(project_folders, "directory", return_value=None):
                self.assertEqual(entries(), set(), "sem identidade")

    def test_earlier_generation(self):
        store = self.store
        root = store.projects_dir
        store.archive_project(self.pid)
        saved = root.with_name(root.name + "-earlier")
        shutil.copytree(root, saved)
        store.reopen_project(self.pid)
        previous = json.loads(store.kernel.registry.reference.read_bytes())["seq"]
        root.rename(root.with_name(root.name + "-latest"))
        saved.rename(root)
        restored = storage.Storage(root)
        restored.kernel.attach()
        self.assertEqual(restored.kernel.current(self.pid)["state"], "archived")
        self.assertTrue(restored.get_entry(self.pid)["archived"])
        self.assertGreater(json.loads(restored.kernel.registry.reference.read_bytes())["seq"], previous)
        restored.reopen_project(self.pid)

    def test_quarantine(self):
        with patch.object(storage.shutil, "rmtree", side_effect=PermissionError):
            with self.assertRaises(storage.StorageError):
                self.store.delete_project(self.pid, True)
        registry = self.store.kernel.registry
        stone = json.loads(registry.path.read_bytes())["tombstones"][self.pid]
        Path(stone["original"]).mkdir()
        self.store.kernel.attach()
        (self.store.projects_dir / ".other.pending-delete-0123abcd").mkdir()
        status, health = self.api_request("GET", "/api/storage/health", None)
        self.assertEqual(status, 200)
        self.assertEqual(health["quarantine_count"], 2, "quarentena invisivel")
        self.assertEqual({i["phase"] for i in health["issues"] if i["code"] == "quarantine"},
                         {"blocked", "untracked"})
        self.assertTrue(Path(stone["staged"]).exists())
        self.assertNotIn(stone["staged"], str(health))

    def test_export(self):
        store = self.store
        store.write_doc(self.pid, "GDD.md", "texto")
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        self.assertEqual(self.request("POST", "/export", body)[0], 403, "export sem dono")
        self.assertEqual(self.post(route, dict(body, confirm=1))[0], 400)
        for names in (["../GDD.md"], ["JOURNAL.md"], ["assets.json"], ["GDD.md"] * 2, []):
            self.assertEqual(self.post(route, dict(body, documents=names))[0], 400, "lista insegura")
        observed = []
        send = self.server._send_json

        def sending(*args):
            gate = store.kernel._gates[self.pid]
            observed.append((gate.transmitting(), store.stage_lock.held_by_me()))
            send(*args)

        with patch.object(self.server, "_send_json", sending):
            self.assertEqual(self.post(route, body), (200, dict(schema_version=1, project_id=self.pid,
                                                                documents={"GDD.md": "texto"})))
        self.assertEqual(observed, [(True, False)], "envio sem lease")
        with store.export_documents(self.pid, ["GDD.md"], confirm=True):
            with self.assertRaisesRegex(kernel.KernelError, "inflight"):
                store.archive_project(self.pid)
        path = store.project_path(self.pid) / "GDD.md"
        os.link(path, path.with_suffix(".copy"))
        self.assertEqual(self.post(route, body)[0], 400, "hardlink exportado")
        path.with_suffix(".copy").unlink()
        path.write_bytes(b"SQLite format 3\0")
        self.assertEqual(self.post(route, body)[0], 400)
        path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        self.assertEqual(self.post(route, body)[0], 400)
        store.archive_project(self.pid)
        self.assertEqual(self.post(route, body)[0], 409)
        self.change(name="Divergente")
        self.assertEqual(self.post(route, body)[0], 409)

    def test_export_quarantined(self):
        """M24: o registro em quarentena barra a exportacao mesmo sem delete_blocked atualizado."""
        store = self.store
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        store.write_doc(self.pid, "GDD.md", "texto")
        store.archive_project(self.pid)
        store.reopen_project(self.pid)
        self.assertEqual(self.post(route, body)[0], 200, "fixture sem exportar")
        with store.stage_lock:
            registry = store.kernel.registry
            facts = registry._facts()
            data = deepcopy(facts.registry.data)
            data.update(quarantined=[self.pid], seq=facts.next_seq, sha_prev=facts.registry.version.sha)
            registry._commit(data, facts)
            self.assertNotIn(self.pid, store._root_state.delete_blocked, "fixture ja bloqueada")
        status, error = self.post(route, body)
        self.assertEqual((status, error.get("code")), (409, "diverged"), "exportou projeto em quarentena")

    def test_export_identity(self):
        store = self.store
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        store.write_doc(self.pid, "GDD.md", "original")
        store.archive_project(self.pid)
        store.reopen_project(self.pid)
        self.assertEqual(self.post(route, body)[0], 200)
        with patch.object(store._root_state, "pending_deletes", {self.pid}):
            self.assertEqual(self.post(route, body)[0], 409)
        folder = store.project_path(self.pid)
        folder.rename(folder.with_name("original"))
        folder.mkdir()
        (folder / "GDD.md").write_bytes(b"outra pasta")
        self.assertEqual(self.post(route, body)[0], 409, "exportou pasta substituida")

    def test_export_owner(self):
        path = self.store.project_path(self.pid) / "GDD.md"
        path.write_text("antes " + self.fake + " depois", encoding="utf-8")
        route = f"/api/projects/{self.pid}/export"
        verification = (local_server._digest_owner_token(self.fake),)
        with patch.object(storage.owner_guard, "_state", (self.store.projects_dir, verification)):
            status, body = self.post(route, dict(documents=["GDD.md"], confirm=True))
        self.assertEqual(status, 400, "exportou credencial local")
        self.assertNotIn(self.fake, str(body))

    def test_export_secrets(self):
        examples = (
            "api_key=exemplo-ficticio", 'X-API-Key: "exemplo com espaços"', '"apiKey": "ficticia"',
            "AWS_SECRET_ACCESS_KEY=exemplo-ficticio", "client_secret='exemplo ficticio'",
            "password=teste", "token: teste", "bEaReR exemplo.de-teste/123==",
            "eyJ" + "a" * 15 + ".payload.assinatura", "AKIA" + "A" * 16, "ASIA" + "B" * 16,
            "AIza" + "c" * 35, "ghp_" + "x" * 36, "github_pat_" + "a" * 62,
            "sk-" + "k" * 48, "sk-proj-" + "a_" * 24, "sk-ant-" + "x" * 32,
            "glpat-" + "A" * 23, "xoxb-" + "0" * 36,
            "-----BEGIN RSA PRIVATE KEY-----\nficticio\n-----END RSA PRIVATE KEY-----",
            "-----BEGIN CERTIFICATE-----\nexemplo\n-----END CERTIFICATE-----",
        )
        text = "Resumo público\n" + "\n".join(examples) + "\nFim"
        self.store.write_doc(self.pid, "GDD.md", text)
        self.store.write_doc(self.pid, "SCOPE.md", "Texto\n-----BEGIN PRIVATE KEY-----\nficticio")
        route = f"/api/projects/{self.pid}/export"
        status, payload = self.post(route, dict(documents=["GDD.md", "SCOPE.md"], confirm=True))
        self.assertEqual(status, 200)
        self.assertFalse(any(value in str(payload) for value in examples), "segredo exportado")
        exported = payload["documents"]
        self.assertEqual(exported["GDD.md"].count("[***]"), len(examples), "padrao sem mascara")
        self.assertNotIn("ficticio", str(payload))
        self.assertNotIn("exemplo", str(payload))
        self.assertTrue(exported["GDD.md"].startswith("Resumo público\n"))
        self.assertTrue(exported["GDD.md"].endswith("\nFim"))
        self.assertEqual(exported["SCOPE.md"], "Texto\n[***]")
        self.assertEqual(self.store.read_doc(self.pid, "GDD.md"), text, "alterou o original")

    def test_export_total(self):
        folder = self.store.project_path(self.pid)
        names = ["GDD.md", "SCOPE.md"]
        for name in names:
            (folder / name).write_bytes(b" " * (3 * 1024 * 1024))
        route = f"/api/projects/{self.pid}/export"
        status, result = self.post(route, dict(documents=names, confirm=True))
        self.assertEqual(status, 400, "limite nao cumulativo")
        self.assertNotIn("documents", result)
        (folder / names[1]).write_bytes(b" " * (1024 * 1024))
        with self.store.export_documents(self.pid, names, confirm=True) as response:
            self.assertEqual(sum(map(len, response["documents"].values())), 4 * 1024 * 1024)

    def test_export_contract(self):
        store = self.store
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=["GDD.md"], confirm=True)
        store.write_doc(self.pid, "GDD.md", "texto")
        self.assertEqual(self.post(route, dict(body, dest_dir="privado"))[0], 400, "exportacao com extras")
        self.assertEqual(self.post(route, {"dest_dir": "privado"})[0], 400)
        with patch.object(self.server, "_local_engine_access", return_value=False):
            self.assertEqual(self.post(route, body)[0], 403, "exportacao remota")
        store.archive_project(self.pid)
        store.reopen_project(self.pid)
        registry = store.kernel.registry
        facts = registry._facts()
        with patch.object(registry, "_facts", return_value=replace(facts, terminal={self.pid: {}})):
            self.assertEqual(self.post(route, body)[0], 409, "exportou terminal")
        changed = deepcopy(facts)
        changed.registry.data["projects"][self.pid]["state"] = "archived"
        with patch.object(registry, "_facts", return_value=changed):
            self.assertEqual(self.post(route, body)[0], 409, "registro arquivado")
        with patch.object(registry, "_facts", return_value=replace(facts, reference=reg._File(None))):
            self.assertEqual(self.post(route, body)[0], 409, "par nao confirmado")
        with patch.object(store.kernel, "registered", False):
            self.assertEqual(self.post(route, body)[0], 409, "registro nao carregado")
        with store.stage_lock:
            store._update_entry(self.pid, dict(archived=True, status="arquivado"))
        self.assertEqual(self.post(route, body)[0], 409, "indice arquivado")

    def test_export_changes(self):
        store = self.store
        folder = store.project_path(self.pid)
        path = folder / "GDD.md"
        store.write_doc(self.pid, path.name, "texto")
        alternative = store._index_path.stat()
        route = f"/api/projects/{self.pid}/export"
        body = dict(documents=[path.name], confirm=True)
        component = project_folders._regular_component
        check = project_folders.directory

        def changed_component(candidate):
            if candidate == path:
                return next(files)
            return component(candidate)

        # No primeiro caso o caminho volta ao objeto inicial antes do segundo lstat.
        # Só fstat distingue o arquivo aberto durante a troca.
        for files, reason in ((iter([alternative, alternative]), "abriu outro arquivo"),
                              (iter([path.stat(), alternative]), "arquivo trocado depois")):
            with patch.object(project_folders, "_regular_component", changed_component):
                self.assertEqual(self.post(route, body)[0], 400, reason)
        with patch.object(project_folders, "directory", side_effect=[check(folder), check(folder), check(folder.parent)]):
            self.assertEqual(self.post(route, body)[0], 400, "pasta trocada depois")
        entry = store.get_entry(self.pid)
        store.kernel.current(self.pid)
        with patch.object(store, "get_entry", side_effect=[entry, dict(entry, name="Outra")]):
            self.assertEqual(self.post(route, body)[0], 400, "entrada trocada depois")

    def test_siblings(self):
        directory = SimpleNamespace(name="A", is_dir=lambda **_: True,
                                    stat=lambda **_: SimpleNamespace(st_file_attributes=1024))
        with patch.object(os, "scandir", return_value=nullcontext([directory])):
            self.assertEqual(project_folders.ordinary_children(self.store.projects_dir), set(), "reparse ignorado")
        with patch.object(project_folders, "canonical", wraps=project_folders.canonical) as resolved:
            self.store.create_project("B")
            self.assertNotIn(self.store.project_path(self.pid), [c.args[0] for c in resolved.call_args_list])

    def test_ancestors(self):
        root = self.store.projects_dir
        folder = self.store.project_path(self.pid)
        entries = [dict(id="a", folder=str(folder)), dict(id="b", folder=folder.name)]
        self.assertEqual(project_folders.ancestors(entries, root), {"a", "b"}, "alias sem bloqueio")

    def test_index_validation(self):
        store = self.store
        before = store._index_path.read_bytes()
        backup = store._backup_path(store._index_path)
        index = store._read_index()
        store._index_path.write_bytes(b"{")
        with self.assertRaisesRegex(storage.StorageError, "JSON inválido", msg="pulou validacao do indice"):
            store._write_index(index)
        self.assertEqual(store._index_path.read_bytes(), b"{")
        self.assertEqual(backup.read_bytes(), before)

    def test_recovery_mutants(self):
        corpus = (*MUTANTS, *review_mutants(self.server))
        self.assertEqual(len(corpus), 75, "corpus incompleto")
        self.assertEqual(len({row[:4] for row in corpus}), len(corpus), "mutante duplicado")
        for obj, name, old, new, oracle, reason in corpus:
            with self.subTest(function=name, target=old):
                fn = getattr(obj, name)
                source = textwrap.dedent(inspect.getsource(fn))
                self.assertEqual(source.count(old), 1, "alvo ambiguo")
                self.assertNotEqual(old, new)
                env = {}
                code = "from __future__ import annotations\n" + source.replace(old, new)
                exec(compile(code, "<mutant>", "exec"), inspect.unwrap(fn).__globals__, env)
                with (patch.object(obj, name, env[name]),
                      patch.object(storage, "accept_revision", reg.accept_revision),
                      patch.object(self.server, "storage", runtime_owner.StorageProxy())):
                    result = type(self)("test_" + oracle).run()
                self.assertEqual(result.testsRun, 1)
                self.assertFalse(result.errors or result.skipped or result.expectedFailures or result.unexpectedSuccesses,
                                 result.errors)
                self.assertEqual(len(result.failures), 1, "mutante vivo")
                self.assertIn(reason, result.failures[0][1].split("AssertionError: ")[-1])


def review_mutants(server):
    # Os seis efeitos descritos na revisão independente, na ordem M20, M22,
    # M26, M28, M10 e M09. Cada morte exige a asserção específica do oráculo.
    return (
        (storage.Storage, "recover_index_state", 'not re.fullmatch("[0-9a-f]{64}", revision)', "False",
         "precondition", "revisao malformada"),
        (storage.Storage, "export_documents", "redact(text) != text", "False", "export_owner", "exportou credencial local"),
        (storage.Storage, "export_documents", "limit -= len(raw)", "limit = 4 * 1024 * 1024 - len(raw)",
         "export_total", "limite nao cumulativo"),
        (server.Handler, "_dispatch_api", 'issue.pop("revision", None)', "pass", "health_loopback", "revisao fora de loopback"),
        (reg.LifecycleRegistry, "_preserve", "directory.resolve().is_relative_to(self.path.parent.resolve())", "False",
         "backup_location", "backup interno"),
        (reg.LifecycleRegistry, "_preserve", "self._facts() != facts", "False", "backup_race", "backup sem CAS"),
        (server, "api_projects", 'set(body) != {"documents", "confirm"}', "False",
         "export_contract", "exportacao com extras"),
        (server.Handler, "_dispatch_api", 'set(body) != {"project_id", "revision", "confirm"}', "False",
         "manual", "corpo com extras"),
    )


MUTANTS = (
    (reg, "_audit", 'data["recovery_log"] =', "discard =", "legacy", "sem auditoria"),
    (reg, "accept_revision", 'evidence["index"], evidence["entries"].get(pid)', "None", "stale_confirmation",
     "indice alterado aceito"),
    (reg, "_restored_projects", "result.add(pid)", "pass", "root_only", "falsa divergencia"),
    (reg.LifecycleRegistry, "_reconcile", "if (trusted and", "if (False and", "legacy", "reabertura nao reconhecida"),
    (reg.LifecycleRegistry, "_preserve", "if source.raw is not None:", 'if name != "reference.json" and source.raw is not None:',
     "manual", "referencia sem backup"),
    (storage._IndexProjection, "evidence", "[info.st_dev, info.st_ino]", "[1, 1]", "changed_directory", "aceitou outra pasta"),
    (storage.Storage, "lifecycle_issues", "issues.append(issue)", "pass", "manual", "divergencia invisivel"),
    (storage.Storage, "recover_index_state", "confirm is not True", "False", "manual", "sem confirmacao"),
    (storage.Storage, "export_documents", " or len(set(names)) != len(names)", "", "export", "lista insegura"),
    (storage.Storage, "export_documents", 'witness["disk"] != observed["disk"]', "False",
     "export_identity", "exportou pasta substituida"),
    (project_folders, "ordinary_children", "& stat.FILE_ATTRIBUTE_REPARSE_POINT", "& 0", "siblings", "reparse ignorado"),
    (run, "_private_owner_token", "if not OWNER_TOKEN.fullmatch(token):", "if False:", "cli", "formato aceito"),
    (run, "_accept_index", '!= "ACEITAR"', '== "ACEITAR"', "cli", "CLI sem confirmacao"),
    (run, "_accept_index", 'if not local_server.owner_authorized("Bearer " + token, local_server.owner_verifier(root)):\n'
     '            raise StorageError("a autorização mudou")', "pass", "cli_owner_change", "dono nao revalidado"),
    (run, "main", "from app.lia.kernel import KernelError\n        if not sys.stdin.isatty() or not sys.stdout.isatty()",
     "from app.lia.kernel import KernelError\n        if False", "cli_terminal", "CLI sem terminal"),
    (reg, "_restored_projects", 'prior["fields"] == evidence["fields"]', "True",
     "previous_fields", "restaurou metadados trocados"),
    *((reg, "_restored_projects", guard, "True", "restore_proof", reason) for guard, reason in (
        ('prior["internal"] and evidence["internal"]', "restaurou pasta externa"),
        ("pid not in facts.terminal", "contou exclusao terminal"),
        ("pid not in facts.tombstones", "contou exclusao pendente"),
        ('pid not in ref.get("quarantined", ())', "ignorou quarentena da referencia"),
        ('observed["index"] == anchor["index"]', "indice desconhecido"),
        ('current.get("anchor", {}).get("generation") == anchor["generation"]', "geracao desconhecida"),
    )),
    (reg.LifecycleRegistry, "transition", 'request_id != "accept-index-" + revision', "False",
     "accept_request", "request sem revisao"),
    (reg.LifecycleRegistry, "_preserve", "exist_ok=False", "exist_ok=True", "backup_exclusive", "backup reutilizado"),
    *((reg.LifecycleRegistry, "_reconcile", guard, "True", "legacy_trust", reason) for guard, reason in (
        ('anchor == (facts.reference.data or {}).get("anchor")', "referencia diferente"),
        ('not data.get("unclean_shutdown")', "encerramento sujo"),
        ('facts.max_seq == data["seq"]', "backup avancado"),
    )),
    *((reg, "_validate", guard, "True", "registry_validation", reason) for guard, reason in (
        ('_SHA.fullmatch(anchor["index"])', "ancora invalida"),
        ('_SHA.fullmatch(item["fields"])', "testemunha invalida"),
        ('type(item["internal"]) is bool', "testemunha invalida"),
        ('len(data["recovery_log"]) <= 64', "aceitou log excessivo"),
    )),
    (reg, "_validate", 'pid in projects for pid in data["quarantined"]', 'True for pid in data["quarantined"]',
     "registry_validation", "quarentena desconhecida"),
    (reg, "_audit", "[-64:]", "", "registry_validation", "log sem limite"),
    (reg, "accept_revision", "[pid, registry_sha,", "[pid,", "revision_inputs", "revisao sem registro"),
    (reg, "accept_revision", "[pid, registry_sha,", "[registry_sha,", "revision_inputs", "revisao sem pid"),
    (reg, "accept_revision", 'evidence["root"], ', "", "revision_inputs", "revisao sem evidencia"),
    *((storage.Storage, "lifecycle_issues", guard, "True", "health_exclusions", reason) for guard, reason in (
        ("not kernel.recovery_required", "recovery_required"),
        ("pid not in self._root_state.pending_deletes", "pending_deletes"),
        ("pid not in self._root_state.delete_blocked", "delete_blocked"),
        ("pid not in facts.terminal", "terminal com revisao"),
        ("facts.registry.version == facts.reference.version", "referencia ausente"),
        ("len(index) == len(entries)", "id repetido"),
    )),
    *((storage._IndexProjection, "evidence", guard, "False", "evidence_guards", reason) for guard, reason in (
        ("only and pid != only", "ignorou filtro"), ("pid in stones", "pid reservado"),
        ('any(".pending-delete-" in part.casefold() for part in folder.parts)', "pasta em quarentena"),
        ('datetime.fromisoformat(entry["updated"]) < datetime.fromisoformat(entry["created"])', "data anterior"),
        ("reserved and project_folders.overlaps(folder, reserved)", "reserva sobreposta"),
        ("project_folders.overlaps(folder, others)", "alias individual"),
        ("path in parents or any(p in seen for p in path.parents)", "aninhamento"),
    )),
    (storage._IndexProjection, "evidence", "if path in seen:", "if False:", "evidence_guards", "alias fisico"),
    (project_folders, "ancestors", "len(ids) > 1", "False", "ancestors", "alias sem bloqueio"),
    (storage.Storage, "_write_json", "hashlib.sha256(previous.encode()).digest() != self._root_state.index_sha",
     "False", "index_validation", "pulou validacao do indice"),
    *((storage.Storage, "export_documents", guard, "False", "export_contract", reason) for guard, reason in (
        ("pid in facts.terminal", "exportou terminal"),
        ('data.get("projects", {}).get(pid, {}).get("state") != "open"', "registro arquivado"),
        ("facts.registry.version != facts.reference.version", "par nao confirmado"),
        ("facts.registry.version is not None or facts.backup.version is not None", "registro nao carregado"),
        ('_state(entry) != "open"', "indice arquivado"),
    )),
    (storage.Storage, "export_documents", "redact_document(text)", "text", "export_secrets", "segredo exportado"),
    *((storage.Storage, "export_documents", guard, "False", "export_changes", reason) for guard, reason in (
        ("not os.path.samestat(info, opened)", "abriu outro arquivo"),
        ("not os.path.samestat(info, project_folders._regular_component(path))", "arquivo trocado depois"),
        ("not os.path.samestat(before, after)", "pasta trocada depois"),
        ("self.get_entry(pid) != entry", "entrada trocada depois"),
    )),
    (reg._CommitWrites, "verify", "r.index_revision(refresh=True) != self.index", "False",
     "retry_concurrent", "retomada sem CAS"),
    (reg._CommitWrites, "verify", "actual != self.expected and actual != pending", "False",
     "retry_concurrent", "retomada sem CAS"),
    (reg._CommitWrites, "write", "time.sleep(delay)", "pass", "retry_persistent", "backoff incorreto"),
    (reg.LifecycleRegistry, "_commit", "if writes.retries or auditing:", "if False:",
     "retry_final_check", "liberou sem reler"),
    (reg.LifecycleRegistry, "_reconcile", 'origin="unknown"', 'origin="legacy"',
     "legacy_index_only", "atribuiu autoria"),
)
