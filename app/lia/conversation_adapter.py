"""Fronteira com a sessão e o consentimento nativo da janela (parte A)."""
from .storage import FieldError


class Window:
    def __init__(self, handler):
        server = handler.server
        self.handler = handler
        self.service = getattr(server, "window_consent", None)
        if (server.server_address[0] != "127.0.0.1" or handler.client_address[0] != "127.0.0.1"
                or getattr(server, "coordinator_only", False) or self.service is None
                or self.service.authorized(handler) is not True):
            raise FieldError("window", "Abra o projeto na janela do Studio.", "sessão local",
                             "reabra a janela do Studio", status=403)

    def register(self, action, subject_digest, text):
        self.service.register(self.handler, action, subject_digest, text)

    def consume(self, action, subject_digest, consent_id):
        if (type(consent_id) is not str or not 1 <= len(consent_id) <= 128
                or self.service.consume(self.handler, action, subject_digest, consent_id) is not True):
            raise FieldError("consent", "Confirmação ausente, vencida ou já usada.", "confirmação nativa",
                             "confira a prévia novamente", status=403)
