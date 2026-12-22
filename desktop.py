#!/usr/bin/env python3
"""Shell desktop Windows opcional da Lia Studio (não substitui run.py).

Nenhuma dependência de GUI é importada ao iniciar o Core/CLI. O WebView só
hospeda a SPA existente; não há ponte JS->Python nem execução de Agent.
"""
from __future__ import annotations

import os
import re
import sys
from http.server import ThreadingHTTPServer
from threading import Event, Lock, Thread

from app.lia.consent_monitor import WINDOW_NOTICE
from app.lia.env_contract import ContractError, emit_error
from app.lia.storage import resolve_root


class StudioAlreadyOpenError(Exception):
    """A pasta de dados já está em uso por outra instância."""


def _webview_control(control):
    if hasattr(control, "CoreWebView2"):
        return control
    for child in control.Controls:
        found = _webview_control(child)
        if found is not None:
            return found
    return None


def _bind_window(window, session, url):
    # CookieManager is available only after WebView2 has initialized. The first
    # document is inert. No bearer, URL ticket or JavaScript bridge is needed.
    session.bootstrapping = True

    def loaded():
        if not session.bootstrapping:
            return
        try:
            from System import Action
            from Microsoft.Web.WebView2.Core import CoreWebView2CookieSameSiteKind

            def install():
                form = window.native
                core = _webview_control(form).CoreWebView2
                if str(core.Source) != url:
                    raise RuntimeError("origem inesperada")
                manager = core.CookieManager
                token = session.issue(form.Handle.ToInt64())
                cookie = manager.CreateCookie(session.cookie_name, token, "127.0.0.1", "/api/")
                cookie.IsHttpOnly = True
                cookie.SameSite = CoreWebView2CookieSameSiteKind.Strict
                manager.AddOrUpdateCookie(cookie)

                def restrict_navigation(sender, event):
                    if not str(event.Uri).startswith(url):
                        event.Cancel = True

                core.NavigationStarting += restrict_navigation
                core.Settings.AreDefaultContextMenusEnabled = True
                session.bootstrapping = False
                core.Reload()

            window.native.Invoke(Action(install))
        except Exception:
            session.close()
            _show_error("Não foi possível proteger a sessão local da janela. Abra o Lia Studio novamente.")
            window.destroy()

    window.events.loaded += loaded


def _warn_consent(window, visible):
    """A janela do Studio continua despachando eventos. Só LiaClose aguarda."""
    from System import Action
    from System.Windows.Forms import Button, Form, FormStartPosition, Label

    proceed = Event()
    notice = None

    def show():
        nonlocal notice
        notice = Form()
        notice.Text = "Lia Studio"
        notice.StartPosition = FormStartPosition.CenterScreen
        notice.TopMost = True
        notice.ControlBox = False
        notice.FormClosed += lambda *_: proceed.set()
        notice.Width, notice.Height = 440, 175
        message = Label()
        message.Text = WINDOW_NOTICE
        message.SetBounds(16, 16, 390, 60)
        button = Button()
        button.Text = "Fechar assim mesmo"
        button.SetBounds(230, 82, 175, 34)
        button.Click += lambda *_: proceed.set()
        notice.Controls.Add(message)
        notice.Controls.Add(button)
        notice.Show()
        button.Focus()

    window.native.Invoke(Action(show))
    try:
        while not proceed.wait(.2):
            if visible() is False:
                break
    finally:
        window.native.Invoke(Action(lambda: notice.Close()))


def _guard_close(window, session):
    """Vete o primeiro fechamento enquanto a thread da janela ainda pode despachar eventos."""
    waiting = Lock()
    allowed = Event()

    def finish():
        try:
            session.close()
            if session.pending_window():
                _warn_consent(window, session.pending_window)
        finally:
            allowed.set()
            window.destroy()

    def defer():
        if allowed.is_set():
            return True
        if waiting.acquire(blocking=False):
            try:
                Thread(target=finish, name="LiaClose", daemon=True).start()
            except RuntimeError:
                allowed.set()
                return True
        return False  # pywebview conserva o formulário e seu HWND.

    session.defer_close = defer
    window.events.closing += session.begin_close
    window.events.closed += session.close


def run_window(webview, *, server_factory=ThreadingHTTPServer) -> None:
    """Abre a janela em loopback e fecha o servidor mesmo se a GUI falhar."""
    # Só inicializar Storage depois de validar a plataforma e a dependência GUI.
    from app import server
    from app.lia import runtime_owner
    from app.lia.desktop_session import DesktopSession
    from app.lia.storage import StorageError

    projects_dir = server.storage.projects_dir
    httpd = server_factory(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    httpd.desktop_session = DesktopSession(projects_dir)
    try:
        with runtime_owner.owned_runtime(projects_dir, httpd, "desktop") as owner:
            httpd.running_revision = server.local_server.source_revision(server.ROOT_DIR)
            owner.start_http()
            port = httpd.server_address[1]
            # Nunca incluir dados do Dev na URL ou abrir endereço público.
            webview.settings["ALLOW_FILE_URLS"] = False
            webview.settings["ALLOW_DOWNLOADS"] = False
            webview.settings["SHOW_DEFAULT_MENUS"] = False
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
            url = f"http://127.0.0.1:{port}/"
            window = webview.create_window("Lia Studio", url, width=1280, height=850,
                                           min_size=(760, 560), zoomable=True, text_select=True)
            if window is not None:
                _bind_window(window, httpd.desktop_session, url)
                _guard_close(window, httpd.desktop_session)
            # Forçar WebView2/Edge Chromium. Não selecionar MSHTML legado.
            webview.start(gui="edgechromium")
    except StorageError as exc:
        if str(exc) != "já existe um Studio ativo para este armazenamento":
            raise
        raise StudioAlreadyOpenError(
            "Já existe um Lia Studio aberto com esta pasta de dados. "
            "Use a janela aberta ou feche-a antes de tentar novamente.\n\n"
            f"Pasta de dados: {projects_dir}"
        ) from None
    finally:
        httpd.desktop_session.close()
        httpd.server_close()


def _show_error(message: str) -> None:
    """Erros devem ser visíveis também num .exe sem console, sem incluir secrets."""
    message = emit_error(message)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "Lia Studio — desktop", 0x10)


def webview2_available(registry=None) -> bool:
    """Pré-requisito do renderer Windows; não alterar registro nem instalar nada.

    Microsoft documenta `pv` nas chaves HKCU/HKLM para o Runtime Evergreen.
    Edge navegador, sozinho, não satisfaz esse pré-requisito.
    """
    if registry is None:
        import winreg as registry  # stdlib, somente Windows
    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, path in (
        (registry.HKEY_CURRENT_USER, "Software\\" + client),
        (registry.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + client),
        (registry.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + client),
    ):
        try:
            with registry.OpenKey(root, path) as key:
                version, _ = registry.QueryValueEx(key, "pv")
            if isinstance(version, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version):
                if any(int(part) for part in version.split(".")):
                    return True
        except OSError:  # chave não instalada ou sem acesso; buscar outra localização
            continue
    return False


def main() -> int:
    try:
        resolve_root()
    except ContractError as error:
        _show_error(str(error))
        return 1
    if sys.platform != "win32":
        _show_error("O launcher desktop deste incremento requer Windows e WebView2. Use python run.py em outros sistemas.")
        return 2
    if os.environ.get("HOST") not in (None, "", "127.0.0.1"):
        _show_error("O launcher desktop não aceita HOST externo. Remova a variável HOST para continuar.")
        return 2
    if not webview2_available():
        _show_error("Microsoft Edge WebView2 Runtime não encontrado. Instale-o manualmente "
                    "pela Microsoft antes de abrir o Lia Studio; não usaremos o renderer legado.")
        return 2
    try:
        import webview  # dependência opcional do desktop; Core/CLI não precisa dela
    except Exception:
        _show_error("pywebview indisponível. Instale as dependências opcionais e confira o WebView2 Runtime no Windows.")
        return 2
    try:
        run_window(webview)
    except StudioAlreadyOpenError as exc:
        _show_error(str(exc))
        return 1
    except Exception:
        # Mensagem genérica: exceções de GUI podem conter caminhos pessoais.
        _show_error("Não foi possível iniciar a janela desktop. Confira o WebView2 Runtime "
                    "e as dependências opcionais antes de tentar novamente.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
