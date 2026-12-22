"""Confirmação local. A recuperação de credenciais exige sempre Windows Hello."""
from __future__ import annotations

import ctypes as C
import os
import struct
from contextlib import contextmanager
from ctypes import wintypes as W
from time import monotonic, sleep
from uuid import UUID

from .consent_monitor import ConsentRequest, Trace
from .storage import StorageError

_VERIFIER = "Windows.Security.Credentials.UI.UserConsentVerifier"
_INTEROP = UUID("39e050c3-4e74-441a-8dc0-b81104df949c").bytes_le
_VERIFICATION = UUID("fd596ffd-2318-558f-9dbe-d21df43764a5").bytes_le
_ASYNC_INFO = UUID("00000036-0000-0000-c000-000000000046").bytes_le
_PTR = C.c_void_p
_HRESULT = C.c_long
_SYSTEM32 = 0x00000800  # LOAD_LIBRARY_SEARCH_SYSTEM32


class HelloUnavailable(StorageError):
    """Ausência do dispositivo ou da configuração. Recusa nunca faz fallback."""


class SummaryTooLarge(StorageError):
    """A complete summary would not fit the current monitor."""


class ScrollableMessage(str):
    """Selecionado pelo servidor apenas para as operações com listas de caminhos."""

    def __new__(cls, message):
        # EDIT multilinha, incluindo CRLF e até seis caracteres por aspas escapada.
        if len(message.replace("\n", "\r\n").encode("utf-16-le")) > 60_000:
            raise SummaryTooLarge("Divida o escopo para conferir a operação no Windows.")
        return super().__new__(cls, message)


def _signature(dll, name, result, *args):
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


def _method(instance, slot, result, *args):
    # WinRT interfaces start with the six IUnknown/IInspectable slots.
    table = C.cast(instance, C.POINTER(C.POINTER(_PTR))).contents
    return C.WINFUNCTYPE(result, _PTR, *args)(table[slot])


def _check(result):
    if result < 0:
        raise StorageError("verificação local indisponível; confira a configuração do Windows Hello")


def _release(instance):
    if instance:
        _method(instance, 2, W.ULONG)(instance)


def require_current_file_owner(path):
    advapi = C.WinDLL("advapi32", use_last_error=True, winmode=_SYSTEM32)
    kernel = C.WinDLL("kernel32", use_last_error=True, winmode=_SYSTEM32)
    get_owner = _signature(advapi, "GetNamedSecurityInfoW", W.DWORD, W.LPCWSTR, W.DWORD, W.DWORD,
                           C.POINTER(_PTR), _PTR, _PTR, _PTR, C.POINTER(_PTR))
    open_token = _signature(advapi, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    token_info = _signature(advapi, "GetTokenInformation", W.BOOL, W.HANDLE, W.DWORD, _PTR, W.DWORD, C.POINTER(W.DWORD))
    equal_sid = _signature(advapi, "EqualSid", W.BOOL, _PTR, _PTR)
    process = _signature(kernel, "GetCurrentProcess", W.HANDLE)
    close_handle = _signature(kernel, "CloseHandle", W.BOOL, W.HANDLE)
    free = _signature(kernel, "LocalFree", _PTR, _PTR)
    file_owner, descriptor, token, needed = _PTR(), _PTR(), W.HANDLE(), W.DWORD()
    error = "a redefinição exige a conta Windows proprietária do verificador neste armazenamento"
    try:
        if get_owner(str(path), 1, 1, C.byref(file_owner), None, None, None, C.byref(descriptor)):
            raise StorageError(error)
        if not open_token(process(), 0x0008, C.byref(token)):
            raise StorageError(error)
        token_info(token, 1, None, 0, C.byref(needed))  # TokenUser size
        if not needed.value:
            raise StorageError(error)
        data = C.create_string_buffer(needed.value)
        if not token_info(token, 1, data, needed, C.byref(needed)):
            raise StorageError(error)
        # TOKEN_USER begins with SID_AND_ATTRIBUTES, whose first field is the SID pointer.
        user_sid = C.cast(data, C.POINTER(_PTR)).contents
        if not file_owner or not user_sid or not equal_sid(file_owner, user_sid):
            raise StorageError(error)
    finally:
        if token:
            close_handle(token)
        if descriptor:
            free(descriptor)


def _pending(deadline, cancel):
    if cancel is not None and cancel.is_set():
        raise StorageError("a confirmação foi cancelada")
    if monotonic() >= deadline:
        raise StorageError("a confirmação expirou")


def _verification_result(operation, deadline=None, cancel=None, owner_alive=None):
    limit = monotonic() + 120
    deadline = limit if deadline is None else min(limit, deadline)
    monitor = cancel if isinstance(cancel, ConsentRequest) else None
    trace = monitor.trace if monitor else Trace()
    info = _PTR()
    query = _method(operation, 0, _HRESULT, C.c_char_p, C.POINTER(_PTR))
    hr = query(operation, _ASYNC_INFO, C.byref(info))
    trace.log("consulta", hr=hr)
    if hr < 0:
        trace.log("estado_final")
        trace.log("close_omitido")
    _check(hr)
    status = C.c_int()
    get_status = None
    last = None

    def read_status():
        nonlocal last
        hr = get_status(info, C.byref(status))
        valid = hr >= 0 and status.value in (0, 1, 2, 3)
        if not valid:
            status.value = 0  # Um parâmetro de saída inválido não autoriza Close.
        sample = (hr, status.value if valid else None)
        if last != sample:
            trace.log("status", status=sample[1], hr=hr)
            last = sample
        return hr if valid else -1

    def cancel_operation():
        trace.log("cancel")
        hr = _method(info, 9, _HRESULT)(info)
        trace.log("cancel_retorno", hr=hr)

    try:
        get_status = _method(info, 7, _HRESULT, C.POINTER(C.c_int))
        while True:
            if owner_alive is not None and not owner_alive():
                trace.log("dona_ausente")
                raise StorageError("a janela de confirmação foi fechada")
            _pending(deadline, cancel)
            _check(read_status())
            if monitor:
                monitor.observe()
            if status.value != 0:  # Started
                break
            if cancel is None:
                sleep(.05)
            else:
                cancel.wait(.05)
        _pending(deadline, cancel)
        if status.value != 1:  # Completed
            raise StorageError("o Windows Hello não confirmou a redefinição")
        result = C.c_int()
        _check(_method(operation, 8, _HRESULT, C.POINTER(C.c_int))(operation, C.byref(result)))
        _pending(deadline, cancel)
        if result.value in (1, 2, 3):  # DeviceNotPresent, NotConfiguredForUser, DisabledByPolicy
            raise HelloUnavailable("Windows Hello indisponível para esta conta")
        if result.value != 0:  # UserConsentVerificationResult.Verified
            raise StorageError("o Windows Hello não confirmou a operação")
    finally:
        try:
            if status.value == 0:
                # Negue já. Cancel antes do desenho pode terminar a operação
                # deixando a janela tardia sem operação que possa retirá-la.
                if monitor:
                    monitor.set()
                start = monotonic()
                until = start + (4 if monitor else 1)
                if monitor and get_status is not None:
                    while not monitor.cancel_ready(start):
                        read_status()
                        if status.value != 0:  # Inclusive Completed, sem GetResults.
                            break
                        sleep(.05)
                retry_visible = monitor and not monitor.seen
                if status.value == 0:
                    cancel_operation()
                while status.value == 0 and get_status is not None and monotonic() < until:
                    hr = read_status()
                    if status.value != 0:
                        break
                    if monitor:
                        monitor.observe()
                        if retry_visible and monitor.visible and hr >= 0 and monitor.cancel_ready(start):
                            retry_visible = False
                            cancel_operation()
                    sleep(.05)
            trace.log("estado_final", status=last[1] if last else None)
            if status.value != 0:  # IAsyncInfo.Close exige estado terminal.
                if monitor:
                    monitor.terminal_at = monotonic()
                trace.log("close")
                hr = _method(info, 10, _HRESULT)(info)
                trace.log("close_retorno", hr=hr)
                _check(hr)
            else:
                trace.log("close_omitido")
        finally:
            _release(info)
        # Também acompanhe a ausência quando só a tarefa ou prévia foi
        # cancelada e não há fechamento da sessão observando o broker.
        if monitor and monitor.is_set() and monitor.terminal:
            while not monitor.settled(monitor.cancelled_at) and monotonic() < monitor.cancelled_at + 5.5:
                sleep(.05)


def _studio_window(user32, hwnd):
    pid = W.DWORD()
    _signature(user32, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))(hwnd, C.byref(pid))
    if (not hwnd or pid.value != os.getpid()
            or _signature(user32, "GetForegroundWindow", W.HWND)() != hwnd
            or not _signature(user32, "IsWindowVisible", W.BOOL, W.HWND)(hwnd)):
        raise StorageError("traga a janela do Lia Studio para a frente e tente novamente")


def _check_space(user32, hwnd, message):
    """Refuse oversized summaries before opening a non-scrolling native prompt."""
    class MonitorInfo(C.Structure):
        _fields_ = [("size", W.DWORD), ("bounds", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]

    monitor = _signature(user32, "MonitorFromWindow", W.HANDLE, W.HWND, W.DWORD)(hwnd, 0)
    info = MonitorInfo(C.sizeof(MonitorInfo))
    dpi = _signature(user32, "GetDpiForWindow", W.UINT, W.HWND)(hwnd)
    if not (monitor and dpi and _signature(user32, "GetMonitorInfoW", W.BOOL, W.HANDLE,
                                          C.POINTER(MonitorInfo))(monitor, C.byref(info))):
        raise StorageError("não foi possível conferir a área de exibição")
    width = (info.work.right - info.work.left) * 96 // dpi
    height = (info.work.bottom - info.work.top) * 96 // dpi
    columns = max(1, min(80, (width - 180) // 11))
    rows = sum(1 + max(0, len(line.encode("utf-16-le")) // 2 - 1) // columns for line in message.split("\n"))
    if width < 480 or 160 + rows * 22 > height:
        raise SummaryTooLarge("Reduza o escopo para conferir todos os campos no Windows.")


def _review_template():
    """DLGTEMPLATE em unidades de diálogo, com fonte do Windows e Não por padrão."""
    def wide(text):
        return (text + "\0").encode("utf-16-le")

    # WS_POPUP | WS_CAPTION | WS_SYSMENU | DS_CENTER | DS_SETFONT | DS_MODALFRAME
    data = bytearray(struct.pack("<IIHhhhhHH", 0x80C808C0, 0, 4, 0, 0, 300, 190, 0, 0))
    data += wide("Lia Studio — confirmar operação") + struct.pack("<H", 9) + wide("Segoe UI")

    def control(kind, number, style, x, y, width, height, label):
        data.extend(bytes(-len(data) % 4))  # DLGITEMTEMPLATE em múltiplo de DWORD
        data.extend(struct.pack("<IIhhhhHHH", 0x50000000 | style, 0, x, y, width, height,
                                number, 0xffff, kind))
        data.extend(wide(label) + b"\0\0")

    control(0x80, 2, 0x10001, 240, 168, 52, 15, "Não")  # IDCANCEL, BS_DEFPUSHBUTTON
    control(0x82, 101, 0, 8, 6, 284, 12, "Confira a operação e role para ler todos os dados.")
    # WS_BORDER | WS_VSCROLL | WS_TABSTOP | ES_READONLY | ES_AUTOVSCROLL | ES_MULTILINE
    control(0x81, 100, 0xA10844, 8, 20, 284, 142, "")
    control(0x80, 6, 0x10000, 182, 168, 52, 15, "Sim")
    return C.create_string_buffer(bytes(data))


def _review_dialog(user32, hwnd, message, deadline, cancel=None):
    proc = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    show = _signature(user32, "DialogBoxIndirectParamW", C.c_ssize_t, W.HINSTANCE, _PTR, W.HWND, proc, W.LPARAM)
    end = _signature(user32, "EndDialog", W.BOOL, W.HWND, C.c_ssize_t)
    put = _signature(user32, "SetDlgItemTextW", W.BOOL, W.HWND, C.c_int, W.LPCWSTR)
    get = _signature(user32, "GetDlgItemTextW", W.UINT, W.HWND, C.c_int, W.LPWSTR, C.c_int)
    timer = _signature(user32, "SetTimer", C.c_size_t, W.HWND, C.c_size_t, W.UINT, _PTR)
    text = message.replace("\n", "\r\n")
    buffer = C.create_unicode_buffer(len(text.encode("utf-16-le")) // 2 + 2)
    ready = False

    @proc
    def handle(dialog, event, command, param):
        nonlocal ready
        try:
            if event == 0x110:  # WM_INITDIALOG
                remaining = int((deadline - monotonic()) * 1000)
                ready = (remaining > 0 and put(dialog, 100, text)
                         and get(dialog, 100, buffer, len(buffer)) and buffer.value == text
                         and timer(dialog, 1, min(remaining, 100) if cancel is not None else remaining, None))
                if not ready:
                    end(dialog, 2)
                return 1
            if event in (0x111, 0x113):
                _pending(deadline, cancel)
            if event == 0x113:  # WM_TIMER
                if cancel is None:
                    end(dialog, 2)
                return 1
            if event == 0x111 and command == 6 and ready:
                end(dialog, 6)  # WM_COMMAND, IDYES
                return 1
            if event == 0x10 or event == 0x111 and command in (2, 6):  # fechar, Não
                end(dialog, 2)
                return 1
            return 0
        except Exception:
            end(dialog, 2)
            return 1

    if show(None, _review_template(), hwnd, handle, 0) != 6 or not ready:
        raise StorageError("operação recusada na janela do Studio")
    _pending(deadline, cancel)


@contextmanager
def _watch_summary(user32, hwnd, cancel):
    """O timer roda no loop modal da própria thread LiaConsent, após o Hello."""
    if cancel is None:
        yield
        return
    active = _signature(user32, "GetActiveWindow", W.HWND)
    owner = _signature(user32, "GetWindow", W.HWND, W.HWND, W.UINT)
    end = _signature(user32, "EndDialog", W.BOOL, W.HWND, C.c_ssize_t)
    timer = _signature(user32, "SetTimer", C.c_size_t, W.HWND, C.c_size_t, W.UINT, _PTR)
    kill = _signature(user32, "KillTimer", W.BOOL, W.HWND, C.c_size_t)

    @C.WINFUNCTYPE(None, W.HWND, W.UINT, C.c_size_t, W.DWORD)
    def check(*_):
        if cancel.is_set():
            dialog = active()
            if dialog and owner(dialog, 4) == hwnd:  # GW_OWNER
                end(dialog, 7)  # IDNO

    key = timer(None, 0, 100, check)
    if not key:
        raise StorageError("não foi possível acompanhar a confirmação")
    try:
        yield
    finally:
        kill(None, key)


def confirm_in_window(hwnd, message, deadline=None, cancel=None):
    """Only a visible, foreground window owned by this process can host a prompt."""
    user32 = C.WinDLL("user32", use_last_error=True, winmode=_SYSTEM32)
    _studio_window(user32, hwnd)
    limit = monotonic() + 90
    deadline = limit if deadline is None else min(limit, deadline)
    _pending(deadline, cancel)
    scrolling = isinstance(message, ScrollableMessage)
    if not scrolling:
        _check_space(user32, hwnd, message)
    # Hello may abbreviate long messages. Verify presence first, then always
    # require the complete Studio summary. A refusal never opens the modal.
    try:
        verify_at_desktop("Lia Studio — verificar presença para conferir a operação na janela.",
                          hwnd=hwnd, deadline=deadline, cancel=cancel)
    except HelloUnavailable:
        pass
    _pending(deadline, cancel)
    _studio_window(user32, hwnd)
    if scrolling:
        return _review_dialog(user32, hwnd, message, deadline, cancel)
    _check_space(user32, hwnd, message)
    dialog = _signature(user32, "MessageBoxTimeoutW", C.c_int, W.HWND, W.LPCWSTR, W.LPCWSTR,
                        W.UINT, W.WORD, W.DWORD)
    with _watch_summary(user32, hwnd, cancel):
        _pending(deadline, cancel)
        remaining = int((deadline - monotonic()) * 1000)
        # MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2. A timeout or error denies.
        if remaining <= 0 or dialog(hwnd, message, "Lia Studio — confirmar operação", 0x134, 0, remaining) != 6:
            raise StorageError("operação recusada na janela do Studio")
    _pending(deadline, cancel)


def verify_at_desktop(message, *, hwnd=None, deadline=None, cancel=None):
    limit = monotonic() + 120
    deadline = limit if deadline is None else min(limit, deadline)
    _pending(deadline, cancel)
    user32 = C.WinDLL("user32", use_last_error=True, winmode=_SYSTEM32)
    foreground = _signature(user32, "GetForegroundWindow", W.HWND)()
    visible = _signature(user32, "IsWindowVisible", W.BOOL, W.HWND)
    if not foreground or not visible(foreground) or hwnd is not None and hwnd != foreground:
        raise StorageError("abra um terminal visível na área de trabalho do proprietário")
    # O broker toma o foco. Acompanhe a identidade da janela, sem exigir foco.
    owner = _signature(user32, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))
    pid = W.DWORD()
    thread = owner(foreground, C.byref(pid))

    def owner_alive():
        current = W.DWORD()
        return (thread and owner(foreground, C.byref(current)) == thread and current.value == pid.value
                and (hwnd is None or current.value == os.getpid()))

    rt = C.WinDLL("combase", winmode=_SYSTEM32)
    initialize = _signature(rt, "RoInitialize", _HRESULT, C.c_int)
    uninitialize = _signature(rt, "RoUninitialize", None)
    create_string = _signature(rt, "WindowsCreateString", _HRESULT, W.LPCWSTR, W.UINT, C.POINTER(_PTR))
    delete_string = _signature(rt, "WindowsDeleteString", _HRESULT, _PTR)
    activate = _signature(rt, "RoGetActivationFactory", _HRESULT, _PTR, C.c_char_p, C.POINTER(_PTR))
    name, prompt, factory, operation = _PTR(), _PTR(), _PTR(), _PTR()
    _check(initialize(1))  # MTA allows waiting while Windows owns the verification UI.
    try:
        _check(create_string(_VERIFIER, len(_VERIFIER), C.byref(name)))
        _check(create_string(message, len(message.encode("utf-16-le")) // 2, C.byref(prompt)))
        activation = activate(name, _INTEROP, C.byref(factory))
        if activation & 0xffffffff in (0x80040154, 0x80004002):
            raise HelloUnavailable("Windows Hello indisponível neste sistema")
        _check(activation)
        request = _method(factory, 6, _HRESULT, W.HWND, _PTR, C.c_char_p, C.POINTER(_PTR))
        monitor = cancel if isinstance(cancel, ConsentRequest) else None
        if monitor:
            monitor.prepare(foreground)
        _pending(deadline, cancel)
        if not owner_alive():
            if monitor:
                monitor.trace.log("dona_ausente")
            raise StorageError("a janela de confirmação foi fechada")
        if monitor:
            monitor.requesting()
        hr = request(factory, foreground, prompt, _VERIFICATION, C.byref(operation))
        if monitor:
            monitor.created(hr)
        _check(hr)
        _verification_result(operation, deadline, cancel, owner_alive)
        _pending(deadline, cancel)
        if not owner_alive():
            if monitor:
                monitor.trace.log("dona_ausente")
            raise StorageError("a janela de confirmação foi fechada")
    finally:
        _release(operation)
        _release(factory)
        delete_string(prompt)
        delete_string(name)
        uninitialize()
