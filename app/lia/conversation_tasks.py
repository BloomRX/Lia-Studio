"""Transições da conversa. O navegador só devolve o ID e a revisão do cartão."""
import re
from datetime import datetime, timezone
from uuid import uuid4

from . import agent_runtime as runtime, conversation_plan as plans, conversation_runs as runs
from . import conversation_delivery as delivery
from . import consent_text, headless, local_model_chat, project_source, resource_admission
from .conversation_adapter import window_consent
from .coordination_profiles import digest
from .env_contract import redact
from .storage import StorageError

_FIELDS = {
    "message": {"kind", "message", "selection", "confirm"}, "refresh": set(), "adjust": {"card"},
    "reject": {"card"}, "confirm_reject": {"subject_digest", "consent_id"},
    "authorize": {"card"}, "accept": {"card"}, "confirm": {"subject_digest", "consent_id"},
    "retry": {"card", "selection"}, "cancel": {"card"}, "apply": {"card"},
}


def _card(pid, turn):
    return digest([pid, {k: v for k, v in turn.items() if k != "pending"}])


def public(pid, turn, metadata=None):
    item = {**turn, "card": _card(pid, turn)}
    if metadata:
        item.update(metadata.get("turns", {}).get(turn["id"], {}))
    for key in ("principal", "executor"):
        if key in item:
            item[key] = {k: v for k, v in item[key].items() if k != "binding"}
    return item


def _decided(store, pid, turn):
    """Aplica ao cartão em revisão a decisão que o núcleo já registrou (queda ou tela Execuções)."""
    review = runtime.get_run(store, pid, turn["run_id"]).get("review")
    if review == "accepted":
        turn.pop("pending", None)
        turn["state"] = "completed"
    elif review == "rejected" and turn.get("files"):
        runs.rejected(turn)
    else:
        return False
    return True


def history(store, pid):
    with store.stage_lock:
        try:
            metadata = store.read_structured(pid, runs.METADATA)
            share = store.read_structured(pid, runs.CONTEXT).get("share")
        except StorageError:
            # Sem uma escolha confiável, só exiba as mensagens. Não migre nem selecione outra conta.
            rows, _, _ = runs.open_history(store, pid, None)
            return {"turns": [public(pid, row) for row in rows.values()], "suspended": True,
                    "warning": "Não foi possível ler as escolhas da conversa. Confira Dados locais."}
        rows, warning, recovery = runs.open_history(store, pid, metadata)
        if not warning and not (store.get_entry(pid) or {}).get("archived", True):
            for turn in rows.values():
                if turn["state"] == "review":
                    try:
                        if _decided(store, pid, turn):
                            runs.save(store, pid, turn)
                    except (StorageError, OSError, AttributeError, KeyError, TypeError, ValueError):
                        pass  # Registro ilegível ou malformado: o cartão fica como está e a conversa abre.
        return {"turns": [public(pid, row, metadata) for row in rows.values()],
                **({"recovery": recovery} if recovery else {}),
                **({"warning": warning} if warning else {}),
                "share": share,
                "selection": metadata.get("selection"), "suspended": metadata.get("suspended", False)}


def _record(store, pid, key, **details):
    # Sob stage_lock. O leitor anterior só admite os campos originais em conversation.json.
    metadata = store.read_structured(pid, runs.METADATA)
    turns = metadata.setdefault("turns", {})
    if key not in turns:
        turns[key] = {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    turns[key].update(details)
    store.write_history(pid, runs.METADATA, metadata)


def _choice(principal):
    return {k: principal[k] for k in ("agent", "account_id", "model", "effort")}


def _new(store, body):
    text, kind = body["message"], body["kind"]
    if body["confirm"] is not True:
        raise StorageError("Confirme o envio da mensagem.")
    if (type(text) is not str or not text.strip() or len(text) > 2000
            or not text.replace("\n", "").isprintable() or kind not in ("chat", "task", "local")):
        raise StorageError("Escreva uma mensagem de até 2.000 caracteres.")
    if redact(text) != text:
        raise StorageError("Retire os dados privados da mensagem.")
    turn = dict(id=body["id"], message=text, kind=kind, state="requested")
    if kind == "local":
        model = body["selection"]
        if type(model) is not str or not model or len(model) > 200:
            raise StorageError("Escolha o modelo local.")
        return dict(turn, model=model)
    turn.update(plans.roles(store, kind, body["selection"]))
    if body["selection"] != _choice(turn["principal"]):
        raise StorageError("A conta mudou. Reabra o Chat e confira a seleção.")
    return turn


def _consent(window, pid, turn, body, action, subject, text):
    if body["action"] == "confirm" and turn["pending"]["action"] != action:
        raise StorageError("A prévia mudou. Confira o cartão novamente.")
    pending = window_consent(window, action, [_card(pid, turn), subject, text], text, body)
    if pending is None:
        turn.pop("pending")
        return True
    turn["pending"] = pending
    return False


def _policy(store, pid, turn, body, window):
    entry, descriptor, _, root = project_source.source_of(store, pid)
    workspace = project_source.repository(root)
    if not workspace or entry.get("archived"):
        raise StorageError("Abra um projeto Git ativo antes de conversar.")
    roles = plans.roles(store, turn["kind"], _choice(turn["principal"]))
    if any(turn[key] != value for key, value in roles.items()):
        raise StorageError("As contas ou preferências mudaram. Peça outro plano.")
    req = runs.request(turn)
    choice = turn["executor" if turn.get("plan") else "principal"]
    paths = req.get("write_paths", [])
    plans.check_files(workspace, paths)
    for grant in headless.approval_status(store, pid)["requests"]:
        if (grant["action"] == headless.DEVELOPMENT and grant["state"] == "approved"
                and grant["contract_matches"] and grant["workspace"] == workspace
                and "policy_configured_at" in grant and not grant["scope"]["engine_actions"]
                and grant["scope"].get("conversation_binding", choice["binding"]) == choice["binding"]
                and headless._development_scope_covers(grant["scope"], req["agent"], req["account_id"],
                                                       paths, req["request_id"], req["mode"])):
            if body["action"] == "confirm":
                raise StorageError("A permissão mudou. Confira o cartão novamente.")
            turn.pop("pending", None)
            return workspace, grant["id"]
    policy = dict(path=str(descriptor), accounts=[choice["name"]], write_roots=paths, engine_actions=[])
    conversation = dict(pid=pid, mode=req["mode"], account_id=req["account_id"],
                        model=choice["model"], effort=choice["effort"])
    preview = headless.development_policy(store, policy, conversation=conversation)
    if (preview["workspace"] != workspace or preview["write_roots"] != paths or preview["engine_actions"]
            or preview["accounts"] != [{"name": choice["name"], "agent": choice["agent"]}]):
        raise StorageError("A prévia não corresponde ao cartão. Peça outro plano.")
    text = preview.pop("confirmation")
    if not _consent(window, pid, turn, body, "development_scope", preview, text):
        return None
    applied = headless.development_policy(store, dict(policy, revision=preview["revision"], confirm=True),
                                          conversation=conversation)
    if applied["project_id"] != pid:
        raise StorageError("O vínculo do projeto mudou.")
    return workspace, applied["authority_id"]


def _reject(store, pid, turn, body, window):
    if _decided(store, pid, turn):
        return
    rid = turn["run_id"]
    run = runtime.get_run(store, pid, rid)
    task = runtime.task_of(store, pid, run["module_id"], run["task_id"])
    diff = (run.get("result") or {}).get("diff") or {}
    sha = diff.get("diff_sha256")
    if (task.get("operational_request", {}).get("id") != runs.request(turn)["request_id"]
            or run["state"] != "completed" or run.get("integration") or diff.get("diff_truncated")
            or diff.get("files") != turn["files"] or sha != turn["diff_sha256"] or run["branch"] != turn["branch"]):
        raise StorageError("A entrega mudou desde a revisão. Confira o histórico.")
    if run["review"] != "pending":
        raise StorageError("Esta entrega já foi avaliada em outro lugar. Confira o histórico.")
    runtime.read_diff(store, pid, rid)
    text = consent_text.delivery("Recusar a entrega? A cópia da tarefa será mantida, sem aplicar ao projeto.",
                                 store.get_entry(pid)["name"], rid, run, sha, files=turn["files"])
    # A decisão faz parte do objeto autorizado. Uma confirmação de aceite nunca vale para recusa.
    if body["action"] == "confirm_reject":
        body = dict(body, action="confirm")
    if not _consent(window, pid, turn, body, "owner_review", ["reject", rid, sha, turn["branch"]], text):
        return
    runtime.review(store, pid, rid, {"decision": "reject", "confirm": True}, keep_worktree=True)
    runs.rejected(turn)


def _accept(store, pid, turn, body, window):
    rid = turn["run_id"]
    if _decided(store, pid, turn):
        return
    try:
        run, sha = headless._technical_scope(store, pid, rid)
    except StorageError:
        raise StorageError("A entrega não confere mais com o registro da tarefa. Confira o histórico.") from None
    if sha != turn["diff_sha256"] or run["branch"] != turn["branch"]:
        raise StorageError("A entrega mudou desde a revisão. Confira o histórico.")
    text = consent_text.delivery("Aceitar a entrega na branch da tarefa? A branch do projeto ficará intacta.",
                                 store.get_entry(pid)["name"], rid, run, sha, files=turn["files"])
    if not _consent(window, pid, turn, body, "owner_review", [rid, sha, turn["branch"]], text):
        return
    decision = {"decision": "accept", "confirm": True}
    if (run.get("technical_review") or {}).get("state") != "accepted":
        headless.review_edit(store, pid, rid, decision, owner=True)
    headless.accept_as_owner(store, pid, rid, decision)
    turn["state"] = "completed"


def _apply(store, pid, turn, body, window):
    if turn.get("application", {}).get("state") == "applied":
        return
    root, target, position, text = delivery.inspect_delivery(store, pid, turn)
    if position != "advanced":
        if not _consent(window, pid, turn, body, "apply_delivery", [str(root), target, position], text):
            return
        turn["application"] = target
        runs.save(store, pid, turn)
    turn.pop("pending", None)
    delivery.advance(store, pid, turn, root, target, position)


def _cancel(store, pid, turn):
    rid = turn["run_id"]
    run = runtime.get_run(store, pid, rid)
    task = runtime.task_of(store, pid, run["module_id"], run["task_id"])
    if task.get("operational_request", {}).get("id") != runs.request(turn)["request_id"]:
        raise StorageError("A execução não corresponde a esta mensagem.")
    if run.get("finished_at") or run["status"] == "interrupted":
        runs.refresh(store, pid, turn)
    else:
        result = runtime.cancel(store, pid, rid, {"confirm": True})
        turn["state"] = "cancelled" if result["status"] == "cancelled" else "cancelling"
    runs.save(store, pid, turn)


def _chat_choice(store, pid):
    metadata = store.read_structured(pid, runs.METADATA)
    if metadata.get("suspended"):
        raise StorageError("Escolha uma conta disponível para conversar.")
    return metadata.get("selection")


def _check_retry(store, pid, previous, expected):
    if previous["kind"] == "chat":
        choice = _chat_choice(store, pid) or _choice(plans.roles(store, "chat")["principal"])
    else:
        choice = _choice(previous["principal"])
    if choice != expected:
        raise StorageError("A conta, o modelo ou o esforço mudou. Reabra a conversa e confira a escolha antes de tentar de novo.")
    return choice


def _retry(store, pid, previous, expected):
    # Outra solicitação começa pela leitura. O plano anterior nunca autoriza a nova edição.
    choice = _check_retry(store, pid, previous, expected)
    turn = _new(store, dict(id=uuid4().hex, kind=previous["kind"], message=previous["message"], confirm=True,
                            selection=choice))
    _record(store, pid, turn["id"])
    history = store.read_structured(pid, runs.NAME)
    history[previous["id"]] = dict(previous, retry_id=turn["id"])
    history[turn["id"]] = turn
    store.write_history(pid, runs.NAME, history)
    return turn


def _launch(store, pid, turn, target):
    prompt = None
    if not turn.get("plan"):
        with store.stage_lock:
            entry = store.get_entry(pid)
            counts = {}
            prompt = plans.prompt(turn, store.read_structured(pid, runs.NAME).values(),
                                  objective=entry.get("description") or entry["name"],
                                  share=store.read_structured(pid, runs.CONTEXT).get("share"),
                                  counts=counts)
            _record(store, pid, turn["id"], context=counts)
    turn["state"] = "starting"
    runs.save(store, pid, turn)
    try:
        if turn["kind"] == "local":
            result = local_model_chat.chat(prompt, turn["model"], True, max_prompt=local_model_chat.MAX_EXTENDED_PROMPT)
            turn.update(state="completed", answer=redact(result["answer"]))
        else:
            rid = runs.start(store, pid, turn, *target, prompt=prompt)
            with store.stage_lock:
                latest = store.read_structured(pid, runs.NAME)[turn["id"]]
                if latest["state"] != "starting":  # O supervisor já publicou a resposta.
                    return latest
                turn.update(state="working", run_id=rid)
                runs.refresh(store, pid, turn)
                runs.save(store, pid, turn)
                return turn
    except (StorageError, OSError, resource_admission.Busy) as exc:
        reason = "Não foi possível iniciar. Confira os recursos e o histórico."
        if isinstance(exc, headless.Blocked):
            reason = str(exc) + ". " + exc.action
        elif isinstance(exc, StorageError):
            reason = str(exc)
        runs.block(turn, redact(reason))
    runs.save(store, pid, turn)
    return turn


def transition(store, pid, body, window):
    action, key = body.get("action"), body.get("id")
    if action == "recover" and set(body) == {"action", "revision", "confirm"}:
        with store.stage_lock:
            if not window or body["confirm"] is not True or (store.get_entry(pid) or {}).get("archived", True):
                raise StorageError("Confirme a recuperação na conversa de um projeto ativo.")
            store.read_structured(pid, runs.METADATA)
            store.read_structured(pid, runs.CONTEXT)
            return store.recover_conversation(pid, body["revision"])
    if (action == "selection" and set(body) == {"action", "selection", "previous"} or
            action == "suspend_selection" and set(body) == {"action", "previous"} and body["previous"]):
        with store.stage_lock:
            if not window or (store.get_entry(pid) or {}).get("archived", True):
                raise StorageError("Reabra a conversa na janela do Studio.")
            metadata = store.read_structured(pid, runs.METADATA)
            if metadata.get("selection") != body["previous"]:
                raise StorageError("A escolha da conversa mudou. Reabra a conversa.")
            if action == "suspend_selection":
                store.write_history(pid, runs.METADATA, dict(metadata, suspended=True))
                return {"suspended": True}
            metadata.pop("suspended", None)
            choice = body["selection"]
            if choice is not None:
                plans.roles(store, "chat", choice)
            store.write_history(pid, runs.METADATA, dict(metadata, selection=choice))
            return {"selection": choice}
    if (action == "context" and type(body.get("share")) is bool
            and not set(body) - {"action", "share", "previous"}
            and ("previous" not in body or type(body["previous"]) is bool)):
        with store.stage_lock:
            if not window or (store.get_entry(pid) or {}).get("archived", True):
                raise StorageError("Reabra a conversa na janela do Studio.")
            choice = store.read_structured(pid, runs.CONTEXT)
            if choice.get("share") is body["share"]:
                return choice
            if choice.get("share") is not body.get("previous"):
                raise StorageError("A escolha de contexto mudou. Reabra a conversa.")
            choice = dict(choice, share=body["share"])
            store.write_history(pid, runs.CONTEXT, choice)
            return choice
    if (type(key) is not str or not re.fullmatch("[a-f0-9]{32}", key) or type(action) is not str
            or action not in _FIELDS or set(body) != {"id", "action"} | _FIELDS[action]):
        raise StorageError("Pedido de conversa inválido.")

    def response(turn):
        return public(pid, turn, store.read_structured(pid, runs.METADATA))

    with headless._submission((store.projects_dir, pid, "turn", key)):
        with store.stage_lock:
            if (store.get_entry(pid) or {}).get("archived", True):
                raise StorageError("Reabra o projeto antes de conversar.")
            turn = store.read_structured(pid, runs.NAME).get(key)
            if action == "message":
                if turn:
                    if (turn["message"], turn["kind"]) != (body["message"], body["kind"]):
                        raise StorageError("Esse envio já foi registrado com outra mensagem.")
                    return response(turn)
                if body["kind"] == "chat":
                    selection = _chat_choice(store, pid)
                    if selection and selection != body["selection"]:
                        raise StorageError("A escolha da conversa mudou. Reabra a conversa.")
                turn = _new(store, body)
                _record(store, pid, key)
            elif not turn:
                raise StorageError("Mensagem não encontrada neste projeto.")
            elif action == "refresh":
                if turn["state"] in (*runs.ACTIVE, "review"):
                    if turn["kind"] == "local":
                        runs.block(turn, "A resposta local foi interrompida. Envie novamente se quiser.")
                    else:
                        before = digest(turn)
                        runs.refresh(store, pid, turn)
                        if before == digest(turn):
                            return response(turn)
                    runs.save(store, pid, turn)
                return response(turn)
            elif action in ("confirm", "confirm_reject"):
                if not turn.get("pending"):
                    return response(turn)
                if turn["pending"]["subject_digest"] != body["subject_digest"]:
                    raise StorageError("Confira a prévia atual.")
            elif body["card"] != _card(pid, turn):
                return response(turn)
            if turn.get("pending") and (action == "cancel" or (
                    action == "adjust" and turn["state"] in ("proposed", "requested"))):
                window.cancel(turn.pop("pending")["subject_digest"])
                if action == "cancel":
                    if turn["state"] in ("requested", "proposed"):
                        turn["state"] = "cancelled"
                    runs.save(store, pid, turn)
                    return response(turn)
            if action == "cancel" and turn["state"] in ("working", "queued") and turn.get("run_id"):
                _cancel(store, pid, turn)
                return response(turn)
            if action == "retry" and turn["state"] in runs.RETRYABLE and turn["kind"] != "local":
                if turn.get("retry_id"):
                    return response(turn)
                turn = _retry(store, pid, turn, body["selection"])
            elif action == "retry" and turn["state"] == "requested":
                if turn["kind"] == "local":
                    raise StorageError("Envie novamente a mensagem ao modelo local.")
                if _check_retry(store, pid, turn, body["selection"]) != _choice(turn["principal"]):
                    raise StorageError("A conta deste pedido mudou. Confira a escolha e envie novamente.")
            if action == "adjust" and turn["state"] in ("proposed", "requested"):
                turn["state"] = "discarded"
            elif turn["state"] == "review" and action in ("reject", "confirm_reject"):
                _reject(store, pid, turn, body, window)
                runs.save(store, pid, turn)
                return response(turn)
            elif turn["state"] == "review" and action in ("accept", "confirm"):
                _accept(store, pid, turn, body, window)
            elif (turn["state"] == "completed" and turn.get("files") and action in ("apply", "confirm")
                  and turn.get("plan", {}).get("mode") == "edit"):
                _apply(store, pid, turn, body, window)
            elif ((turn["state"] == "requested" and action in ("message", "retry", "confirm"))
                  or (turn["state"] == "proposed" and action in ("authorize", "confirm"))):
                try:
                    target = () if turn["kind"] == "local" else _policy(store, pid, turn, body, window)
                except headless.Blocked as exc:
                    runs.block(turn, str(exc) + ". " + exc.action)
                    target = None
                if target is None:
                    runs.save(store, pid, turn)
                    return response(turn)
            else:
                return response(turn)
            if turn["state"] in ("discarded", "review", "completed", "cancelled"):  # Nada a lançar.
                runs.save(store, pid, turn)
                return response(turn)
        return response(_launch(store, pid, turn, target))
