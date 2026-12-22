"""Confirmação do cartão pela sessão desktop já autenticada no roteador."""
from . import agent_accounts
from .desktop_session import DesktopSession
from .storage import FieldError


def window_consent(window: DesktopSession, action, subject, text, body):
    # O digest público inclui um nonce da sessão. Recalcular o conteúdo do
    # cartão no servidor, sem aceitar uma aprovação implícita ou de outra prévia.
    if body["action"] == "confirm":
        if not agent_accounts.valid_id(body["consent_id"]):
            raise FieldError("consent_id", "Confirmação inválida.", "confirmação da janela",
                             "confira a prévia novamente", status=403)
        return window.gate(action, subject, text, body["consent_id"], require=True,
                           subject_digest=body["subject_digest"])
    preview = window.gate(action, subject, text)
    return {key: preview[key] for key in ("action", "subject_digest")}
