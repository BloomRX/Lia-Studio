"""Autoridade efêmera de uma janela. Nenhuma rota pode emitir o cookie ou aprovar."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from threading import Lock, Thread, current_thread
from time import monotonic, sleep
import unicodedata

from . import local_server, windows_consent
from .consent_monitor import ConsentRequest, Trace
from .storage import FieldError, StorageError


def _denied():
    return FieldError("consent_id", "confirmação ausente, vencida ou diferente da prévia",
                      "confirmação da janela para esta operação", "gere outra prévia e confirme no Windows", status=403)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class DesktopSession:
    TTL = 90

    def __init__(self, root, *, trace=None):
        self.root = root
        self.credential = None
        self.hwnd = None
        self.bootstrapping = False
        self.cookie_name = "lia_" + secrets.token_hex(12)
        self._cookie_hash = None
        self.ref_key = secrets.token_bytes(32)
        self._lock = Lock()
        self._tickets = {}
        self._prompt = None
        self._consent = None
        self._closing_at = None
        self._timed_out = False
        self._wait_for = None
        self.defer_close = None
        self.trace = trace or Trace()

    def issue(self, hwnd):
        """Called only from the native WebView controller, on its UI thread."""
        with self._lock:
            if not hwnd or self.hwnd or not self.credential or self._closing_at is not None:
                raise _denied()
            token = secrets.token_urlsafe(32)
            self.hwnd = hwnd
            self._cookie_hash = local_server._digest_owner_token(token)
            return token

    def _revoke_session(self):
        with self._lock:
            if self._closing_at is None:
                self._closing_at = monotonic()
                self.trace.log("fechamento")
                if self._prompt or (self._consent and self._consent.is_set()):
                    self._wait_for = self._prompt, self._consent
                for ticket in self._tickets.values():
                    self._revoke(ticket)
                self.hwnd = self._cookie_hash = None
                self.credential = None
                self._tickets.clear()

    def begin_close(self):
        self._revoke_session()
        if self._wait_for and self.defer_close:
            return self.defer_close()

    def close(self):
        self._revoke_session()
        if not self._wait_for:
            return True
        # Mesmo prazo para closing, closed e a drenagem do servidor. O HWND
        # continua vivo durante o fechamento normal, sem bloquear sua thread.
        worker, consent = self._wait_for
        until = self._closing_at + 6
        while True:
            consent.observe()
            running = worker and worker.is_alive()
            if not running and consent.settled(self._closing_at):
                return True
            remaining = until - monotonic()
            if remaining <= 0 or worker is current_thread():
                if not self._timed_out:
                    self._timed_out = True
                    self.trace.log("prazo")
                return False
            if running:
                worker.join(timeout=min(.1, remaining))
            else:
                sleep(min(.1, remaining))

    def still_pending(self):
        worker, consent = self._wait_for
        consent.observe()
        return bool(worker and worker.is_alive() or consent.visible)

    @staticmethod
    def _revoke(ticket, expired=None):
        if ticket["state"] in ("preview", "pending", "approved"):
            ticket.update(state="expired" if expired else "denied",
                          reason=expired or "Confirmação cancelada.")
            if "cancel" in ticket:
                ticket["cancel"].set()

    def cancel(self, subject_digest):
        """Revoga apenas a prévia indicada pelo cartão, inclusive antes do pedido."""
        with self._lock:
            ticket = self._tickets.get(subject_digest)
            if ticket:
                self._revoke(ticket)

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
                self._revoke(ticket, "A confirmação expirou.")

    def account_consent(self, scope, message, consent_id):
        """Authorize the CLI probe first, then bind adoption to the observed identity."""
        if consent_id is None:
            return self.gate("inspect_account", scope, message)
        binding = _digest(scope)
        with self._lock:
            self._current()
            for ticket in self._tickets.values():
                if (ticket.get("id") == consent_id and ticket["action"] == "adopt_account"
                        and ticket["state"] == "approved" and ticket.get("probe") == binding):
                    # Only this request may recheck the CLI. The full fingerprint
                    # and deadline are still mandatory after the probe.
                    del ticket["probe"]
                    return lambda subject, text: self.gate("adopt_account", subject, text, consent_id)
        self.gate("inspect_account", scope, message, consent_id, require=True)
        return lambda subject, text: self.gate("adopt_account", subject, text, probe=binding)

    def gate(self, action, subject, description, consent_id=None, *, require=False,
             subject_digest=None, probe=None):
        """Return a preview, or consume exactly one approval of the recomputed subject."""
        fingerprint = _digest([action, subject, description])
        with self._lock:
            self._current()
            if consent_id is not None and (type(consent_id) is not str or not consent_id):
                raise _denied()
            if consent_id:
                for digest, ticket in self._tickets.items():
                    if (ticket["state"] == "approved" and ticket["fingerprint"] == fingerprint
                            and (subject_digest is None or subject_digest == digest)
                            and ticket["id"] == consent_id):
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
                        self._revoke(ticket, "Há uma prévia mais recente.")
            if len(self._tickets) >= 64:
                for digest, ticket in self._tickets.items():
                    if ticket["state"] in ("preview", "expired", "denied"):
                        del self._tickets[digest]
                        break
                else:
                    raise StorageError("aguarde as confirmações em andamento")
            digest = _digest([fingerprint, secrets.token_hex(16)])
            message = f"{description}\n\nPrévia SHA-256 {digest}"
            if any(c != "\n" and unicodedata.category(c) in ("Cf", "Cc", "Cs", "Zl", "Zp") for c in message):
                raise StorageError("a confirmação contém caracteres inválidos")
            if action in ("development_policy", "development_scope", "owner_review", "apply_delivery"):
                message = windows_consent.ScrollableMessage(message)
            elif len(message.encode("utf-16-le")) > 3200 or message.count("\n") >= 32:
                raise StorageError("simplifique os nomes ou o escopo para conferir a operação no Windows")
            self._tickets[digest] = dict(action=action, fingerprint=fingerprint, state="preview", reason="", probe=probe,
                                         message=message, until=monotonic() + self.TTL)
            return {"state": "preview", "action": action, "subject_digest": digest}

    def request(self, body):
        if (body.keys() != {"action", "subject_digest"} or type(body["subject_digest"]) is not str
                or not re.fullmatch("[0-9a-f]{64}", body["subject_digest"])):
            raise _denied()
        if body["action"] == "cancel":
            self.cancel(body["subject_digest"])
            return {"state": "denied"}
        with self._lock:
            self._current()
            ticket = self._tickets.get(body["subject_digest"])
            if not ticket or ticket["state"] != "preview" or ticket["action"] != body["action"]:
                raise _denied()
            if self._prompt:
                raise FieldError("consent_id", "há uma confirmação aberta no Windows",
                                 "uma confirmação por vez", "conclua a confirmação aberta e tente novamente", status=409)
            self._consent = ConsentRequest(self.trace)
            ticket.update(id=secrets.token_hex(16), state="pending", cancel=self._consent)
            try:
                self._prompt = Thread(target=self._confirm, args=(ticket, self.hwnd), daemon=True, name="LiaConsent")
                self._prompt.start()
            except Exception:
                self._prompt = None
                ticket.update(state="denied", reason="Não foi possível abrir a confirmação.")
                raise _denied() from None
            return {"id": ticket["id"], "state": "pending"}

    def _confirm(self, ticket, hwnd):
        self.trace.log("thread_inicio")
        approved = False
        reason = "O Windows não confirmou a operação."
        try:
            approved = windows_consent.confirm_in_window(
                hwnd, ticket["message"], ticket["until"], ticket["cancel"]) is None
        except windows_consent.SummaryTooLarge as exc:
            reason = str(exc)
        except Exception:
            pass  # Do not expose native errors or treat a failed verification as consent.
        finally:
            with self._lock:
                if ticket["state"] == "pending" and self.hwnd == hwnd:
                    if monotonic() >= ticket["until"]:
                        ticket.update(state="expired", reason="A confirmação expirou.")
                    elif approved and not ticket["cancel"].is_set():
                        ticket.update(state="approved")
                    else:
                        ticket.update(state="denied", reason=reason)
                self.trace.log("thread_fim")
                self._prompt = None

    def status(self, consent_id):
        with self._lock:
            self._current()
            for ticket in self._tickets.values():
                if ticket.get("id") == consent_id:
                    return {"state": ticket["state"], "reason": ticket["reason"]}
            raise _denied()
