"""Zadania przetwarzania: izolacja plikow uzytkownikow, kolejka, automatyczne usuwanie.

Zasady bezpieczenstwa:
- kazde zadanie ma wlasny katalog o losowej, nieodgadywalnej nazwie (256 bitow losowosci),
- zadanie jest przypisane do zalogowanego uzytkownika; inny uzytkownik dostaje 404 (nawet nie wie, ze istnieje),
- pliki wejsciowe sa usuwane zaraz po przetworzeniu, wynikowe po czasie retencji lub na zadanie,
- po restarcie aplikacji katalog roboczy jest czyszczony w calosci.
"""
from __future__ import annotations

import logging
import re
import secrets
import shutil
from contextlib import contextmanager
import threading
import time
import traceback
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import audit
from .config import Config

log = logging.getLogger("konwerter")


class UserError(Exception):
    """Blad, ktorego tresc mozna bezpiecznie pokazac uzytkownikowi."""


class Cancelled(Exception):
    pass


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_filename(name: str, default: str = "plik") -> str:
    """Bezpieczna nazwa pliku: bez sciezek, znakow sterujacych i zastrzezonych nazw Windows."""
    name = unicodedata.normalize("NFC", name or "")
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    if not name:
        name = default
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.upper() in _RESERVED:
        stem = "_" + stem
    stem = stem[:120]
    ext = ext[:10]
    return f"{stem}.{ext}" if ext else stem


@dataclass
class InputFile:
    name: str      # oryginalna (oczyszczona) nazwa
    path: Path

    @property
    def ext(self) -> str:
        return self.path.suffix.lower()

    @property
    def stem(self) -> str:
        return Path(self.name).stem


@dataclass
class Output:
    name: str
    path: Path
    size: int


@dataclass
class Job:
    id: str
    owner: str
    tool_id: str
    tool_name: str
    dir: Path
    created: float = field(default_factory=time.time)
    status: str = "oczekuje"   # oczekuje | przetwarzanie | gotowe | blad | anulowane
    progress: int = 0
    message: str = "W kolejce..."
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    previews: list[dict] = field(default_factory=list)
    outputs: list[Output] = field(default_factory=list)
    error: str = ""
    cancel_requested: bool = False
    finished: float | None = None
    editable: bool = False       # po OCR: mozna poprawic odczyt w oknie poprawiania
    corrected: int = 0           # ile razy zapisano poprawki
    options: dict = field(default_factory=dict, repr=False)
    handler: Any = field(default=None, repr=False)

    @property
    def active(self) -> bool:
        return self.status in ("oczekuje", "przetwarzanie")

    def to_dict(self) -> dict:
        return {
            "id": self.id, "narzedzie": self.tool_name, "status": self.status, "postep": self.progress,
            "komunikat": self.message, "ostrzezenia": self.warnings, "informacje": self.infos,
            "podglady": self.previews, "blad": self.error,
            "utworzono": time.strftime("%Y-%m-%d %H:%M", time.localtime(self.created)),
            "wyniki": [{"nr": i, "nazwa": o.name, "rozmiar": o.size} for i, o in enumerate(self.outputs)],
            "poprawki": self.editable and self.status == "gotowe", "poprawiono": self.corrected,
        }


class JobContext:
    """To, co dostaje funkcja narzedzia: pliki, opcje i metody raportowania."""

    def __init__(self, job: Job, inputs: list[InputFile], options: dict, cfg: Config, user: str):
        self.job = job
        self.inputs = inputs
        self.options = options
        self.cfg = cfg
        self.user = user
        self.out_dir = job.dir / "wynik"
        self.tmp_dir = job.dir / "tmp"
        self.out_dir.mkdir(exist_ok=True)
        self.tmp_dir.mkdir(exist_ok=True)
        self._used_names: set[str] = set()

    def check_cancel(self) -> None:
        if self.job.cancel_requested:
            raise Cancelled()

    def progress(self, pct: float, msg: str | None = None) -> None:
        self.check_cancel()
        self.job.progress = max(0, min(99, int(pct)))
        if msg:
            self.job.message = msg

    def warn(self, msg: str) -> None:
        if len(self.job.warnings) < 200:
            self.job.warnings.append(msg)

    def warn_many(self, msgs: list[str]) -> None:
        for m in msgs:
            self.warn(m)

    def info(self, msg: str) -> None:
        self.job.infos.append(msg)

    def preview(self, title: str, columns: list[str], rows: list[list[Any]]) -> None:
        from .converters.tables import is_uncertain
        self.job.previews.append({"tytul": title, "kolumny": [str(c) for c in columns],
                                  "niepewne": [[i, j] for i, r in enumerate(rows[:8])
                                               for j, v in enumerate(r) if is_uncertain(v)],
                                  "wiersze": [[preview_cell(v) for v in r] for r in rows[:8]]})

    def output_path(self, name: str) -> Path:
        """Zwraca sciezke na plik wynikowy o unikalnej, bezpiecznej nazwie."""
        name = safe_filename(name)
        stem, ext = Path(name).stem, Path(name).suffix
        candidate, n = name, 1
        while candidate.lower() in self._used_names:
            n += 1
            candidate = f"{stem} ({n}){ext}"
        self._used_names.add(candidate.lower())
        return self.out_dir / candidate

    def add_output(self, path: Path) -> None:
        self.job.outputs.append(Output(path.name, path, path.stat().st_size))


Handler = Callable[[JobContext], None]


def preview_cell(v: Any, limit: int = 120) -> str:
    """Wartość do wyświetlenia w podglądzie (tekst, przycięty)."""
    if isinstance(v, bool):
        return "tak" if v else "nie"
    if isinstance(v, (bytes, bytearray)):
        return f"[dane binarne, {len(v)} B]"
    s = "" if v is None else str(v)
    return s if len(s) <= limit else s[:limit - 3] + "..."


class JobManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.root = cfg.work_dir
        self._jobs: dict[str, Job] = {}
        self._preview_slots = threading.BoundedSemaphore(max(2, cfg.workers))
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=cfg.workers, thread_name_prefix="zadanie")
        self._stop = threading.Event()
        self._wipe_work_dir()
        self._cleaner = threading.Thread(target=self._cleanup_loop, daemon=True, name="sprzatanie")
        self._cleaner.start()

    # --- katalog roboczy ---
    def _wipe_work_dir(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for p in self.root.iterdir():
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        (self.root / "_upload_tmp").mkdir(exist_ok=True)

    @property
    def upload_tmp(self) -> Path:
        return self.root / "_upload_tmp"

    # --- zadania ---
    def create(self, owner: str, tool_id: str, tool_name: str) -> Job:
        with self._lock:
            active = sum(1 for j in self._jobs.values() if j.owner == owner and j.active)
            if active >= self.cfg.max_active_jobs_per_user:
                raise UserError(f"Masz już {active} zadań w toku. Poczekaj na ich zakończenie.")
            job_id = secrets.token_urlsafe(32)
            d = self.root / job_id
            (d / "wejscie").mkdir(parents=True)
            job = Job(job_id, owner, tool_id, tool_name, d)
            self._jobs[job_id] = job
        return job

    @contextmanager
    def scratch(self, owner: str, tool_id: str, tool_name: str):
        """Tymczasowe, niezarejestrowane zadanie (np. podgląd pliku). Katalog znika zawsze po użyciu."""
        if not self._preview_slots.acquire(timeout=30):
            raise UserError("Serwer jest teraz zajęty. Spróbuj podglądu za chwilę.")
        d = self.root / "_podglad" / secrets.token_urlsafe(32)
        try:
            (d / "wejscie").mkdir(parents=True)
            yield Job(d.name, owner, tool_id, tool_name, d)
        finally:
            shutil.rmtree(d, ignore_errors=True)
            self._preview_slots.release()

    def get(self, job_id: str, owner: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or job.owner != owner:
            return None
        return job

    def list_for(self, owner: str) -> list[Job]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.owner == owner]
        return sorted(jobs, key=lambda j: j.created, reverse=True)

    def submit(self, job: Job, handler: Handler, inputs: list[InputFile], options: dict) -> None:
        job.handler, job.options = handler, options
        self._pool.submit(self._run, job, handler, inputs, options)

    def redo(self, job: Job, groups: Any, note: str) -> None:
        """Pliki wynikowe na nowo - z poprawionych danych, tym samym narzedziem i z tymi samymi ustawieniami."""
        with self._lock:
            if job.active:
                raise UserError("Zadanie jest jeszcze w toku.")
            for o in job.outputs:
                o.path.unlink(missing_ok=True)
            job.outputs, job.warnings, job.infos, job.previews = [], [], [], []
            job.status, job.progress, job.message, job.error = "oczekuje", 0, "W kolejce...", ""
            job.cancel_requested, job.finished = False, None
            job.corrected += 1
        options = {**job.options, "_poprawione": groups, "_poprawki_info": note}
        self._pool.submit(self._run, job, job.handler, [], options)

    def _run(self, job: Job, handler: Handler, inputs: list[InputFile], options: dict) -> None:
        if job.cancel_requested:
            job.status, job.message = "anulowane", "Anulowano"
            return
        job.status, job.message = "przetwarzanie", "Przetwarzanie..."
        t0 = time.time()
        ctx = JobContext(job, inputs, options, self.cfg, job.owner)
        try:
            handler(ctx)
            if not job.outputs and not job.infos:
                raise UserError("Nie powstał żaden plik wynikowy.")
            if len(job.outputs) > 1:
                self._zip_all(ctx)
            job.status, job.progress = "gotowe", 100
            job.message = "Gotowe"
            result = "ok"
        except Cancelled:
            job.status, job.message = "anulowane", "Anulowano"
            result = "anulowano"
        except UserError as e:
            job.status, job.error, job.message = "blad", str(e), "Błąd"
            result = "blad"
        except Exception as e:  # noqa: BLE001
            # Do logu serwera trafia tylko typ bledu i miejsce, bez danych z plikow.
            tb = traceback.extract_tb(e.__traceback__)
            where = f"{tb[-1].filename}:{tb[-1].lineno}" if tb else "?"
            log.error("Błąd zadania %s: %s w %s", job.tool_id, type(e).__name__, where)
            job.status, job.message = "blad", "Błąd"
            job.error = ("Nie udało się przetworzyć pliku. Sprawdź, czy plik jest poprawny i nie jest "
                         f"uszkodzony. (szczegóły techniczne: {type(e).__name__})")
            result = "blad"
        finally:
            job.finished = time.time()
            # Pliki wejsciowe i tymczasowe usuwamy od razu.
            shutil.rmtree(job.dir / "wejscie", ignore_errors=True)
            shutil.rmtree(job.dir / "tmp", ignore_errors=True)
        if job.status != "gotowe":
            job.editable = False
        audit.log("zadanie_zakonczone", job.owner, zadanie=job.id[:8], narzedzie=job.tool_id, wynik=result,
                  czas_s=round(time.time() - t0, 1), plikow_wynikowych=len(job.outputs),
                  ostrzezen=len(job.warnings))

    def _zip_all(self, ctx: JobContext) -> None:
        job = ctx.job
        zpath = ctx.output_path("wszystkie_pliki.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for o in job.outputs:
                z.write(o.path, o.name)
        job.outputs.append(Output(zpath.name, zpath, zpath.stat().st_size))

    def cancel(self, job: Job) -> None:
        job.cancel_requested = True
        if job.status == "oczekuje":
            job.status, job.message = "anulowane", "Anulowano"

    def delete(self, job: Job) -> None:
        job.cancel_requested = True
        with self._lock:
            self._jobs.pop(job.id, None)
        shutil.rmtree(job.dir, ignore_errors=True)

    # --- sprzatanie ---
    def _cleanup_loop(self) -> None:
        while not self._stop.wait(30):
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                log.exception("Błąd sprzatania")

    def cleanup(self) -> None:
        limit = self.cfg.retention_minutes * 60
        now = time.time()
        with self._lock:
            old = [j for j in self._jobs.values()
                   if not j.active and now - (j.finished or j.created) > limit]
            # zadania wiszace bardzo dlugo (np. 6x retencja) tez usuwamy
            old += [j for j in self._jobs.values() if j.active and now - j.created > 6 * limit]
        for j in old:
            self.delete(j)
            audit.log("pliki_usuniete_automatycznie", j.owner, zadanie=j.id[:8])
        # porzucone pliki tymczasowe uploadu
        for p in self.upload_tmp.iterdir():
            try:
                if now - p.stat().st_mtime > 3600:
                    p.unlink()
            except OSError:
                pass

    def shutdown(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
