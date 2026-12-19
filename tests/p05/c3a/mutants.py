"""Corpus fechado C3a v4, sem editar a árvore ou os módulos da aplicação.

A C3a pode estar sem commit. Usa a fonte presente no checkout, registra seu
hash e materializa só o módulo alterado em um temporário da C0. Os controles
integrados por git archive são da C8.
"""
import sys
from pathlib import Path

if __name__ == "__main__" and "p05.sandbox" not in sys.modules:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import verify_alpha

    command = [sys.executable, "tests/p05/c3a/mutants.py"]
    raise SystemExit(0 if verify_alpha.check("Mutantes C3a v4", command) else 1)

from p05 import sandbox

from hashlib import sha256
import importlib.util
import unittest
from unittest.mock import patch

from p05.c3a import test_registry as suite

# Identificador, fragmento único, substituição, oráculo, asserção exigida.
# M9 é a prova da fatia. Os demais M exercitam aqui só a parcela unitária.
CORPUS_V1 = (
    ("M9", 'if plan.action == "reject":',
     'if plan.action == "regression":\n            return registry.data\n        if plan.action == "reject":',
     "Registry.test_b12u_restored_pair", "linhagem reutilizada"),
    ("M11", "self._finish(index, pid, registry, facts)", "return registry.data",
     "Registry.test_b11u_pending", "pendência não confirmada"),
    ("M18", "if previous:", "if False:",
     "Decisions.test_updated", "updated não avançou"),
    ("M19", "elif safe_tree and identity_matches:", "elif safe_tree:",
     "Decisions.test_tombstone_domain", "decisão insegura de tombstone"),
    ("M20", '(record["pid"], record["action"], record["from_token"]) != (pid, action, from_token)',
     'record["pid"] != pid', "Registry.test_b11u_p1_p4", "replay aceito para requisição diferente"),
    ("SHA", "committed_sha != reference.sha", "False",
     "Registry.test_b12u_same_seq_different_sha", "bifurcação aceita"),
    ("BAK", "and backup.seq == reference.seq", "and True",
     "Registry.test_b12v_wrong_backup", "backup fora da sequência"),
    ("RENAME", 'os.rename if os.name == "nt" else os.link', "os.replace",
     "Registry.test_b11u_exclusive_creation", "criação sobrescreveu o vencedor"),
    ("CLAIM", ".st_mtime_ns < claim_ns", ".st_mtime_ns <= claim_ns",
     "Registry.test_b11u_orphan_age", "limpeza fora do claim"),
    ("LOST", 'if (refresh or ref.get("deleted")',
     'if refresh and not ref:\n            return registry\n        if (refresh or ref.get("deleted")',
     "Registry.test_b12u_missing_reference", "referência não recriada"),
    ("STALE", 'if (refresh or ref.get("deleted")',
     'if refresh and ref:\n            return registry\n        if (refresh or ref.get("deleted")',
     "Registry.test_b12u_old_reference", "referência não avançou"),
    ("UNCERTAIN", "self.mark_uncertain(pid)", "pass",
     "Registry.test_b12u_restored_pair", "tentativas não sinalizadas"),
    ("LEDGERS", '(reference.data or {}).get("ledgers", {})', "{}",
     "Registry.test_b12u_restored_pair", "ledgers perdidos"),
)

CORPUS_V2 = CORPUS_V1 + (
    ("PENDING", "matches and raw == _encode(data)", "raw == _encode(data)",
     "Registry.test_b12u_changed_request_in_pending", "requisição adulterada aplicada"),
    ("PARENT", 'data["sha_prev"] = registry.version.sha', 'data["sha_prev"] = _digest(_encode(data))',
     "Registry.test_b11u_after_missing_reference_noncanonical_bytes", "perdeu a base física de P1"),
    ("REF", 'data["seq"] <= reference.version.seq', 'data["seq"] == reference.version.seq',
     "Registry.test_reference_cannot_regress_before_p4", "referência mais nova sobrescrita"),
)

CORPUS_V4 = CORPUS_V2 + (
    ("JOIN-BAK", "terminal = collect_terminal(sources)",
     "terminal = collect_terminal([registry.data, reference.data])",
     "Registry.test_join_backup", "backup terminal ignorado na admissão"),
    ("JOIN-REF", "terminal = collect_terminal(sources)",
     "terminal = collect_terminal([registry.data, backup.data])",
     "Registry.test_join_reference", "referência terminal ignorada na coleta"),
    ("JOIN-REG", "terminal = collect_terminal(sources)",
     "terminal = collect_terminal([backup.data, reference.data])",
     "Registry.test_join_registry", "registro terminal ignorado na regressão"),
    ("JOIN-LEGACY", ' or project.get("was_deleted")', "",
     "Decisions.test_collect_legacy", "sinal legado de exclusão ignorado"),
    ("GUARD", "for pid in previous:", "for pid in ():",
     "Registry.test_i3_guard", "guarda aceitou perda terminal"),
    ("PUBLISH", "deleted = collect_terminal([data, reference.data])",
     "deleted = collect_terminal([data])",
     "Registry.test_publish_late_deletion", "publicação perdeu exclusão da referência"),
    ("DOMINANCE", 'if terminal or state == "deleted":', 'if state == "deleted":',
     "Decisions.test_terminal_dominates_pending", "fato terminal perdeu precedência"),
    ("PROJECT", 'if outcome.projection_action == "apply":\n'
     '                self._project_index(index, pid, outcome.target)',
     'if base in _PROJECTIONS and pid in states and states[pid] != base:\n'
     '                self._project_index(index, pid, base)',
     "Registry.test_no_projection_on_regression", "regressão projetou PID excluído"),
    ("SEQ", 's["seq"] for s in sources', 's["seq"] for s in (registry.data, reference.data)',
     "Registry.test_i3_sequence_and_union", "sequência ignorou máximo das fontes"),
    ("TOMB", '_PHASE[stone["phase"]] >', '_PHASE[stone["phase"]] <',
     "Registry.test_tombstones_union", "união perdeu fase de tombstone"),
)


def run_case(oracle, module):
    result = unittest.TestResult()
    with patch.object(suite, "reg", module):
        unittest.defaultTestLoader.loadTestsFromName(oracle, suite).run(result)
    if (result.testsRun != 1 or result.errors or result.skipped or result.expectedFailures
            or result.unexpectedSuccesses):
        raise AssertionError(f"erro de execução em {oracle}: {result.errors}")
    return result.failures


def main():
    raw = Path(suite.reg.__file__).read_bytes()
    print("C3a v4 | SHA-256", sha256(raw).hexdigest())
    source = raw.decode().replace("\r\n", "\n")
    if len({item[0] for item in CORPUS_V4}) != len(CORPUS_V4) or len(CORPUS_V4) != 26:
        raise AssertionError("corpus incompleto ou duplicado")
    for oracle in sorted({item[3] for item in CORPUS_V4}):
        if run_case(oracle, suite.reg):
            raise AssertionError(f"controle positivo falhou em {oracle}")

    failed = []
    for name, old, new, oracle, message in CORPUS_V4:
        if source.count(old) != 1 or old == new:
            raise AssertionError(f"alvo inválido em {name}")
        path = sandbox.ROOT / "tmp" / f"mutant_{name}.py"
        path.write_text(source.replace(old, new), encoding="utf-8")
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mutant = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: mutant}):
            spec.loader.exec_module(mutant)
            failures = run_case(oracle, mutant)
        if len(failures) == 1 and message in failures[0][1].split("AssertionError: ")[-1]:
            print(f"{name} MORTO | {oracle} | {message}")
        else:
            failed.append(name)
    if failed:
        raise AssertionError(f"mutante vivo ou falha diferente da prevista: {failed}")
    print(f"{len(CORPUS_V4)}/{len(CORPUS_V4)} mortos")


if __name__ == "__main__":
    main()
