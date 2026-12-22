"""Avanço local da branch vinculada. Chamado só pela conversa, sob admissão e stage_lock."""
import hashlib
import os
from pathlib import Path

from . import agent_runtime as runtime, consent_text, conversation_plan as plans, headless, snapshot_git
from .storage import StorageError


CONFLICT = "Conflito com a base da entrega. Confira a branch do projeto e peça um novo plano."
DIRTY = "Há alterações locais ou arquivos não salvos no Git. Guarde as mudanças antes de aplicar."


def _git(root, *args):
    return snapshot_git.command(root, "--no-optional-locks", "--no-replace-objects", *args)


def _value(root, *args):
    result = _git(root, *args)
    if result.returncode:
        raise StorageError("Não foi possível conferir a branch local do projeto.")
    return result.stdout.decode("utf-8", errors="replace").strip()


def _position(root, target, files, prepared):
    """Só reconhece a base limpa ou um ponto exato da operação já confirmada."""
    base, commit = target["base"], target["commit"]
    ref = _value(root, "symbolic-ref", "HEAD")
    head = _value(root, "rev-parse", "HEAD")
    if ref != "refs/heads/" + target["branch"] or (head != base and not (prepared and head == commit)):
        raise StorageError(CONFLICT)
    gitdir = Path(_value(root, "rev-parse", "--absolute-git-dir"))
    if any(os.path.lexists(gitdir / marker) for marker in (
            "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply",
            "sequencer", "index.lock", "BISECT_START")):
        raise StorageError("Conclua a operação Git em andamento antes de aplicar a entrega.")
    plans.check_files(root, files)
    # Recuse inclusive assume-unchanged e sparse checkout, que ocultam edições do status.
    flags = snapshot_git.checked_index(root)
    if any(not entry.startswith(b"H ") for entry in flags if entry):
        raise StorageError(DIRTY)
    # Mesmo se um submódulo aparecer após a conferência, não peça status
    # ao repositório filho. Mudanças do gitlink continuam visíveis.
    status = _git(root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                  "--ignore-submodules=dirty")
    if status.returncode:
        raise StorageError(DIRTY)
    if status.stdout:
        if (prepared and head == base and
                all(row[1:2] == b" " for row in status.stdout.split(b"\0") if row) and
                not _git(root, "diff", "--cached", "--quiet", "--no-ext-diff", commit).returncode):
            return "indexed"
        raise StorageError(DIRTY)
    if head == commit:
        return "advanced"
    entries = runtime._git_entries(root, base, files, guarded=True)
    if any(path not in entries and os.path.lexists(root / path) for path in files):
        raise StorageError("Conflito com um arquivo local ignorado pelo Git. Preserve esse arquivo antes de aplicar.")
    # status com --no-optional-locks não persiste o stat conferido. Atualize só
    # os metadados, sem adicionar conteúdo e sem silenciar diferenças reais.
    if _git(root, "update-index", "--refresh").returncode:
        raise StorageError(DIRTY)
    if _git(root, "read-tree", "-n", "-m", "-u", base, commit).returncode:
        raise StorageError(CONFLICT)
    return "base"


def inspect_delivery(store, pid, turn):
    if any(service.has_active(store, pid) for service in (
            runtime, headless.godot_runs, headless.editor_runs, headless.unreal_adapter)) or runtime.has_queued(store, pid):
        raise StorageError("Aguarde o término das execuções deste projeto.")
    rid = turn["run_id"]
    run, digest = headless._technical_scope(store, pid, rid, reconciliation=True)
    review = run.get("technical_review") or {}
    policy = run.get("execution_policy", {})
    task = runtime.task_of(store, pid, run["module_id"], run["task_id"])
    if (task.get("operational_request", {}).get("id") != "task_" + turn["id"]
            or run["state"] != "completed" or run["review"] != "accepted" or review.get("state") != "accepted"
            or run["branch"] != turn["branch"] or digest != turn["diff_sha256"]
            or not policy.get("base_commit") or not policy.get("unattended")):
        raise StorageError("A entrega não corresponde ao aceite desta tarefa.")
    root = Path(run["workspace"])
    base, commit = policy["base_commit"], review["commit"]
    files = turn["files"]
    runtime._check_technical_checkout(run, Path(run["cwd"]), digest)
    branch = policy.get("target_branch")
    if branch is None:  # Entrega anterior ao registro da branch. Vincule a prévia ao destino atual.
        branch = _value(root, "symbolic-ref", "HEAD").removeprefix("refs/heads/")
    if (not plans.plain(branch, 240) or branch.startswith("lia/agent/") or branch != turn.get("target_branch", branch)
            or _value(root, "rev-list", "--parents", "-1", commit).split() != [commit, base]):
        raise StorageError(CONFLICT)
    # Verifique os objetos reais na origem inclusive quando há refs/replace no repositório.
    patch = _git(root, "diff", "--no-renames", "--binary", "--no-ext-diff", "--no-textconv", base, commit)
    paths = _git(root, "diff", "--no-renames", "--name-only", "-z", base, commit)
    if (patch.returncode or hashlib.sha256(patch.stdout).hexdigest() != digest
            or paths.returncode or not files or files != run["result"]["diff"]["files"]
            or paths.stdout != b"".join(path.encode("utf-8") + b"\0" for path in files)
            or not set(files) <= set(turn["plan"]["paths"])
            or any(not entry.startswith((b"100644 blob ", b"100755 blob "))
                   for entry in runtime._git_entries(root, commit, files, guarded=True).values())):
        raise StorageError("Os arquivos da entrega não conferem com o plano e o aceite.")
    target = dict(branch=branch, base=base, commit=commit, state="prepared")
    prior = turn.get("application")
    if (prior and prior != target) or (run.get("integration") and run["integration"]["commit"] != commit):
        raise StorageError(CONFLICT)
    position = _position(root, target, files, bool(prior or run.get("integration")))
    if run.get("integration") and position != "advanced":
        raise StorageError(CONFLICT)
    stats = _value(root, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--numstat", base, commit)
    counts = [row.split("\t", 2)[:2] for row in stats.splitlines()]
    added = sum(int(a) for a, _ in counts if a.isdecimal())
    removed = sum(int(b) for _, b in counts if b.isdecimal())
    binary = sum(a == "-" for a, _ in counts)
    destination = (consent_text.field("Raiz Git", root, exact=True, limit=320),
                   consent_text.field("Branch de destino", branch, exact=True, limit=240),
                   consent_text.field("Base", base, exact=True),
                   consent_text.field("Resumo Git", f"Linhas +{added} / -{removed} · Binários {binary}"))
    text = consent_text.delivery("Aplicar ao projeto por avanço local da branch?", store.get_entry(pid)["name"],
                                 rid, run, digest, files=files, destination=destination, commit=commit)
    return root, target, position, text


def advance(store, pid, turn, root, target, position):
    """O índice é publicado pelo Git e a referência avança por comparação com a base."""
    base, commit = target["base"], target["commit"]
    # A persistência também pode demorar. Confira o destino após gravar a intenção.
    if position != "advanced" and _position(root, target, turn["files"], True) != position:
        raise StorageError(CONFLICT)
    if position == "base":
        if _git(root, "read-tree", "-m", "-u", base, commit).returncode:
            raise StorageError("O Git recusou a atualização. Confira os arquivos antes de retomar.")
        position = _position(root, target, turn["files"], True)
    if position == "indexed":
        if _git(root, "update-ref", "--no-deref", "refs/heads/" + target["branch"], commit, base).returncode:
            raise StorageError("A branch não avançou. Confira a base e retome a aplicação pelo Chat.")
        position = _position(root, target, turn["files"], True)
    if position != "advanced":
        raise StorageError(CONFLICT)
    runtime.reconcile_integration(store, pid, turn["run_id"], commit)
    turn["application"] = dict(target, state="applied")
