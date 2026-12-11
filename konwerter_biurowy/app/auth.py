"""Logowanie, sesje, ochrona CSRF i blokada po nieudanych probach."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import BASE_DIR, Config
from . import winsec

COOKIE_NAME = "konwerter_sesja"
USERS_FILE = BASE_DIR / "dane_aplikacji" / "uzytkownicy.json"


class AuthError(Exception):
    pass


@dataclass
class Session:
    user: str
    csrf: str
    expires: float
    is_admin: bool
    groups: frozenset = frozenset()


# ---------- konta lokalne (tryb "local") ----------

def _hash_password(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024).hex()


def load_local_users(path: Path = USERS_FILE) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_local_user(login: str, password: str, path: Path = USERS_FILE) -> None:
    if len(password) < 10:
        raise ValueError("Hasło musi mieć co najmniej 10 znaków")
    users = load_local_users(path)
    salt = secrets.token_bytes(16)
    users[login.lower()] = {"salt": salt.hex(), "hash": _hash_password(password, salt)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(users, indent=2), encoding="utf-8")


def delete_local_user(login: str, path: Path = USERS_FILE) -> bool:
    users = load_local_users(path)
    if users.pop(login.lower(), None) is None:
        return False
    path.write_text(json.dumps(users, indent=2), encoding="utf-8")
    return True


def _check_local(login: str, password: str) -> str:
    users = load_local_users()
    rec = users.get(login.lower())
    # Liczymy hash zawsze, zeby czas odpowiedzi nie zdradzal, czy konto istnieje.
    salt = bytes.fromhex(rec["salt"]) if rec else b"0" * 16
    calc = _hash_password(password, salt)
    if not rec or not hmac.compare_digest(calc, rec["hash"]):
        raise AuthError("Nieprawidłowy login lub hasło")
    return login.lower()


# ---------- menedzer sesji ----------

class AuthManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._sessions: dict[str, Session] = {}
        self._failed: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _locked_out(self, key: str) -> bool:
        window = self.cfg.lockout_minutes * 60
        now = time.time()
        attempts = [t for t in self._failed.get(key, []) if now - t < window]
        self._failed[key] = attempts
        return len(attempts) >= self.cfg.max_failed_logins

    def authenticate(self, login: str, password: str, client_ip: str) -> tuple[str, set[str]]:
        login = (login or "").strip()
        keys = [f"u:{login.lower()}", f"ip:{client_ip}"]
        with self._lock:
            if any(self._locked_out(k) for k in keys):
                raise AuthError(f"Zbyt wiele nieudanych prób. Spróbuj ponownie za {self.cfg.lockout_minutes} min.")
        try:
            mode = self.cfg.auth_mode
            if mode == "windows":
                groups_to_check = [t.allowed_group for t in self.cfg.sql_targets if t.allowed_group]
                try:
                    user, groups = winsec.windows_logon(login, password, self.cfg.auth_domain,
                                                        self.cfg.allowed_group, groups_to_check)
                except winsec.WindowsAuthError as e:
                    raise AuthError(str(e)) from None
            elif mode == "local":
                if not login or not password:
                    raise AuthError("Podaj login i hasło")
                user, groups = _check_local(login, password), set()
            else:  # dev
                if not login:
                    raise AuthError("Podaj dowolny login (tryb testowy)")
                user = f"TEST\\{login}"
                groups = {t.allowed_group.lower() for t in self.cfg.sql_targets if t.allowed_group}
        except AuthError:
            with self._lock:
                for k in keys:
                    self._failed.setdefault(k, []).append(time.time())
            raise
        with self._lock:
            for k in keys:
                self._failed.pop(k, None)
        return user, groups

    def create_session(self, user: str, groups: set[str] | None = None) -> str:
        token = secrets.token_urlsafe(32)
        is_admin = user.lower() in self.cfg.admins or self.cfg.auth_mode == "dev"
        with self._lock:
            self._sessions[token] = Session(user, secrets.token_urlsafe(24),
                                            time.time() + self.cfg.session_minutes * 60, is_admin,
                                            frozenset(groups or ()))
        return token

    def get(self, token: str | None) -> Session | None:
        if not token:
            return None
        with self._lock:
            s = self._sessions.get(token)
            if s and s.expires < time.time():
                del self._sessions[token]
                return None
            return s

    def destroy(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(token, None)

    def purge_expired(self) -> None:
        now = time.time()
        with self._lock:
            for t in [t for t, s in self._sessions.items() if s.expires < now]:
                del self._sessions[t]
