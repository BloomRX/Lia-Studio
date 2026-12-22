"""Autoridade efêmera de uma janela. Nenhuma rota pode emitir o cookie ou aprovar."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from threading import Lock, Thread
from time import monotonic
import unicodedata

from . import local_server, windows_consent
from .storage import FieldError, StorageError


def _denied():
    return FieldError("consent_id", "confirmação ausente, vencida ou diferente da prévia",
                      "confirmação da janela para esta operação", "gere outra prévia e confirme no Windows", status=403)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class DesktopSession:
    TTL = 90

    def __init__(self, root):
        self.root = root
        self.credential = None
        self.hwnd = None
        self.bootstrapping = False
        self.cookie_name = "lia_" + secrets.token_hex(12)
        self._cookie_hash = None
        self.ref_key = secrets.token_bytes(32)
        self._lock = Lock()
        self._tickets = {}
        self._prompt_active = False

    def issue(self, hwnd):
        """Called only from the native WebView controller, on its UI thread."""
        with self._lock:
            if not hwnd or self.hwnd or not self.credential:
                raise _denied()
            token = secrets.token_urlsafe(32)
            self.hwnd = hwnd
            self._cookie_hash = local_server._digest_owner_token(token)
            return token

    def close(self):
        with self._lock:
            self.hwnd = self._cookie_hash = None
            self.credential = None
            self._tickets.clear()

    def authenticated(self, headers):
        cookies = headers.get_all("Cookie", [])
        if len(cookies) != 1 or "Authorization" in headers:
            return False
        values = [part.strip().partition("=")[2] for part in cookies[0].split(";")
                  if part.strip().partition("=")[0] == self.cookie_name]
        with self._lock:
            return bool(len(values) == 1 and self._cookie_hash and local_server.OWNER_TOKEN.fullmatch(values[0])
                        and hmac.compare_digest(local_server._digest_owner_token(values[0]), self._cookie_hash))

    def _current(self):
        if not self.hwnd or self.credential != local_server.owner_credential(self.root):
            raise _denied()
        now = monotonic()
        for ticket in self._tickets.values():
            if ticket["until"] <= now and ticket["state"] in ("preview", "pending", "approved"):
                ticket.update(state="expired", reason="A confirmação expirou.")

    def gate(self, action, subject, description, consent_id=None, *, require=False, implicit=False,
             subject_digest=None):
        """Return a preview, or consume exactly one approval of the recomputed subject."""
        fingerprint = _digest([action, subject])
        with self._lock:
            self._current()
            if consent_id is not None and (type(consent_id) is not str or not consent_id):
                raise _denied()
            if consent_id or require or implicit:
                for digest, ticket in self._tickets.items():
                    if (ticket["state"] == "approved" and ticket["fingerprint"] == fingerprint
                            and (subject_digest is None or subject_digest == digest)
                            and (consent_id is None or ticket["id"] == consent_id)):
                        ticket.update(state="expired", reason="Confirmação já utilizada.")
                        return None
                if consent_id or require:
                    raise _denied()
            # Nonce prevents a previously presented digest from being resubmitted even
            # if a future preview has identical inputs. Keep at most one per subject.
            for digest, ticket in list(self._tickets.items()):
                if ticket["fingerprint"] == fingerprint:
                    if ticket["state"] == "preview":
                        del self._tickets[digest]
                    elif ticket["state"] in ("approved", "pending"):
                        ticket.update(state="expired", reason="Há uma prévia mais recente.")
            if len(self._tickets) >= 64:
                for digest, ticket in self._tickets.items():
                    if ticket["state"] in ("preview", "expired", "denied"):
                        del self._tickets[digest]
                        break
                else:
                    raise StorageError("aguarde as confirmações em andamento")
            digest = _digest([fingerprint, secrets.token_hex(16)])
            if len(description) > 1600 or any(unicodedata.category(c) in ("Cf", "Cc", "Cs") for c in description):
                raise StorageError("simplifique os nomes ou o escopo para conferir a operação no Windows")
            self._tickets[digest] = dict(action=action, fingerprint=fingerprint, state="preview", reason="",
                                         message=f"{description}\n\nPrévia SHA-256 {digest}", until=monotonic() + self.TTL)
            return {"state": "preview", "action": action, "subject_digest": digest}

    def request(self, body):
        if (body.keys() != {"action", "subject_digest"} or type(body["subject_digest"]) is not str
                or not re.fullmatch("[0-9a-f]{64}", body["subject_digest"])):
            raise _denied()
        with self._lock:
            self._current()
            ticket = self._tickets.get(body["subject_digest"])
            if not ticket or ticket["state"] != "preview" or ticket["action"] != body["action"] or self._prompt_active:
                raise _denied()
            self._prompt_active = True
            ticket.update(id=secrets.token_hex(16), state="pending")
            try:
                Thread(target=self._confirm, args=(ticket, self.hwnd), daemon=True, name="LiaConsent").start()
            except Exception:
                self._prompt_active = False
                ticket.update(state="denied", reason="Não foi possível abrir a confirmação.")
                raise _denied() from None
            return {"id": ticket["id"], "state": "pending"}

    def _confirm(self, ticket, hwnd):
        approved = False
        try:
            approved = windows_consent.confirm_in_window(hwnd, ticket["message"]) is None
        except Exception:
            pass  # Do not expose native errors or treat a failed verification as consent.
        finally:
            with self._lock:
                self._prompt_active = False
                if ticket["state"] == "pending" and self.hwnd == hwnd:
                    if monotonic() >= ticket["until"]:
                        ticket.update(state="expired", reason="A confirmação expirou.")
                    elif approved:
                        ticket.update(state="approved")
                    else:
                        ticket.update(state="denied", reason="O Windows não confirmou a operação.")

    def status(self, consent_id):
        with self._lock:
            self._current()
            for ticket in self._tickets.values():
                if ticket.get("id") == consent_id:
                    return {"state": ticket["state"], "reason": ticket["reason"]}
            raise _denied()
