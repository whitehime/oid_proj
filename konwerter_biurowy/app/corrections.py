"""Okno poprawiania odczytu OCR: obraz strony obok odczytanych danych.

Po konwersji skanu w katalogu zadania zostaja (do czasu usuniecia zadania, jak pliki wynikowe):
- obrazy stron po wyprostowaniu (poprawki/strona_N.jpg) - tylko do wyswietlenia w oknie poprawiania,
- odczytane tabele (poprawki/stan.json) - z oznaczeniami niepewnych wartosci i polozeniem wierszy.
Po zapisaniu poprawek pliki wynikowe powstaja na nowo, w tym samym formacie i z tymi samymi ustawieniami.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from .converters.excel_io import infer_table, parse_polish_value
from .converters.frames import to_frame
from .converters.tables import is_uncertain, mark_uncertain, plain_value, weak_spans
from .jobs import Job, JobContext, UserError

DIR = "poprawki"
STATE = "stan.json"
MAX_CELLS = 300_000          # wiekszych zadan nie trzymamy do poprawiania (np. skan + DBF ze 100 000 wierszy)
PAGE_WIDTH = 1600
NO_REDO = {"sqlserver"}
LOCK = threading.Lock()      # import do bazy juz sie odbyl - ponowny zapis zdublowalby dane


def keeper(ctx: JobContext):
    """Funkcja zapisujaca obraz strony (po wyprostowaniu) do okna poprawiania -> numer obrazu."""
    folder = ctx.job.dir / DIR
    lock = threading.Lock()
    count = [0]

    def keep(img) -> int:
        from PIL import Image
        with lock:
            n = count[0]
            count[0] += 1
        folder.mkdir(exist_ok=True)
        if img.width > PAGE_WIDTH:
            img = img.resize((PAGE_WIDTH, round(img.height * PAGE_WIDTH / img.width)), Image.LANCZOS)
        img.convert("L").save(folder / f"strona_{n}.jpg", "JPEG", quality=72)
        return n
    return keep


def page_path(job: Job, n: int) -> Path | None:
    p = job.dir / DIR / f"strona_{n}.jpg"
    return p if n >= 0 and p.is_file() else None


# ---------- zapis / odczyt stanu ----------

def _enc(v: Any) -> Any:
    if is_uncertain(v):
        out = {"u": _enc(plain_value(v))}
        if isinstance(v, str) and getattr(v, "weak", None):
            out["w"] = [list(s) for s in v.weak]
        return out
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT:
        return None
    if isinstance(v, bool):
        return {"b": v}
    if isinstance(v, (int, float, str)):
        return v
    if isinstance(v, Decimal):
        return {"n": str(v)}
    if isinstance(v, dt.datetime):
        return {"dt": v.isoformat()}
    if isinstance(v, dt.date):
        return {"d": v.isoformat()}
    if isinstance(v, (bytes, bytearray)):
        return f"[dane binarne, {len(v)} B]"
    if hasattr(v, "item"):            # typy numpy
        return _enc(v.item())
    return str(v)


def _dec(v: Any) -> Any:
    if not isinstance(v, dict):
        return v
    if "u" in v:
        inner = _dec(v["u"])
        return mark_uncertain(inner, [tuple(s) for s in v.get("w", [])]) if isinstance(inner, str) else mark_uncertain(inner)
    if "b" in v:
        return bool(v["b"])
    if "n" in v:
        return Decimal(v["n"])
    if "dt" in v:
        return dt.datetime.fromisoformat(v["dt"])
    if "d" in v:
        return dt.date.fromisoformat(v["d"])
    return None


_META_KEYS = ("ocr", "mieszane", "pismo", "z_pdf", "pozycje", "obrazy")


def save(ctx: JobContext, groups: list[tuple[str, list[pd.DataFrame]]]) -> None:
    """Zapamietuje odczytane tabele, jesli byl w nich OCR (i jesli nie sa zbyt duze)."""
    if ctx.options.get("format") in NO_REDO:
        return
    frames = [df for _, dfs in groups for df in dfs]
    if not any((df.attrs.get("meta") or {}).get("ocr") for df in frames):
        return
    if sum(df.size for df in frames) > MAX_CELLS:
        ctx.info("Okno poprawiania odczytu jest niedostępne przy tak dużej ilości danych.")
        return
    state = {"grupy": [], "ostrzezenia_ocr": [w for w in ctx.job.warnings if w.startswith("OCR:")]}
    for name, dfs in groups:
        tables = []
        for df in dfs:
            meta = df.attrs.get("meta") or {}
            tables.append({
                "nazwa": df.attrs.get("nazwa", ""),
                "kolumny": [str(c) for c in df.columns],
                "meta": {k: meta[k] for k in _META_KEYS if k in meta},
                "wiersze": [[_enc(v) for v in r] for r in df.itertuples(index=False, name=None)],
            })
        state["grupy"].append({"nazwa": name, "tabele": tables})
    folder = ctx.job.dir / DIR
    folder.mkdir(exist_ok=True)
    tmp = folder / (STATE + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / STATE)
    ctx.job.editable = True


def _load(job: Job) -> dict:
    p = job.dir / DIR / STATE
    if not job.editable or not p.is_file():
        raise UserError("Dla tego zadania nie ma danych do poprawiania.")
    return json.loads(p.read_text(encoding="utf-8"))


def _frame(t: dict) -> pd.DataFrame:
    rows = [[_dec(v) for v in r] for r in t["wiersze"]]
    meta = dict(t["meta"])
    src = infer_table(t["nazwa"], lambda: iter([t["kolumny"]] + rows), True, meta)
    df = to_frame(src)
    df.attrs["razem"] = len(df)
    return df


def frames(job: Job) -> list[tuple[str, list[pd.DataFrame]]]:
    return [(g["nazwa"], [_frame(t) for t in g["tabele"]]) for g in _load(job)["grupy"]]


# ---------- okno poprawiania ----------

def _show(v: Any) -> str:
    v = plain_value(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "tak" if v else "nie"
    if isinstance(v, dt.datetime):
        return v.strftime("%d.%m.%Y %H:%M") if (v.hour, v.minute) != (0, 0) else v.strftime("%d.%m.%Y")
    if isinstance(v, dt.date):
        return v.strftime("%d.%m.%Y")
    if isinstance(v, float):
        return (f"{v:.2f}" if abs(v) < 1e15 else str(v)).replace(".", ",")
    if isinstance(v, Decimal):
        return str(v).replace(".", ",")
    return str(v)


def editor_data(job: Job) -> dict:
    """Dane do okna poprawiania - tylko tabele odczytane przez OCR."""
    state = _load(job)
    out = []
    for g, grp in enumerate(state["grupy"]):
        for t, tab in enumerate(grp["tabele"]):
            if not tab["meta"].get("ocr"):
                continue
            rows = [[_dec(v) for v in r] for r in tab["wiersze"]]
            out.append({
                "id": f"{g}.{t}", "plik": grp["nazwa"], "nazwa": tab["nazwa"], "kolumny": tab["kolumny"],
                "wiersze": [[_show(v) for v in r] for r in rows],
                "niepewne": [[i, j, [list(s) for s in weak_spans(v)] if isinstance(v, str) else []]
                             for i, r in enumerate(rows) for j, v in enumerate(r) if is_uncertain(v)],
                "pozycje": tab["meta"].get("pozycje"), "obrazy": tab["meta"].get("obrazy") or {},
                "pismo": bool(tab["meta"].get("pismo")),
            })
    return {"tabele": out}


def _parse(new: str, old: Any) -> Any:
    """Poprawiona wartosc: liczba/data zostaje liczba/data, jesli da sie ja tak odczytac; inaczej tekst."""
    new = new.replace("\r\n", "\n").strip()
    if new == "":
        return None
    old = plain_value(old)
    if isinstance(old, (int, float, Decimal, dt.date)) and not isinstance(old, bool):
        v = parse_polish_value(new)
        if not isinstance(v, str):
            return v
    return new


def apply(job: Job, changes: list[dict], all_checked: bool) -> tuple[int, int]:
    """Nanosi poprawki na zapamietane tabele. Zwraca (zmienione komorki, niepewne pozostale)."""
    state = _load(job)
    tables = {f"{g}.{t}": tab for g, grp in enumerate(state["grupy"]) for t, tab in enumerate(grp["tabele"])}
    if len(changes) > 200_000:
        raise UserError("Za dużo zmian naraz.")
    changed = 0
    for ch in changes:
        tab = tables.get(str(ch.get("t")))
        r, c, v = ch.get("r"), ch.get("c"), ch.get("v")
        if (tab is None or not tab["meta"].get("ocr") or not isinstance(r, int) or not isinstance(c, int)
                or not isinstance(v, str) or not 0 <= r < len(tab["wiersze"]) or not 0 <= c < len(tab["kolumny"])):
            raise UserError("Nieprawidłowe dane poprawek - odśwież stronę.")
        if len(v) > 32767:
            raise UserError("Tekst w komórce jest za długi (maks. 32 767 znaków).")
        old = _dec(tab["wiersze"][r][c])
        if _show(old) != v.strip():
            changed += 1
        tab["wiersze"][r][c] = _enc(_parse(v, old))      # sprawdzona przez czlowieka - juz nie jest niepewna
    left = 0
    for tab in tables.values():
        for row in tab["wiersze"]:
            for i, v in enumerate(row):
                if isinstance(v, dict) and "u" in v:
                    if all_checked:
                        row[i] = v["u"]
                    else:
                        left += 1
    p = job.dir / DIR / STATE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return changed, left


def ocr_warnings(job: Job) -> list[str]:
    try:
        # liczba niepewnych komorek jest juz nieaktualna - nowa jest w informacji o zapisanych poprawkach
        return [w for w in _load(job).get("ostrzezenia_ocr", []) if "niepewne komórki" not in w and "ZBYT SŁABY" not in w]
    except (UserError, OSError, ValueError):
        return []
