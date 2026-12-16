"""Konwerter biurowy - aplikacja WWW dzialajaca wylacznie w sieci wewnetrznej.

Zadne dane nie sa wysylane poza serwer: brak zewnetrznych API, CDN, czcionek, analityki.
"""
from __future__ import annotations

import logging
import secrets
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import audit, corrections
from .auth import COOKIE_NAME, AuthError, AuthManager, Session
from .config import load_config
from .jobs import InputFile, JobContext, JobManager, UserError, safe_filename
from .tools import SOURCE_EXT, allowed_targets, build_tools, preview_files, validate_options

APP_DIR = Path(__file__).resolve().parent
log = logging.getLogger("konwerter")

cfg = load_config()
audit.setup(cfg.log_dir)
auth = AuthManager(cfg)
jobs = JobManager(cfg)
TOOLS = build_tools(cfg)
TOOLS_BY_ID = {t.id: t for t in TOOLS}
# Pliki tymczasowe uploadu (przed przypisaniem do zadania) tez zostaja w katalogu roboczym aplikacji.
tempfile.tempdir = str(jobs.upload_tmp)


@asynccontextmanager
async def lifespan(_app):
    audit.log("start_aplikacji", None, tryb_logowania=cfg.auth_mode)
    yield
    jobs.shutdown()


app = FastAPI(title="Konwerter biurowy", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


# ---------------- zabezpieczenia HTTP ----------------

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                               "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",  # "no-referrer" powoduje Origin: null przy formularzach
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    new_token = None
    if cfg.auth_mode == "none" and not request.url.path.startswith("/static"):
        # Tryb bez logowania: kazda przegladarka dostaje wlasna, losowa sesje (osobne pliki).
        if auth.get(request.cookies.get(COOKIE_NAME)) is None:
            auth.purge_expired()
            new_token = auth.create_session(f"anonim-{secrets.token_hex(5)}")
            request.state.session_token = new_token
            audit.log("nowa_sesja", auth.get(new_token).user,
                      ip=request.client.host if request.client else "?")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # Ochrona CSRF: zadanie musi pochodzic z tej samej strony.
        origin = request.headers.get("origin") or request.headers.get("referer")
        host = request.headers.get("host", "")
        if not origin or urlparse(origin).netloc != host:
            return JSONResponse({"blad": "Odrzucono żądanie z innej strony."}, status_code=403)
        cl = request.headers.get("content-length")
        limit = cfg.max_upload_bytes + 1024 * 1024
        if cl is None and request.url.path.startswith("/api/"):
            return JSONResponse({"blad": "Brak długości żądania."}, status_code=411)
        if cl is not None and (not cl.isdigit() or int(cl) > limit):
            return JSONResponse({"blad": f"Pliki są za duże (maks. {cfg.max_upload_mb} MB razem)."},
                                status_code=413)
    response: Response = await call_next(request)
    if new_token:
        _set_session_cookie(response, new_token)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if cfg.ssl_certfile:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    # pliki statyczne: przegladarka zawsze sprawdza, czy jest nowsza wersja (po aktualizacji aplikacji)
    response.headers["Cache-Control"] = "no-cache" if request.url.path.startswith("/static") else "no-store"
    return response


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="strict", secure=bool(cfg.ssl_certfile),
                        max_age=cfg.session_minutes * 60, path="/")


def current(request: Request) -> Session | None:
    token = getattr(request.state, "session_token", None) or request.cookies.get(COOKIE_NAME)
    return auth.get(token)


def require(request: Request) -> Session:
    s = current(request)
    if s is None:
        raise HTTPException(401, "Sesja wygasła - zaloguj się ponownie.")
    return s


def require_csrf(request: Request, s: Session) -> None:
    import hmac
    if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), s.csrf):
        raise HTTPException(403, "Nieprawidłowy token formularza - odśwież stronę.")


@app.exception_handler(HTTPException)
async def http_exc(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"blad": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 401:
        return RedirectResponse("/" if cfg.auth_mode == "none" else "/logowanie", status_code=303)
    return HTMLResponse(f"<h1>{exc.status_code}</h1>", status_code=exc.status_code)


# ---------------- logowanie ----------------

@app.get("/logowanie", response_class=HTMLResponse)
async def login_page(request: Request):
    if cfg.auth_mode == "none":
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"mode": cfg.auth_mode, "error": None})


@app.post("/logowanie")
async def login(request: Request):
    if cfg.auth_mode == "none":
        return RedirectResponse("/", status_code=303)
    form = await request.form(max_files=0, max_fields=5)
    login_ = str(form.get("login", ""))[:200]
    password = str(form.get("haslo", ""))[:500]
    ip = request.client.host if request.client else "?"
    try:
        user, groups = await run_in_threadpool(auth.authenticate, login_, password, ip)
    except AuthError as e:
        audit.log("logowanie_nieudane", login_[:100], ip=ip)
        return templates.TemplateResponse(request, "login.html", {"mode": cfg.auth_mode, "error": str(e)},
                                          status_code=401)
    token = auth.create_session(user, groups)
    audit.log("logowanie", user, ip=ip)
    resp = RedirectResponse("/", status_code=303)
    _set_session_cookie(resp, token)
    return resp


@app.post("/wyloguj")
async def logout(request: Request):
    s = current(request)
    if s:
        if cfg.auth_mode == "none":
            # Bez logowania "zakonczenie" = usuniecie wszystkich plikow tej przegladarki (wspolne komputery).
            for j in jobs.list_for(s.user):
                jobs.delete(j)
        audit.log("koniec_sesji", s.user)
    auth.destroy(request.cookies.get(COOKIE_NAME))
    resp = RedirectResponse("/" if cfg.auth_mode == "none" else "/logowanie", status_code=303)
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


# ---------------- strony ----------------

def _groups():
    out: dict[str, list] = {}
    for t in TOOLS:
        if not t.featured:
            out.setdefault(t.group, []).append(t)
    return out


def _ctx(s, **extra):
    base = {"s": s, "groups": _groups(), "featured": [t for t in TOOLS if t.featured],
            "retention": cfg.retention_minutes, "anon": cfg.auth_mode == "none"}
    base.update(extra)
    return base


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    s = require(request)
    return templates.TemplateResponse(request, "home.html", _ctx(s, page="start"))


@app.get("/moje-pliki", response_class=HTMLResponse)
async def my_files(request: Request):
    s = require(request)
    return templates.TemplateResponse(request, "index.html", _ctx(s, page="moje", lo=cfg.libreoffice_available))


@app.get("/narzedzie/{tool_id}", response_class=HTMLResponse)
async def tool_page(request: Request, tool_id: str):
    s = require(request)
    tool = TOOLS_BY_ID.get(tool_id)
    if tool is None:
        raise HTTPException(404)
    targets = allowed_targets(cfg, s.groups, cfg.auth_mode == "dev")
    options = []
    for o in tool.options:
        if o.name == "sql_target":
            if not targets:
                continue
            o = type(o)(**{**o.__dict__, "choices": {t: t for t in targets}, "default": targets[0]})
        if o.name == "format" and not targets and "sqlserver" in o.choices:
            o = type(o)(**{**o.__dict__, "choices": {k: v for k, v in o.choices.items() if k != "sqlserver"}})
        options.append(o)
    fmt = next((o for o in options if o.name == "format"), None)
    return templates.TemplateResponse(request, "tool.html", _ctx(
        s, tool=tool, options=options, max_mb=cfg.max_upload_mb, max_files=cfg.max_files_per_job,
        src_options=[o for o in options if o.section == "zrodlo"],
        format_opt=fmt,
        main_opts=[o for o in options if o.section == "glowne" or (o.section == "wynik" and fmt is None)],
        fmt_opts=[o for o in options if o.section == "wynik" and fmt is not None and o is not fmt],
        source_ext=SOURCE_EXT))


@app.get("/dziennik", response_class=HTMLResponse)
async def audit_page(request: Request):
    s = require(request)
    if not s.is_admin:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "audit.html", _ctx(s, rows=audit.read_recent(cfg.log_dir)))


# ---------------- API zadan ----------------

def _store_upload(up: UploadFile, dest_dir: Path, used: set[str]) -> InputFile:
    name = safe_filename(up.filename or "plik")
    stem, ext = Path(name).stem, Path(name).suffix
    candidate, n = name, 1
    while candidate.lower() in used:
        n += 1
        candidate = f"{stem}_{n}{ext}"
    used.add(candidate.lower())
    path = dest_dir / candidate
    up.file.seek(0)
    with open(path, "wb") as f:
        shutil.copyfileobj(up.file, f, 1024 * 1024)
    return InputFile(candidate, path)


@app.post("/api/zadania")
async def create_job(request: Request):
    s = require(request)
    require_csrf(request, s)
    form = await request.form(max_files=cfg.max_files_per_job, max_fields=60, max_part_size=64 * 1024)
    try:
        tool = TOOLS_BY_ID.get(str(form.get("narzedzie", "")))
        if tool is None:
            raise UserError("Nieznane narzędzie.")
        uploads = [u for u in form.getlist("pliki") if isinstance(u, UploadFile) and u.filename]
        if not uploads:
            raise UserError("Nie wybrano plików.")
        if len(uploads) > cfg.max_files_per_job:
            raise UserError(f"Za dużo plików (maks. {cfg.max_files_per_job}).")
        for u in uploads:
            ext = Path(u.filename).suffix.lower()
            if ext not in tool.accept:
                raise UserError(f"Plik '{safe_filename(u.filename)}' ma nieobsługiwany typ. "
                                f"Dozwolone: {', '.join(tool.accept)}")
            if u.size == 0:
                raise UserError(f"Plik '{safe_filename(u.filename)}' jest pusty.")
        raw_opts = {k: str(v) for k, v in form.multi_items() if isinstance(v, str)}
        options = validate_options(tool, raw_opts, cfg, s.groups, cfg.auth_mode == "dev")
        job = jobs.create(s.user, tool.id, tool.name)
        used: set[str] = set()
        inputs = [await run_in_threadpool(_store_upload, u, job.dir / "wejscie", used) for u in uploads]
    except UserError as e:
        return JSONResponse({"blad": str(e)}, status_code=400)
    finally:
        await form.close()
    total = sum(f.path.stat().st_size for f in inputs)
    exts = sorted({f.ext for f in inputs})
    extra = {"pliki": [f.name for f in inputs]} if cfg.log_filenames else {}
    audit.log("zadanie_utworzone", s.user, zadanie=job.id[:8], narzedzie=tool.id, plikow=len(inputs),
              rozszerzenia=exts, rozmiar_kb=total // 1024,
              opcje={k: v for k, v in options.items() if not k.startswith("_")}, **extra)
    jobs.submit(job, tool.handler, inputs, options)
    return {"id": job.id}


PREVIEW_ROWS = 100


@app.post("/api/podglad")
async def preview_upload(request: Request):
    """Podgląd wgranych plików (pierwsze 100 wierszy) bez tworzenia zadania. Pliki są kasowane od razu."""
    s = require(request)
    require_csrf(request, s)
    form = await request.form(max_files=cfg.max_files_per_job, max_fields=60, max_part_size=64 * 1024)
    try:
        tool = TOOLS_BY_ID.get(str(form.get("narzedzie", "")))
        if tool is None or not any(o.section == "zrodlo" for o in tool.options):
            raise UserError("To narzędzie nie ma podglądu danych.")
        uploads = [u for u in form.getlist("pliki") if isinstance(u, UploadFile) and u.filename]
        if not uploads:
            raise UserError("Nie wybrano plików.")
        for u in uploads:
            if Path(u.filename).suffix.lower() not in tool.accept:
                raise UserError(f"Plik '{safe_filename(u.filename)}' ma nieobsługiwany typ.")
        raw_opts = {k: str(v) for k, v in form.multi_items() if isinstance(v, str)}
        options = validate_options(tool, raw_opts, cfg, s.groups, cfg.auth_mode == "dev")

        def run(job) -> dict:
            used: set[str] = set()
            inputs = [_store_upload(u, job.dir / "wejscie", used) for u in uploads]
            ctx = JobContext(job, inputs, options, cfg, s.user)
            return preview_files(ctx, PREVIEW_ROWS)

        def scratch_run() -> dict:
            with jobs.scratch(s.user, tool.id, tool.name) as job:
                return run(job)

        result = await run_in_threadpool(scratch_run)
    except UserError as e:
        return JSONResponse({"blad": str(e)}, status_code=400)
    except Exception:  # noqa: BLE001
        log.exception("Błąd podglądu")
        return JSONResponse({"blad": "Nie udało się odczytać pliku. Sprawdź, czy plik nie jest uszkodzony."},
                            status_code=400)
    finally:
        await form.close()
    audit.log("podglad", s.user, narzedzie=tool.id, plikow=len(uploads),
              rozszerzenia=sorted({Path(u.filename).suffix.lower() for u in uploads}))
    result["limit"] = PREVIEW_ROWS
    return result


@app.get("/api/zadania")
async def list_jobs(request: Request):
    s = require(request)
    return {"zadania": [j.to_dict() for j in jobs.list_for(s.user)]}


def _job_or_404(request: Request, job_id: str):
    s = require(request)
    job = jobs.get(job_id, s.user)
    if job is None:
        raise HTTPException(404, "Nie znaleziono zadania (mogło zostać już usunięte).")
    return s, job


@app.get("/api/zadania/{job_id}")
async def job_status(request: Request, job_id: str):
    _, job = _job_or_404(request, job_id)
    return job.to_dict()


@app.get("/api/zadania/{job_id}/pobierz/{nr}")
async def download(request: Request, job_id: str, nr: int):
    s, job = _job_or_404(request, job_id)
    if job.status != "gotowe" or not (0 <= nr < len(job.outputs)):
        raise HTTPException(404, "Brak pliku.")
    out = job.outputs[nr]
    # dodatkowe zabezpieczenie: plik musi lezec w katalogu wynikowym tego zadania
    if out.path.resolve().parent != (job.dir / "wynik").resolve() or not out.path.exists():
        raise HTTPException(404, "Brak pliku.")
    audit.log("pobranie", s.user, zadanie=job.id[:8], nr=nr)
    return FileResponse(out.path, filename=out.name, media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(out.name)}"})


# ---------------- poprawianie odczytu OCR ----------------

@app.get("/api/zadania/{job_id}/poprawki")
async def corrections_data(request: Request, job_id: str):
    _, job = _job_or_404(request, job_id)
    if job.status != "gotowe":
        raise HTTPException(409, "Zadanie nie jest zakończone.")
    try:
        return await run_in_threadpool(corrections.editor_data, job)
    except UserError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/api/zadania/{job_id}/strona/{n}")
async def corrections_page(request: Request, job_id: str, n: int):
    _, job = _job_or_404(request, job_id)
    p = corrections.page_path(job, n) if job.editable else None
    if p is None or p.resolve().parent != (job.dir / corrections.DIR).resolve():
        raise HTTPException(404, "Brak obrazu strony.")
    return FileResponse(p, media_type="image/jpeg")


@app.post("/api/zadania/{job_id}/poprawki")
async def corrections_save(request: Request, job_id: str):
    s, job = _job_or_404(request, job_id)
    require_csrf(request, s)
    try:
        body = await request.json()
        changes = body.get("zmiany", []) if isinstance(body, dict) else None
        if not isinstance(changes, list):
            raise UserError("Nieprawidłowe dane poprawek.")

        def save():
            with corrections.LOCK:          # dwa klikniecia "Zapisz" naraz nie nadpisza sobie zmian
                if job.status != "gotowe" or not job.editable:
                    raise UserError("Tego zadania nie można teraz poprawić – odśwież stronę.")
                changed, left = corrections.apply(job, changes, bool(body.get("sprawdzone")))
                note = (f"Zapisano poprawki: zmieniono {changed} "
                        + ("komórkę" if changed == 1 else "komórki" if 2 <= changed % 10 <= 4 and not 12 <= changed % 100 <= 14
                           else "komórek") + ". "
                        + (f"Niepewnych (żółtych) zostało: {left}." if left else "Żółte oznaczenia usunięto – dane sprawdzone."))
                jobs.redo(job, corrections.frames(job), note)
                return changed, left
        changed, left = await run_in_threadpool(save)
    except UserError as e:
        return JSONResponse({"blad": str(e)}, status_code=400)
    except ValueError:
        return JSONResponse({"blad": "Nieprawidłowe dane poprawek."}, status_code=400)
    audit.log("poprawki_ocr", s.user, zadanie=job.id[:8], zmienionych=changed, niepewnych_zostalo=left)
    return {"ok": True}


@app.post("/api/zadania/{job_id}/anuluj")
async def cancel(request: Request, job_id: str):
    s, job = _job_or_404(request, job_id)
    require_csrf(request, s)
    jobs.cancel(job)
    return {"ok": True}


@app.post("/api/zadania/{job_id}/usun")
async def delete(request: Request, job_id: str):
    s, job = _job_or_404(request, job_id)
    require_csrf(request, s)
    jobs.delete(job)
    audit.log("pliki_usuniete_przez_uzytkownika", s.user, zadanie=job.id[:8])
    return {"ok": True}
