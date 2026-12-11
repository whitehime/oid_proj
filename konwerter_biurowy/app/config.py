"""Wczytywanie konfiguracji z pliku config.toml (lub config.example.toml jako domyslne)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class SqlTarget:
    name: str
    server: str
    database: str
    schema: str = "dbo"
    driver: str = "ODBC Driver 17 for SQL Server"
    trusted: bool = True
    username: str = ""
    password_dpapi: str = ""
    encrypt: str = "yes"
    trust_server_certificate: str = "yes"
    allowed_group: str = ""


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8000
    ssl_certfile: str = ""
    ssl_keyfile: str = ""
    workers: int = 4

    auth_mode: str = "dev"
    auth_domain: str = ""
    allowed_group: str = ""
    admins: list[str] = field(default_factory=list)
    session_minutes: int = 480
    max_failed_logins: int = 5
    lockout_minutes: int = 10

    work_dir: Path = BASE_DIR / "dane_robocze"
    retention_minutes: int = 60
    max_upload_mb: int = 300
    max_files_per_job: int = 50
    max_active_jobs_per_user: int = 5

    log_dir: Path = BASE_DIR / "logi"
    log_filenames: bool = False

    libreoffice_path: str = ""
    sql_targets: list[SqlTarget] = field(default_factory=list)

    ocr_enabled: bool = True
    ocr_path: str = str(BASE_DIR / "ocr" / "tesseract" / "tesseract.exe")   # dolaczony do aplikacji, bez instalacji
    ocr_tessdata: Path = BASE_DIR / "ocr" / "tessdata"
    ocr_max_pages: int = 100

    @property
    def ocr_available(self) -> bool:
        """Odczyt skanow: lokalny program Tesseract + polski plik jezykowy z katalogu aplikacji."""
        return self.ocr_enabled and Path(self.ocr_path).is_file() and (self.ocr_tessdata / "pol.traineddata").is_file()

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def libreoffice_available(self) -> bool:
        return bool(self.libreoffice_path) and Path(self.libreoffice_path).is_file()


def _resolve(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else BASE_DIR / path


def load_config(path: str | os.PathLike | None = None) -> Config:
    if path is None:
        path = os.environ.get("KONWERTER_CONFIG") or (BASE_DIR / "config.toml")
    path = Path(path)
    if not path.exists():
        path = BASE_DIR / "config.example.toml"
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    s, a, fl, au, lo, oc = (raw.get(k, {}) for k in ("server", "auth", "files", "audit", "libreoffice", "ocr"))
    cfg = Config(
        host=s.get("host", "127.0.0.1"),
        port=int(s.get("port", 8000)),
        ssl_certfile=s.get("ssl_certfile", ""),
        ssl_keyfile=s.get("ssl_keyfile", ""),
        workers=max(1, int(s.get("workers", 4))),
        auth_mode=a.get("mode", "dev"),
        auth_domain=a.get("domain", ""),
        allowed_group=a.get("allowed_group", ""),
        admins=[x.lower() for x in a.get("admins", [])],
        session_minutes=int(a.get("session_minutes", 480)),
        max_failed_logins=int(a.get("max_failed_logins", 5)),
        lockout_minutes=int(a.get("lockout_minutes", 10)),
        work_dir=_resolve(fl.get("work_dir", "dane_robocze")),
        retention_minutes=int(fl.get("retention_minutes", 60)),
        max_upload_mb=int(fl.get("max_upload_mb", 300)),
        max_files_per_job=int(fl.get("max_files_per_job", 50)),
        max_active_jobs_per_user=int(fl.get("max_active_jobs_per_user", 5)),
        log_dir=_resolve(au.get("log_dir", "logi")),
        log_filenames=bool(au.get("log_filenames", False)),
        libreoffice_path=lo.get("path", ""),
        sql_targets=[SqlTarget(**t) for t in raw.get("sql_targets", [])],
        ocr_enabled=bool(oc.get("enabled", True)),
        ocr_path=str(_resolve(oc["path"])) if oc.get("path") else Config.ocr_path,
        ocr_tessdata=_resolve(oc.get("tessdata", "ocr/tessdata")),
        ocr_max_pages=int(oc.get("max_pages", 100)),
    )
    if cfg.auth_mode not in ("none", "windows", "local", "dev"):
        raise ValueError(f"Nieznany tryb logowania: {cfg.auth_mode}")
    if cfg.auth_mode == "dev" and cfg.host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Tryb logowania 'dev' (bez hasła) jest dozwolony tylko dla host = 127.0.0.1")
    names = [t.name for t in cfg.sql_targets]
    if len(names) != len(set(names)):
        raise ValueError("Nazwy w [[sql_targets]] muszą być unikalne")
    return cfg
