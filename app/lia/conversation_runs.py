"""Usa as Tasks operacionais e a supervisão existentes, sem fila ou executor próprio."""
import json
from pathlib import Path
import re

from . import agent_runtime as runtime, conversation_plan as plans, headless
from .coordination_profiles import digest
from .env_contract import redact
from .storage import StorageError

NAME = "conversation.json"
CONTEXT = "conversation_context.json"
METADATA = "conversation_metadata.json"
ACTIVE = ("starting", "queued", "working", "verifying", "cancelling")
RETRYABLE = ("blocked", "cancelled")
STATES = (*ACTIVE, "requested", "proposed", "blocked", "review", "completed", "discarded", "cancelled")


def _validate_context(counts):
    if (not isinstance(counts, dict) or set(counts) != {"used", "total"}
            or any(type(n) is not int for n in counts.values()) or not 0 <= counts["used"] <= counts["total"]):
        raise ValueError


def validate_metadata(data):
    if data.get("selection") is not None:
        plans.validate_chat_choice(data["selection"])
    try:
        if data.keys() - {"selection", "turns", "suspended"}:
            raise ValueError
        if "suspended" in data and (data["suspended"] is not True or not data.get("selection")):
            raise ValueError
        for key, turn in data.get("turns", {}).items():
            if not re.fullmatch("[a-f0-9]{32}", key) or turn.keys() - {"created_at", "context"}:
                raise ValueError
            # O histórico anterior guardava contagens, mas não a hora de envio.
            if set(turn) != {"context"} and not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", turn["created_at"]):
                raise ValueError
            if "context" in turn:
                _validate_context(turn["context"])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise StorageError("Metadados da conversa inválidos. Confira os dados do projeto.") from None


def validate(history, *, entries=None):
    """Uma recuperação de backup não pode transformar um registro parcial em tarefa."""
    fields = {"id", "message", "kind", "state", "principal", "executor", "plan", "pending",
              "run_id", "principal_run", "model", "answer", "reason", "files", "stat", "branch", "diff_sha256",
              "target_branch", "application", "retry_id", "context"}
    try:
        for key, turn in history.items() if entries is None else entries:
            if (not re.fullmatch("[a-f0-9]{32}", key) or turn["id"] != key or turn.keys() - fields
                    or turn["kind"] not in ("chat", "task", "local") or turn["state"] not in STATES
                    or type(turn["message"]) is not str or not 1 <= len(turn["message"]) <= 2000):
                raise ValueError
            if "context" in turn:
                _validate_context(turn["context"])
            if any(not isinstance(turn[k], dict) for k in ("principal", "executor", "application", "pending") if k in turn):
                raise ValueError
            # O candidato 8 gravava null se a tarefa existia, mas a execução não chegou a iniciar.
            if "run_id" in turn and type(turn["run_id"]) is not str and not (
                    turn["run_id"] is None and turn["state"] == "blocked" and turn["kind"] in ("chat", "task")):
                raise ValueError
            if any(type(turn[k]) is not str for k in ("answer", "reason", "model", "stat", "branch",
                                                     "principal_run", "diff_sha256") if k in turn):
                raise ValueError
            if "files" in turn and (not isinstance(turn["files"], list) or any(type(f) is not str for f in turn["files"])):
                raise ValueError
            for role in ("principal", "executor"):
                if role in turn and any(type(value) is not str for value in turn[role].values()):
                    raise ValueError
            # O cartão e a resposta HTTP precisam ser serializáveis mesmo com dados aninhados.
            json.dumps(turn, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if turn["state"] == "completed":
                if turn["kind"] != "local" and type(turn["principal"]["agent"]) is not str:
                    raise ValueError
                if turn["kind"] == "task":
                    if "plan" not in turn or type(turn["executor"]["agent"]) is not str:
                        raise ValueError
                elif type(turn["answer"]) is not str:
                    raise ValueError
            if "plan" in turn:
                if turn["kind"] != "task":
                    raise ValueError
                plans.parse(json.dumps(turn["plan"], ensure_ascii=False), turn["executor"])
            elif turn["state"] in ("proposed", "verifying", "review"):
                raise ValueError
            if "pending" in turn:
                item = turn["pending"]
                expected = {"requested": "development_scope", "proposed": "development_scope", "review": "owner_review",
                            "completed": "apply_delivery"}
                if (set(item) != {"action", "subject_digest"} or item["action"] != expected[turn["state"]]
                        or not re.fullmatch("[a-f0-9]{64}", item["subject_digest"])):
                    raise ValueError
            if "retry_id" in turn and (turn["state"] not in RETRYABLE or turn["retry_id"] == key
                    or not re.fullmatch("[a-f0-9]{32}", turn["retry_id"]) or turn["retry_id"] not in history):
                raise ValueError
            if "target_branch" in turn and type(turn["target_branch"]) is not str:
                raise ValueError
            if "application" in turn:
                item = turn["application"]
                if (turn["state"] != "completed" or set(item) != {"branch", "base", "commit", "state"}
                        or item["state"] not in ("prepared", "applied") or not plans.plain(item["branch"], 240)
                        or not all(runtime.GIT_REVISION.fullmatch(item[k]) for k in ("base", "commit"))):
                    raise ValueError
            delivery = turn["state"] == "review" or "application" in turn or (
                turn["state"] == "completed" and ("pending" in turn or "files" in turn))
            if delivery and (not re.fullmatch("[a-f0-9]{12}", turn["run_id"])
                    or not re.fullmatch("[a-f0-9]{64}", turn["diff_sha256"])
                    or turn["plan"]["mode"] != "edit" or not isinstance(turn["files"], list)
                    or not set(turn["files"]) <= set(turn["plan"]["paths"])):
                raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError, StorageError, RecursionError):
        raise StorageError("Histórico da conversa inválido. Confira a integridade em Dados locais.") from None


def readable_rows(history, original):
    valid = {}
    for key, turn in history.items():
        try:
            validate(history, entries=[(key, turn)])
        except StorageError:
            continue
        valid[key] = turn
    invalid = len(history) - len(valid)
    if invalid and valid and all("retry_id" not in t or t["retry_id"] in valid for t in valid.values()):
        return valid, {"revision": digest(original), "invalid": invalid}
    return valid, None


def open_history(store, pid, metadata):
    """Uma linha ilegível impede a regravação, mas não a consulta das demais."""
    history, original = store.conversation_snapshot(pid)
    valid, recovery = readable_rows(history, original)
    if len(valid) != len(history):
        return valid, "Algumas mensagens não puderam ser lidas. O histórico foi preservado. Confira Dados locais.", recovery
    legacy = {k: t["context"] for k, t in history.items() if "context" in t}
    if legacy and metadata is not None:
        turns = metadata.setdefault("turns", {})
        changed = False
        for key, counts in legacy.items():
            details = turns.setdefault(key, {})
            if "context" not in details:
                details["context"] = counts
                changed = True
            elif details["context"] != counts:
                return valid, "Há duas contagens diferentes para uma mensagem. O histórico foi preservado.", None
        # Primeiro copie os contadores. Uma interrupção deixa a operação repetível.
        try:
            if changed:
                store.write_history(pid, METADATA, metadata)
            clean = {k: {f: v for f, v in t.items() if f != "context"} for k, t in history.items()}
            store.migrate_conversation(pid, clean, original)
        except (StorageError, OSError):
            return valid, "Não foi possível atualizar o histórico. Confira Dados locais antes de continuar.", None
        return clean, None, None
    return valid, None, None


def save(store, pid, turn):
    with store.stage_lock:
        history = store.read_structured(pid, NAME)
        history[turn["id"]] = turn
        store.write_history(pid, NAME, history)


def block(turn, reason):
    turn.update(state="blocked", reason=reason)
    turn.pop("pending", None)


def request(turn):
    if turn.get("plan"):
        return plans.payload(turn)
    choice = turn["principal"]
    return dict(request_id="chat_" + turn["id"], title="Plano da tarefa" if turn["kind"] == "task" else "Conversa",
                mode="read_only", budget={"maxCalls": 1},
                **{key: choice[key] for key in ("agent", "account_id", "model", "effort")})


def start(store, pid, turn, workspace, authority_id, *, prompt):
    body = request(turn)
    if turn.get("plan"):
        result = headless.delegate(store, pid, {**body, "authority_id": authority_id})
        return result["run_id"]

    def authorize(config):
        return headless._check_development(store, pid, authority_id, config, Path(workspace),
                                           body["agent"], body["account_id"], [], body["request_id"], mode="read_only")

    with store.stage_lock:
        config = runtime._load_config(store, pid)
        grant = authorize(config)
        mid, tid = headless._task(store, pid, body, digest([body, turn["message"]]), set())
        previous = runtime.initial_task_run(store, pid, mid, tid)
        if previous:
            return previous
    data = {key: body[key] for key in ("agent", "account_id", "model", "effort", "mode")}
    result = runtime.run(store, pid, dict(data, module_id=mid, task_id=tid, workspace=workspace,
                         revision=runtime._revision(config), prompt=prompt, confirm=True, queue_if_busy=True,
                         unattended=True), authority=grant, authorize_start=authorize)
    return result["id"]


def _finish(store, pid, turn, run):
    result = run.get("result") or {}
    if run["status"] == "cancelled" and result.get("code") in ("cancelled", "cancelled_while_queued"):
        turn["state"] = "cancelled"
        return
    if run["status"] != "completed" or result.get("scope_violation"):
        code = result.get("error_kind") or result.get("code")
        block(turn, {
            "usage_limit": "A franquia acabou. Aguarde a renovação da conta.",
            "authentication_required": "Verifique o login em Contas e agentes.",
            "timeout": "O tempo acabou. Reduza o pedido e tente novamente.",
            "edit_scope_violation": "Houve mudanças fora do plano. Confira o histórico antes de ajustar o pedido.",
        }.get(code, "A execução foi interrompida. Confira o histórico antes de reenviar."))
        return
    reply = runtime.read_reply(store, pid, run["id"])["reply"]
    if turn["kind"] == "task" and not turn.get("plan"):
        try:
            plan = plans.parse(reply, turn["executor"])
            plans.check_files(run["workspace"], plan["paths"])
            turn["plan"] = plan
        except StorageError:
            block(turn, plans.INVALID)
            return
        turn.update(state="proposed", principal_run=turn.pop("run_id"))
        return
    if reply:
        turn["answer"] = redact(reply)
    if run["mode"] == "read_only":
        if not reply:
            block(turn, "Resposta indisponível. Confira o histórico antes de reenviar.")
        else:
            turn["state"] = "completed"
        return
    turn["state"] = "verifying"


def finished(store, pid, run):
    """Chamado sob L1. Só captura a resposta final dos turnos enviados pelo Chat."""
    history = store.read_structured(pid, NAME)
    if not history or run["resume_of"] or not any(t["state"] in ACTIVE for t in history.values()):
        return
    task = runtime.task_of(store, pid, run["module_id"], run["task_id"])
    key = task.get("operational_request", {}).get("id", "")
    turn = history.get(key.partition("_")[2])
    if (turn and turn["state"] in ACTIVE and turn.get("run_id", run["id"]) == run["id"]
            and request(turn)["request_id"] == key):
        turn["run_id"] = run["id"]
        _finish(store, pid, turn, {**run, "status": run["state"]})
        save(store, pid, turn)


def rejected(turn):
    # O leitor do candidato 8 já admite cancelamento, motivo e nova tentativa.
    turn.pop("pending", None)
    turn.update(state="cancelled", reason="Entrega recusada. A cópia da tarefa foi preservada. Nada foi aplicado ao projeto.")


def refresh(store, pid, turn):
    if turn["state"] == "starting":
        # Houve queda na fronteira do lançamento. Anexe a execução original, nunca a repita.
        key = request(turn)["request_id"]
        for module in headless.planning.get_modules(store, pid):
            for task in module["tasks"]:
                if task.get("operational_request", {}).get("id") == key:
                    turn["run_id"] = runtime.initial_task_run(store, pid, module["id"], task["id"])
        if not turn.get("run_id"):
            turn.pop("run_id", None)
            block(turn, "O início foi interrompido. Confira o histórico antes de reenviar.")
            return
    run = runtime.get_run(store, pid, turn["run_id"])
    if turn["state"] in ("verifying", "review"):
        diff = (run.get("result") or {}).get("diff") or {}
        if run.get("review") == "accepted":
            turn.pop("pending", None)
            turn["state"] = "completed"
        elif run.get("review") == "rejected" and turn.get("files"):
            rejected(turn)
        elif (run.get("review") != "pending" or not diff or diff.get("diff_truncated")
              or not set(diff["files"]) <= set(turn["plan"]["paths"])):
            block(turn, "Não há uma alteração completa dentro do plano. Confira o histórico.")
        else:
            try:
                runtime.read_diff(store, pid, run["id"])
            except (StorageError, OSError):
                block(turn, "As alterações não conferem com o registro da tarefa. Confira o histórico.")
                return
            turn.update(state="review", files=diff["files"], branch=run["branch"],
                        diff_sha256=diff["diff_sha256"], stat=diff["stat"])
            if "target_branch" in run.get("execution_policy", {}):
                turn["target_branch"] = run["execution_policy"]["target_branch"]
    elif run["status"] == "cancellation_pending":
        turn["state"] = "cancelling"
    elif run["status"] == "queued":
        if turn["state"] != "cancelling":
            turn["state"] = "queued"
    elif run["status"] == "interrupted" or run.get("finished_at"):
        _finish(store, pid, turn, run)
    else:
        turn["state"] = "working"
