"""C3a com índice substituto. Execute diretamente para entrar pela bancada C0."""
import sys
from pathlib import Path

if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import verify_alpha

    command = [sys.executable, "tests/p05/c3a/test_registry.py", *sys.argv[1:]]
    raise SystemExit(0 if verify_alpha.check("C3a | B11u, B12u, B12v", command) else 1)

from p05 import sandbox

from hashlib import sha256
from itertools import product
import json
import os
import time
import unittest
import uuid

from app.lia import lifecycle_registry as reg
from p05 import fakes

NOW = "2026-01-01T00:00:00+00:00"


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_bytes(json.dumps(data, sort_keys=True).encode())


class IndexStub:
    """Só a projeção da §5.6, com dados duráveis entre os processos de B11u."""
    def __init__(self, root):
        self.path = root / "lia_index.json"

    def create(self):
        for pid in ("a", "b"):
            (self.path.parent / pid).mkdir()
        write(self.path, [{"id": pid, "status": "ativo", "archived": False, "updated": NOW}
                          for pid in ("a", "b")])

    def list_projects(self):
        return read(self.path)

    def update_entry(self, project_id, **fields):
        entries = self.list_projects()
        entry = next(p for p in entries if p["id"] == project_id)
        entry.update(fields, updated=reg.monotonic_updated(entry["updated"], NOW))
        tmp = self.path.with_suffix(".new")
        with tmp.open("wb") as stream:
            stream.write(json.dumps(entries).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.path)
        return entry


class Decisions(unittest.TestCase):
    def test_complete_domain(self):
        # Partições independentes de seq, hash físico e hash da base de P1.
        # A tabela é o oráculo. Ausência e corrupção são classes distintas.
        versions = [None, reg.CORRUPT] + [
            reg.Version(seq, sha, parent)
            for seq, sha, parent in product((1, 2, 3, 4), ("x", "y"), (None, "x", "y", reg.INVALID_PENDING))]
        references = (None, reg.CORRUPT, reg.Version(2, "x"))
        # Para seq == 2, a chave é o hash da base confirmada.
        rules = {
            1: ("regression", "regression"),
            (2, "x"): ("keep", "finish"),
            (2, "y"): ("regression", "regression"),
            3: ("refresh", "finish"),
            4: ("refresh", "finish"),
            None: ("refresh", "finish"),
        }
        errors = []
        checked = 0
        for main, bak, ref in product(versions, versions, references):
            use_bak = False
            stale = False
            if ref is reg.CORRUPT:
                expected = "reject"
            elif main is bak is ref is None:
                expected = "create"
            elif main in versions[:2] and (ref is None or bak is None or bak.seq != 2):
                expected = "diverge"
            else:
                use_bak = main in versions[:2]
                record = bak if use_bak else main
                key = record.seq if ref else None
                if record.pending_base == reg.INVALID_PENDING:
                    expected = "regression" if key in (1, 2) else "diverge"
                else:
                    stale = key == 4
                    if key == 2:
                        key = (2, record.pending_base or record.sha)
                    expected = rules[key][record.pending_base is not None]
            actual = reg.decide_recovery(main, bak, ref)
            if actual != reg.Recovery(expected, use_bak, stale):
                errors.append((main, bak, ref, expected, actual))
            checked += 1
        self.assertEqual(checked, 3468)
        self.assertEqual(errors, [])

    def test_complete_projection_domain(self):
        # Linhas na ordem ausente, ativo, arquivado, status inconsistente.
        rows = {
            (None, None): "DDDD", ("open", None): "DKDD",
            ("archived", None): "DDKD", ("diverged", None): "KKKK",
            ("deleted", None): "KDDD", ("open", "archived"): "RACR",
            ("archived", "open"): "RCAR", ("diverged", "archived"): "RRCR",
            ("diverged", "open"): "RCRR",
        }
        labels = {"keep": "K", "diverge": "D", "apply": "A", "confirm": "C", "reject": "R"}
        actual = {(state, target): "".join(labels[reg.decide_projection(state, index, target)]
                  for index in (None, "open", "archived", "diverged")) for state, target in rows}
        self.assertEqual(actual, rows)

    def test_complete_transition_domain(self):
        # Tabela independente de permissões. Toda célula omitida exige recusa,
        # inclusive combinações impossíveis e delete (responsabilidade da C3c).
        allowed = {
            ("open", None, "keep", "open", "archive"): "archived",
            ("open", None, "apply", "open", "archive"): "archived",
            ("open", None, "confirm", "archived", "archive"): "archived",
            ("archived", None, "keep", "archived", "reopen"): "open",
            ("archived", None, "apply", "archived", "reopen"): "open",
            ("archived", None, "confirm", "open", "reopen"): "open",
            ("diverged", None, "keep", "open", "accept-index"): "open",
            ("diverged", None, "keep", "archived", "accept-index"): "archived",
            ("diverged", None, "confirm", "open", "accept-index"): "open",
            ("diverged", None, "confirm", "archived", "accept-index"): "archived",
        }
        states = (None, "open", "archived", "diverged", "deleted")
        # deleted é a evidência terminal recuperada apenas da referência.
        phases = (None, "staged", "index_removed", "blocked", "done", "deleted")
        attachments = product(("keep", "diverge", "apply", "confirm", "reject"),
                              (None, "open", "archived", "diverged"))
        actions = ("archive", "reopen", "delete", "accept-index")
        actual = {}
        checked = 0
        for state, phase, (decision, indexed), action in product(states, phases, attachments, actions):
            attached = reg.AttachResult(decision, indexed)
            target = reg.decide_transition(state, phase, attached, action)
            if target is not None:
                actual[state, phase, decision, indexed, action] = target
            checked += 1
        self.assertEqual(checked, 2400)
        self.assertEqual(actual, allowed)

    def test_tombstone_domain(self):
        # T0–T5. Nenhuma operação sobre pastas. Mesmo com identidade válida,
        # árvore insegura ou original reaparecido impedem a remoção.
        expected, actual = {}, {}
        for phase in ("staged", "index_removed", "blocked", "done"):
            for bits in product((False, True), repeat=5):
                indexed, original, staged, identity, safe = bits
                key = (phase, bits)
                actual[key] = reg.decide_tombstone(
                    phase, indexed=indexed, original_exists=original, staged_exists=staged,
                    identity_matches=identity, safe_tree=safe)
                cases = {
                    "discard": phase == "staged" and bits[:3] == (True, True, False),
                    "undo": phase == "staged" and bits == (True, False, True, True, True),
                    "index_removed": phase == "staged" and bits[:3] == (False, False, True),
                    "remove": phase == "index_removed" and bits == (False, False, True, True, True),
                    "done": phase == "done" or (phase == "index_removed" and not any(bits[:3])),
                }
                expected[key] = next((k for k, match in cases.items() if match), "blocked")
        self.assertEqual(len(actual), 128)
        self.assertEqual(actual, expected, "decisão insegura de tombstone")

    def test_updated(self):
        stamp = reg.monotonic_updated(None, NOW)
        changes = [stamp]
        for now in (NOW, NOW, "2018-01-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00"):
            changes.append(reg.monotonic_updated(changes[-1], now))
        self.assertEqual(changes, [NOW, "2026-01-01T00:00:01+00:00", "2026-01-01T00:00:02+00:00",
                                   "2026-01-01T00:00:03+00:00", "2027-01-01T00:00:00+00:00"],
                         "updated não avançou")
        self.assertEqual(reg.monotonic_updated("2026-01-01T00:00:00.890000+00:00", NOW),
                         "2026-01-01T00:00:01.890000+00:00")


class Interrupted(Exception):
    pass


class Registry(unittest.TestCase):
    def setUp(self):
        self.root = sandbox.ROOT / "projects" / uuid.uuid4().hex
        self.root.mkdir()
        self.index = IndexStub(self.root)
        self.index.create()
        self.uncertain = []
        self.store = reg.LifecycleRegistry(self.root, mark_uncertain=self.uncertain.append)
        self.path, self.bak, self.ref = self.store.path, self.store.backup, self.store.reference
        self.first = self.attach()
        self.origin = reg.token(self.first["projects"]["a"])

    def attach(self):
        return self.store.attach(self.index, claim_ns=time.time_ns())

    def assert_published(self, data):
        self.assertEqual(read(self.path), data)
        ref = read(self.ref)
        self.assertEqual(ref["seq"], data["seq"])
        self.assertEqual(ref["sha256"], sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(ref["projects"], data["projects"])
        before = self.snapshot()
        self.assertEqual(self.attach(), data)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        return tuple(p.read_bytes() for p in (self.path, self.bak, self.ref, self.index.path))

    def archive(self):
        return self.store.transition(self.index, "a", "archive", self.origin, "id-1")

    def publish_fixture(self, data):
        previous = self.path.read_bytes()
        self.bak.write_bytes(previous)
        data.update(seq=json.loads(previous)["seq"] + 1, sha_prev=sha256(previous).hexdigest())
        write(self.path, data)
        write(self.ref, {"seq": data["seq"], "sha256": sha256(self.path.read_bytes()).hexdigest(),
                         "projects": data["projects"], "ledgers": {}})

    def install_t5(self):
        # A exclusão pertence à C3c. Simulamos seus snapshots no projeto vazio.
        original = self.root / "a"
        info = original.stat()
        data = read(self.path)
        stone = {"pid": "a", "phase": "staged", "original": str(original),
                 "staged": str(self.root / ".staged-a"), "dev": info.st_dev, "ino": info.st_ino}
        data["tombstones"]["a"] = stone
        self.publish_fixture(data)
        write(self.index.path, [p for p in self.index.list_projects() if p["id"] != "a"])
        data["projects"]["a"].update(state="deleted", epoch=1)
        stone["phase"] = "index_removed"
        self.publish_fixture(data)
        original.rmdir()
        stone["phase"] = "done"
        self.publish_fixture(data)
        return data

    def test_t5_restored_index_cannot_reactivate(self):
        original_index = self.index.path.read_bytes()
        deleted = self.install_t5()
        self.assertEqual((deleted["seq"], deleted["projects"]["a"]["state"],
                          deleted["tombstones"]["a"]["phase"]), (3, "deleted", "done"))
        self.assert_published(deleted)

        self.index.path.write_bytes(original_index)
        attached = self.attach()
        project = attached["projects"]["a"]
        self.assertEqual((attached["seq"], project["state"]), (4, "diverged"))
        self.assertEqual(attached["tombstones"], deleted["tombstones"])
        before = self.snapshot()
        with self.assertRaisesRegex(reg.RegistryError, "transição incompatível",
                                    msg="accept-index reativou projeto excluído"):
            self.store.transition(self.index, "a", "accept-index", reg.token(project), "req1")
        self.assertEqual(self.snapshot(), before)
        self.assert_published(attached)
        with self.assertRaises(reg.RegistryError):
            self.store.transition(self.index, "a", "archive", reg.token(project), "req2")
        self.assertEqual(self.snapshot(), before)

    def test_t5_reference_preserves_deletion_across_resets(self):
        original, backup, _, original_index = self.snapshot()
        self.install_t5()
        self.index.path.write_bytes(original_index)
        # A referência começa em deleted. Depois de cada recuperação ela
        # precisa conservar a exclusão também em diverged, sem guardar caminhos.
        for recovery in ("restore", "corrupt", "restore"):
            if recovery == "restore":
                self.path.write_bytes(original)
                self.bak.write_bytes(backup)
            else:
                self.path.write_bytes(b"{")
            attached = self.attach()
            project = attached["projects"]["a"]
            self.assertEqual(project["state"], "diverged")
            self.assertNotIn("tombstones", read(self.ref))
            before = self.snapshot()
            with self.assertRaisesRegex(reg.RegistryError, "transição incompatível"):
                self.store.transition(self.index, "a", "accept-index", reg.token(project), "req1")
            self.assertEqual(self.snapshot(), before)
            self.assert_published(attached)

    def test_t5_corruption_after_index_diverged(self):
        original_index = self.index.path.read_bytes()
        self.install_t5()
        self.index.path.write_bytes(original_index)
        self.assertEqual(self.attach()["projects"]["a"]["state"], "diverged")
        self.path.write_bytes(b"{")
        attached = self.attach()
        project = attached["projects"]["a"]
        self.assertEqual(project["state"], "diverged")
        with self.assertRaisesRegex(reg.RegistryError, "transição incompatível"):
            self.store.transition(self.index, "a", "accept-index", reg.token(project), "req1")
        self.assert_published(attached)

    def test_terminal_tombstone_blocks_all_transitions(self):
        original_index = self.index.path.read_bytes()
        data = self.install_t5()
        hooks = fakes.Hooks()
        self.store.hook = hooks
        # Inclui registros já reativados pelo defeito, com o índice compatível.
        for state, indexed in (("deleted", None), ("open", "open"), ("archived", "archived"),
                               ("diverged", "open"), ("diverged", "archived")):
            if indexed is not None:
                self.index.path.write_bytes(original_index)
                if indexed == "archived":
                    self.index.update_entry("a", archived=True, status="arquivado")
                data["projects"]["a"]["state"] = state
                self.publish_fixture(data)
            before = self.snapshot()
            current = reg.token(data["projects"]["a"])
            for action in ("archive", "reopen", "delete", "accept-index"):
                with self.subTest(state=state, indexed=indexed, action=action):
                    with self.assertRaisesRegex(reg.RegistryError, "transição incompatível"):
                        self.store.transition(self.index, "a", action, current, "req1")
                    self.assertEqual(hooks.events, [])
                    self.assertEqual(self.snapshot(), before)
            attached = self.attach()
            project = attached["projects"]["a"]
            self.assertEqual(project["state"], "deleted" if indexed is None else "diverged")
            if indexed is not None:
                self.assertIs(project["was_deleted"], True)
            self.assert_published(attached)
        # A restrição é local ao PID excluído.
        other = reg.token(data["projects"]["b"])
        self.store.transition(self.index, "b", "archive", other, "req1")
        self.assertEqual(self.attach()["tombstones"], data["tombstones"])

    def test_t5_cannot_resume_legacy_accept_index(self):
        original_index = self.index.path.read_bytes()
        data = self.install_t5()
        self.index.path.write_bytes(original_index)
        data["projects"]["a"].update(state="diverged", epoch=2)
        self.publish_fixture(data)

        # P1 íntegro produzido pela versão anterior à correção.
        def encode():
            return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

        self.bak.write_bytes(self.path.read_bytes())
        data["sha_prev"] = sha256(self.bak.read_bytes()).hexdigest()
        project = data["projects"]["a"]
        project["transition"] = {
            "phase": "pending", "request_id": "req1", "pid": "a", "action": "accept-index",
            "from_token": reg.token(project), "target": "open", "lineage": uuid.uuid4().hex,
        }
        project["transition"]["sha256"] = sha256(encode()).hexdigest()
        self.path.write_bytes(encode())
        before = self.snapshot()
        with self.assertRaisesRegex(reg.RegistryError, "transição pendente"):
            self.attach()
        self.assertEqual(self.snapshot(), before)

    def test_d13_and_backup(self):
        digest = sha256(os.path.normcase(str(self.root.resolve())).encode()).hexdigest()
        expected = sandbox.ROOT / "local" / "Lia/Studio/cache/lifecycle-ref" / (digest + ".json")
        self.assertEqual(self.ref, expected)
        self.assertEqual(reg.reference_path(self.root / "a/..", sandbox.ROOT / "local"), expected)
        self.assertEqual(self.path.name, "lia_lifecycle.json")
        self.assertEqual(self.bak.read_bytes(), self.path.read_bytes())
        self.assert_published(self.first)
        self.archive()
        committed = read(self.path)
        self.assertEqual(committed["sha_prev"], sha256(self.bak.read_bytes()).hexdigest())
        self.assertEqual(read(self.bak)["projects"]["a"]["transition"]["phase"], "pending")
        self.assert_published(committed)

    def test_b11u_p1_p4(self):
        hooks = fakes.Hooks()
        self.store.hook = hooks
        replay = self.archive()
        self.assertEqual([name for _, name in hooks.events], ["P1", "P2", "P3", "P4"])
        before = self.snapshot()
        self.assertEqual(self.archive(), replay)
        for pid, action, source in (("b", "archive", self.origin), ("a", "reopen", self.origin),
                                    ("a", "archive", replay["to_token"])):
            with self.assertRaisesRegex(reg.RegistryError, "idempotency_conflict",
                                        msg="replay aceito para requisição diferente"):
                self.store.transition(self.index, pid, action, source, "id-1")
        with self.assertRaisesRegex(reg.RegistryError, "lifecycle_stale"):
            self.store.transition(self.index, "a", "reopen", self.origin, "id-2")
        self.assertEqual(self.snapshot(), before)

    def interrupt(self, point):
        def stop():
            raise Interrupted()
        hooks = fakes.Hooks()
        hooks.actions[point] = stop
        self.store.hook = hooks
        with self.assertRaises(Interrupted):
            self.archive()
        self.store = reg.LifecycleRegistry(self.root, mark_uncertain=self.uncertain.append)

    def test_b11u_pending(self):
        self.interrupt("P1")
        self.assertFalse(self.index.list_projects()[0]["archived"])
        after = self.attach()
        self.assertEqual(after["projects"]["a"]["state"], "archived", "pendência não confirmada")
        self.assertEqual(after["seq"], self.first["seq"] + 1)
        self.assertTrue(self.index.list_projects()[0]["archived"])
        self.assertEqual(after["replay"]["a"], [self.archive()])
        self.assert_published(after)

    def test_b11u_repeated_recovery(self):
        self.interrupt("P1")
        for point in ("P2", "P3"):
            def fail(name):
                if name == point:
                    raise Interrupted()
            self.store.hook = fail
            with self.assertRaises(Interrupted):
                self.attach()
        self.store = reg.LifecycleRegistry(self.root)
        after = self.attach()
        self.assertEqual(after["seq"], 1)
        self.assertEqual(self.index.list_projects()[0]["updated"], "2026-01-01T00:00:01+00:00")
        self.assertEqual(after["replay"]["a"], [self.archive()])
        self.assert_published(after)

    def test_b11u_exclusive_creation(self):
        root = self.root / "another"
        root.mkdir()
        index = IndexStub(root)
        index.create()
        store = reg.LifecycleRegistry(root)
        hooks = fakes.Hooks()
        hooks.actions["before_rename"] = lambda: store.path.write_bytes(b"winner")
        store.hook = hooks
        with self.assertRaises(FileExistsError, msg="criação sobrescreveu o vencedor"):
            store.attach(index, claim_ns=time.time_ns())
        self.assertEqual(store.path.read_bytes(), b"winner")
        self.assertFalse(store.backup.exists())
        self.assertFalse(store.reference.exists())
        self.assertEqual(list(root.glob("*.tmp")), [])

    def test_b11u_orphan_age(self):
        old, same, newer, foreign = [self.root / name for name in (
            ".lia_lifecycle.json.abc1234_.tmp", ".lia_lifecycle.json.zzzzzzzz.tmp",
            ".lia_lifecycle.json.abcdefgh.tmp", ".lia_index.json.abcdefgh.tmp")]
        claim = 1_800_000_000_000_000_000
        for i, path in enumerate((old, same, newer, foreign)):
            path.touch()
            stamp = claim + (-1, 0, 1, -1)[i] * 1_000_000_000
            os.utime(path, ns=(stamp, stamp))
        self.store.attach(self.index, claim_ns=claim)
        self.assertEqual([p.exists() for p in (old, same, newer, foreign)], [False, True, True, True],
                         "limpeza fora do claim")

    def test_b12u_restored_pair(self):
        original, backup, _, original_index = self.snapshot()
        self.archive()
        reference = read(self.ref)
        reference["ledgers"]["a"] = {"seq": 5, "sha": "f" * 64, "next_n": 9}
        write(self.ref, reference)
        self.path.write_bytes(original)
        self.bak.write_bytes(backup)
        self.index.path.write_bytes(original_index)
        restored = self.attach()
        for pid, prior in reference["projects"].items():
            project = restored["projects"][pid]
            self.assertNotEqual(project["lineage"], prior["lineage"], "linhagem reutilizada")
            self.assertEqual(project["state"], prior["state"])
            self.assertEqual(project["epoch"], prior["epoch"])
        self.assertEqual(restored["seq"], reference["seq"] + 1)
        self.assertEqual(restored["replay"], {})
        self.assertEqual(self.uncertain, ["a", "b"], "tentativas não sinalizadas")
        self.assertTrue(self.index.list_projects()[0]["archived"], "índice não reprojetado")
        self.assertEqual(read(self.ref)["ledgers"], reference["ledgers"], "ledgers perdidos")
        self.assert_published(restored)

    def test_b12u_pair_without_index_and_ledger_advance(self):
        archived = self.archive()
        old, old_bak, _, _ = self.snapshot()
        self.assertNotEqual(old, old_bak)
        self.store.transition(self.index, "a", "reopen", archived["to_token"], "id-2")
        old_index = self.index.path.read_bytes()
        latest = read(self.ref)
        latest["ledgers"]["a"] = {"seq": 7, "sha": "1" * 64, "next_n": 4}
        write(self.ref, latest)
        self.path.write_bytes(old)
        self.bak.write_bytes(old_bak)
        advanced = {"seq": 8, "sha": "2" * 64, "next_n": 4}

        def mark_uncertain(pid):
            if pid == "a":
                ref = read(self.ref)
                ref["ledgers"][pid] = advanced
                write(self.ref, ref)

        self.store.mark_uncertain = mark_uncertain
        restored = self.attach()
        self.assertEqual(self.index.path.read_bytes(), old_index)
        self.assertEqual(restored["projects"]["a"]["state"], "open")
        self.assertNotEqual(restored["projects"]["a"]["lineage"], self.origin.split(".")[0])
        self.assertEqual(read(self.ref)["ledgers"]["a"], advanced)
        self.assert_published(restored)

    def test_reference_cannot_regress_before_p4(self):
        def advance(point):
            if point == "P3":
                ref = read(self.ref)
                ref["seq"] += 2
                write(self.ref, ref)
        self.store.hook = advance
        with self.assertRaises(reg.RegistryError, msg="referência mais nova sobrescrita"):
            self.archive()
        self.assertEqual(read(self.ref)["seq"], 2)
        after = self.attach()
        self.assertEqual(after["seq"], 3)
        self.assertEqual(after["projects"]["a"]["state"], "open")
        self.assert_published(after)

    def test_b12u_same_seq_different_sha(self):
        self.archive()
        reference = read(self.ref)
        # Os dados semânticos são idênticos. O hash é dos bytes em disco.
        self.path.write_bytes(self.path.read_bytes() + b"\n")
        restored = self.attach()
        for pid, prior in reference["projects"].items():
            self.assertNotEqual(restored["projects"][pid]["lineage"], prior["lineage"], "bifurcação aceita")
        self.assert_published(restored)

    def test_b12u_stale_pending_is_discarded(self):
        self.interrupt("P1")
        pending = read(self.path)
        pending["projects"]["b"]["epoch"] += 1
        write(self.path, pending)
        restored = self.attach()
        self.assertNotIn("transition", restored["projects"]["a"])
        self.assertFalse(self.index.list_projects()[0]["archived"])
        self.assertNotEqual(reg.token(restored["projects"]["a"]), self.origin)
        self.assert_published(restored)

    def test_b12u_missing_reference(self):
        self.archive()
        committed = read(self.path)
        self.ref.unlink()
        self.assertEqual(self.attach(), committed)
        self.assertTrue(self.ref.exists(), "referência não recriada")
        self.assert_published(committed)

    def test_b11u_after_missing_reference_noncanonical_bytes(self):
        self.ref.unlink()
        self.path.write_bytes(self.path.read_bytes() + b"\r\n")
        self.assertEqual(self.attach(), self.first)
        self.interrupt("P1")
        after = self.attach()
        self.assertEqual(after["projects"]["a"]["state"], "archived", "perdeu a base física de P1")
        self.assertEqual(after["replay"]["a"], [self.archive()])
        self.assert_published(after)

    def test_b12u_changed_request_in_pending(self):
        self.interrupt("P1")
        self.path.write_bytes(self.path.read_bytes().replace(b"id-1", b"id-2"))
        after = self.attach()
        self.assertFalse(self.index.list_projects()[0]["archived"], "requisição adulterada aplicada")
        self.assertNotEqual(reg.token(after["projects"]["a"]), self.origin)
        self.assertEqual(after["replay"], {})
        self.assert_published(after)

    def test_b12u_old_reference(self):
        old = self.ref.read_bytes()
        archived = self.archive()
        self.store.transition(self.index, "a", "reopen", archived["to_token"], "id-2")
        final = read(self.path)
        self.ref.write_bytes(old)
        with self.assertLogs(reg.__name__, "WARNING") as messages:
            self.assertEqual(self.attach(), final)
        self.assertIn("antiga", messages.output[0])
        self.assertEqual(read(self.ref)["seq"], final["seq"], "referência não avançou")
        self.assert_published(final)

    def test_b12v_wrong_backup(self):
        self.archive()
        self.assertNotEqual(read(self.bak)["seq"], read(self.ref)["seq"])
        self.path.write_bytes(b"{")
        after = self.attach()
        self.assertEqual({p: v["state"] for p, v in after["projects"].items()},
                         {"a": "diverged", "b": "diverged"}, "backup fora da sequência")
        self.assert_published(after)

    def test_b12v_matching_backup(self):
        expected = self.bak.read_bytes()
        self.path.write_bytes(b'{"seq":false}')
        self.assertEqual(self.attach(), self.first)
        self.assertEqual(self.path.read_bytes(), expected)
        self.assert_published(self.first)

    def test_b12v_fork_in_matching_backup(self):
        fork = read(self.bak)
        fork["projects"]["b"]["epoch"] += 9
        write(self.bak, fork)
        self.path.write_bytes(b"{")
        after = self.attach()
        self.assertEqual(after["projects"]["b"]["epoch"], 0)
        self.assertNotEqual(reg.token(after["projects"]["a"]), self.origin)
        self.assert_published(after)

    def test_b12v_no_reference_no_trust(self):
        self.ref.unlink()
        self.path.write_bytes(b"\xff")
        self.assertEqual([p["state"] for p in self.attach()["projects"].values()], ["diverged"] * 2)

    def test_bad_reference_does_not_erase_evidence(self):
        self.ref.write_bytes(b'{"seq":0,"seq":1}')
        before = self.snapshot()
        with self.assertRaises(reg.RegistryError):
            self.attach()
        self.assertEqual(before, self.snapshot())

    def test_index_mismatch_requires_acceptance(self):
        self.index.update_entry("a", archived=True, status="arquivado")
        projects = self.attach()["projects"]
        self.assertEqual(projects["a"]["state"], "diverged")
        self.assertEqual(projects["b"], self.first["projects"]["b"])
        with self.assertRaises(reg.RegistryError):
            self.store.transition(self.index, "a", "reopen", reg.token(projects["a"]), "reopen")
        self.index.update_entry("a", archived=False, status="ativo")
        self.assertEqual(self.attach()["projects"], projects)
        self.store.transition(self.index, "a", "accept-index", reg.token(projects["a"]), "accept")
        current = self.attach()
        self.assertNotEqual(current["projects"]["a"]["lineage"], projects["a"]["lineage"])
        self.assertEqual(current["projects"]["a"]["state"], "open")
        self.assert_published(current)


if __name__ == "__main__":
    unittest.main()
