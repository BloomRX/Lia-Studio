"""Confirmação local. A recuperação de credenciais exige sempre Windows Hello."""
from __future__ import annotations

import ctypes as C
import os
from ctypes import wintypes as W
from time import monotonic, sleep
from uuid import UUID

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


def _verification_result(operation):
    info = _PTR()
    query = _method(operation, 0, _HRESULT, C.c_char_p, C.POINTER(_PTR))
    _check(query(operation, _ASYNC_INFO, C.byref(info)))
    status = C.c_int()
    deadline = monotonic() + 120
    try:
        get_status = _method(info, 7, _HRESULT, C.POINTER(C.c_int))
        while True:
            _check(get_status(info, C.byref(status)))
            if status.value != 0:  # Started
                break
            if monotonic() >= deadline:
                raise StorageError("a confirmação pelo Windows Hello expirou")
            sleep(.05)
        if status.value != 1:  # Completed
            raise StorageError("o Windows Hello não confirmou a redefinição")
        result = C.c_int()
        _check(_method(operation, 8, _HRESULT, C.POINTER(C.c_int))(operation, C.byref(result)))
        if result.value in (1, 2):  # DeviceNotPresent, NotConfiguredForUser
            raise HelloUnavailable("Windows Hello indisponível para esta conta")
        if result.value != 0:  # UserConsentVerificationResult.Verified
            raise StorageError("o Windows Hello não confirmou a operação")
    finally:
        if status.value == 0:
            _method(info, 9, _HRESULT)(info)  # Cancel pending operation.
        _release(info)


def _studio_window(user32, hwnd):
    pid = W.DWORD()
    _signature(user32, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))(hwnd, C.byref(pid))
    if (not hwnd or pid.value != os.getpid()
            or _signature(user32, "GetForegroundWindow", W.HWND)() != hwnd
            or not _signature(user32, "IsWindowVisible", W.BOOL, W.HWND)(hwnd)):
        raise StorageError("traga a janela do Lia Studio para a frente e tente novamente")


def confirm_in_window(hwnd, message):
    """Only a visible, foreground window owned by this process can host a prompt."""
    user32 = C.WinDLL("user32", use_last_error=True, winmode=_SYSTEM32)
    _studio_window(user32, hwnd)
    try:
        verify_at_desktop(message, hwnd=hwnd)
    except HelloUnavailable:
        _studio_window(user32, hwnd)
        dialog = _signature(user32, "MessageBoxW", C.c_int, W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT)
        # MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2. Closing or an error denies.
        if dialog(hwnd, message, "Lia Studio — confirmar operação", 0x134) != 6:
            raise StorageError("operação recusada na janela do Studio")


def verify_at_desktop(message, *, hwnd=None):
    user32 = C.WinDLL("user32", use_last_error=True, winmode=_SYSTEM32)
    foreground = _signature(user32, "GetForegroundWindow", W.HWND)()
    visible = _signature(user32, "IsWindowVisible", W.BOOL, W.HWND)
    if not foreground or not visible(foreground) or hwnd is not None and hwnd != foreground:
        raise StorageError("abra um terminal visível na área de trabalho do proprietário")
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
        _check(request(factory, foreground, prompt, _VERIFICATION, C.byref(operation)))
        _verification_result(operation)
    finally:
        _release(operation)
        _release(factory)
        delete_string(prompt)
        delete_string(name)
        uninitialize()
