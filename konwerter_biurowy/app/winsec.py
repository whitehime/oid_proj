"""Funkcje bezpieczenstwa Windows wywolywane przez ctypes (bez dodatkowych bibliotek).

- sprawdzenie loginu/hasla Windows/AD przez LogonUserW (dokladnie jak przy logowaniu do komputera),
  bez odczytu czegokolwiek z AD i bez kont technicznych,
- sprawdzenie czlonkostwa w grupie (CheckTokenMembership),
- szyfrowanie hasel w konfiguracji przez DPAPI (CryptProtectData).
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

LOGON32_LOGON_NETWORK = 3
LOGON32_PROVIDER_DEFAULT = 0
TOKEN_USER_CLASS = 1
CRYPTPROTECT_UI_FORBIDDEN = 0x1
CRYPTPROTECT_LOCAL_MACHINE = 0x4


class WindowsAuthError(Exception):
    pass


if IS_WINDOWS:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

    advapi32.LogonUserW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.LogonUserW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.LookupAccountSidW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    advapi32.LookupAccountNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                                            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    advapi32.CheckTokenMembership.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)]

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
                                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
                                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]


def _split_login(login: str, default_domain: str) -> tuple[str, str | None]:
    login = login.strip()
    if "\\" in login:
        domain, user = login.split("\\", 1)
        return user, domain
    if "@" in login:
        return login, None  # UPN, domena wynika z nazwy
    return login, (default_domain or None)


def _token_account_name(token) -> str:
    size = wintypes.DWORD(0)
    advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value)
    if not advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, buf, size, ctypes.byref(size)):
        raise WindowsAuthError("Nie można odczytać tożsamości użytkownika")
    sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
    name = ctypes.create_unicode_buffer(256)
    dom = ctypes.create_unicode_buffer(256)
    n1, n2, use = wintypes.DWORD(256), wintypes.DWORD(256), ctypes.c_int()
    if not advapi32.LookupAccountSidW(None, sid, name, ctypes.byref(n1), dom, ctypes.byref(n2), ctypes.byref(use)):
        raise WindowsAuthError("Nie można ustalić nazwy konta")
    return f"{dom.value}\\{name.value}"


def _token_in_group(token, group: str) -> bool:
    sid_size, dom_size, use = wintypes.DWORD(0), wintypes.DWORD(0), ctypes.c_int()
    advapi32.LookupAccountNameW(None, group, None, ctypes.byref(sid_size), None, ctypes.byref(dom_size),
                                ctypes.byref(use))
    if sid_size.value == 0:
        raise WindowsAuthError(f"Nie znaleziono grupy: {group}")
    sid = ctypes.create_string_buffer(sid_size.value)
    dom = ctypes.create_unicode_buffer(dom_size.value)
    if not advapi32.LookupAccountNameW(None, group, sid, ctypes.byref(sid_size), dom, ctypes.byref(dom_size),
                                       ctypes.byref(use)):
        raise WindowsAuthError(f"Nie znaleziono grupy: {group}")
    is_member = wintypes.BOOL(False)
    if not advapi32.CheckTokenMembership(token, sid, ctypes.byref(is_member)):
        raise WindowsAuthError("Nie można sprawdzić członkostwa w grupie")
    return bool(is_member.value)


def windows_logon(login: str, password: str, default_domain: str = "", required_group: str = "",
                  check_groups: list[str] | None = None) -> tuple[str, set[str]]:
    """Sprawdza login i haslo w Windows/AD. Zwraca (DOMENA\\uzytkownik, grupy z check_groups, do ktorych nalezy).

    Haslo jest uzyte tylko do tego jednego wywolania i nigdzie nie jest zapisywane.
    """
    if not IS_WINDOWS:
        raise WindowsAuthError("Logowanie Windows działa tylko na serwerze Windows")
    if not login or not password:
        raise WindowsAuthError("Podaj login i hasło")
    user, domain = _split_login(login, default_domain)
    token = wintypes.HANDLE()
    ok = advapi32.LogonUserW(user, domain, password, LOGON32_LOGON_NETWORK, LOGON32_PROVIDER_DEFAULT,
                             ctypes.byref(token))
    if not ok:
        raise WindowsAuthError("Nieprawidłowy login lub hasło")
    try:
        account = _token_account_name(token)
        if required_group and not _token_in_group(token, required_group):
            raise WindowsAuthError("Brak uprawnień do aplikacji (konto nie należy do wymaganej grupy)")
        member_of = set()
        for g in check_groups or []:
            try:
                if _token_in_group(token, g):
                    member_of.add(g.lower())
            except WindowsAuthError:
                pass
        return account, member_of
    finally:
        kernel32.CloseHandle(token)


def _blob(data: bytes) -> "DATA_BLOB":
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def dpapi_encrypt(secret: str, machine_scope: bool = True) -> str:
    if not IS_WINDOWS:
        raise RuntimeError("DPAPI dostępne tylko w Windows")
    out = DATA_BLOB()
    flags = CRYPTPROTECT_UI_FORBIDDEN | (CRYPTPROTECT_LOCAL_MACHINE if machine_scope else 0)
    if not crypt32.CryptProtectData(ctypes.byref(_blob(secret.encode("utf-8"))), "konwerter", None, None, None,
                                    flags, ctypes.byref(out)):
        raise RuntimeError("Szyfrowanie DPAPI nie powiodło się")
    try:
        return base64.b64encode(ctypes.string_at(out.pbData, out.cbData)).decode("ascii")
    finally:
        kernel32.LocalFree(out.pbData)


def dpapi_decrypt(encoded: str) -> str:
    if not IS_WINDOWS:
        raise RuntimeError("DPAPI dostępne tylko w Windows")
    out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(_blob(base64.b64decode(encoded))), None, None, None, None,
                                      CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise RuntimeError("Nie można odszyfrować hasła (inne konto lub inny komputer?)")
    try:
        return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(out.pbData)
