"""Wspolny model tabeli (kolumny + wiersze) i zapis do Excela (.xlsx) oraz CSV.

Kazde zrodlo (DBF, Excel, CSV, tabela z PDF) jest zamieniane na TableSource,
a kazdy cel (xlsx, csv, SQL Server) czyta TableSource - dzieki temu nowe formaty dodaje sie latwo.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill

EXCEL_CELL_LIMIT = 32767
EXCEL_MAX_ROWS = 1_048_576


@dataclass
class Column:
    name: str
    kind: str = "text"        # text | int | decimal | float | date | datetime | bool | binary
    length: int = 0           # dla text: maks. dlugosc (0 = nieznana)
    precision: int = 18
    scale: int = 0
    long: bool = False        # pole memo / dlugi tekst


@dataclass
class TableSource:
    name: str
    columns: list[Column]
    row_factory: Callable[[], Iterable[list[Any]]]   # kazde wywolanie zwraca nowy iterator wierszy
    row_count: int | None = None
    meta: dict = field(default_factory=dict)

    def rows(self) -> Iterator[list[Any]]:
        return iter(self.row_factory())


ProgressFn = Callable[[int], None]


# ---------- wartosci niepewne (odczytane przez OCR z mala pewnoscia) ----------
# Podklasy zwyklych typow: przechodza bez zmian przez DataFrame (laczenie, dzielenie), a przy zapisie
# do Excela komorka dostaje zolte tlo.

class _Uncertain:
    pass


class UncertainStr(_Uncertain, str):
    pass


class UncertainInt(_Uncertain, int):
    pass


class UncertainFloat(_Uncertain, float):
    pass


class UncertainDate(_Uncertain, dt.date):
    pass


def is_uncertain(v: Any) -> bool:
    return isinstance(v, _Uncertain)


def mark_uncertain(v: Any, weak: list[tuple[int, int]] | None = None) -> Any:
    """Oznacza wartosc jako niepewna. weak: fragmenty tekstu (poczatek, koniec), ktorych OCR nie byl pewny."""
    if isinstance(v, str):
        u = UncertainStr(v)
        u.weak = [(a, b) for a, b in (weak or []) if 0 <= a < b <= len(v)]
        return u
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return UncertainInt(v)
    if isinstance(v, float):
        return UncertainFloat(v)
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        return UncertainDate(v.year, v.month, v.day)
    return v


def weak_spans(v: Any) -> list[tuple[int, int]]:
    """Niepewne fragmenty tekstu; brak szczegolow = caly tekst."""
    if not is_uncertain(v) or not isinstance(v, str):
        return []
    return list(getattr(v, "weak", None) or [(0, len(v))])


def with_prefix(prefix: str, v: Any) -> Any:
    """prefix + tekst, z zachowaniem oznaczen niepewnych slow."""
    if not is_uncertain(v):
        return prefix + v
    return mark_uncertain(prefix + v, [(a + len(prefix), b + len(prefix)) for a, b in weak_spans(v)])


def plain_value(v: Any) -> Any:
    """Wartosc niepewna -> zwykly typ Pythona."""
    if isinstance(v, UncertainStr):
        return str.__str__(v)
    if isinstance(v, UncertainInt):
        return int(v)
    if isinstance(v, UncertainFloat):
        return float(v)
    if isinstance(v, UncertainDate):
        return dt.date(v.year, v.month, v.day)
    return v


def display_value(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray)):
        return f"[dane binarne, {len(v)} B]"
    return v


def _clean_str(s: str) -> str:
    return ILLEGAL_CHARACTERS_RE.sub("", s)


def sheet_title(name: str, used: set[str]) -> str:
    t = re.sub(r"[\[\]:*?/\\]", "_", name).strip("'") or "Arkusz"
    t = t[:31]
    base, n = t, 1
    while t.lower() in used:
        n += 1
        suffix = f" ({n})"
        t = base[: 31 - len(suffix)] + suffix
    used.add(t.lower())
    return t


def _memo_parts(src: TableSource, progress: ProgressFn | None) -> dict[int, int]:
    """Ile kolumn Excela potrzeba na kazde dlugie pole (memo > 32 767 znakow)."""
    long_idx = [i for i, c in enumerate(src.columns) if c.long or c.kind == "text"]
    if not any(src.columns[i].long for i in long_idx):
        return {}
    maxlen = {i: 0 for i in long_idx if src.columns[i].long}
    for n, row in enumerate(src.rows()):
        for i in maxlen:
            v = row[i]
            if isinstance(v, str) and len(v) > maxlen[i]:
                maxlen[i] = len(v)
        if progress and n % 2000 == 0:
            progress(n)
    return {i: -(-m // EXCEL_CELL_LIMIT) for i, m in maxlen.items() if m > EXCEL_CELL_LIMIT}


def write_xlsx(sources: list[TableSource], path: Path, memo_mode: str = "split",
               progress: ProgressFn | None = None, warn: Callable[[str], None] | None = None) -> None:
    """Zapis wielu tabel do jednego pliku .xlsx (kazda tabela = arkusz). Tryb strumieniowy - malo RAM."""
    wb = Workbook(write_only=True)
    used: set[str] = set()
    done = 0
    for src in sources:
        ws = wb.create_sheet(sheet_title(src.name, used))
        parts = _memo_parts(src, None) if memo_mode == "split" else {}
        header = []
        for i, c in enumerate(src.columns):
            if parts.get(i, 1) > 1:
                header += [f"{c.name}_{k + 1}" for k in range(parts[i])]
            else:
                header.append(c.name)
        hdr_cells = []
        for h in header:
            cell = WriteOnlyCell(ws, value=_clean_str(str(h)))
            cell.font = Font(bold=True)
            hdr_cells.append(cell)
        ws.append(hdr_cells)
        if parts and warn:
            for i, k in parts.items():
                warn(f"{src.name}: pole {src.columns[i].name} ma teksty dłuższe niż {EXCEL_CELL_LIMIT} znaków "
                     f"(limit komórki Excela) - podzielono je na kolejne kolumny (razem: {k}).")
        truncated = 0
        date_fmt, dtm_fmt = "yyyy-mm-dd", "yyyy-mm-dd hh:mm:ss"
        for n, row in enumerate(src.rows(), start=1):
            if n >= EXCEL_MAX_ROWS:
                if warn:
                    warn(f"{src.name}: Excel mieści maks. {EXCEL_MAX_ROWS - 1} wierszy - reszta pominięta. "
                         "Użyj formatu CSV lub SQL Server.")
                break
            out = []
            for i, v in enumerate(row):
                v = display_value(v)
                if is_uncertain(v):      # odczytane przez OCR z mala pewnoscia -> zolta komorka
                    v = plain_value(v)
                    if isinstance(v, str):
                        v = _clean_str(v)[:EXCEL_CELL_LIMIT]
                        c = _str_cell(ws, v)
                    else:
                        c = WriteOnlyCell(ws, value=v)
                        if isinstance(v, dt.date):
                            c.number_format = date_fmt
                    c.fill = PatternFill("solid", start_color="FFFF66", end_color="FFFF66")
                    out += [c] + [None] * (parts.get(i, 1) - 1)
                    continue
                k = parts.get(i, 1)
                if isinstance(v, str):
                    v = _clean_str(v)
                    if k > 1:
                        chunks = [v[j * EXCEL_CELL_LIMIT:(j + 1) * EXCEL_CELL_LIMIT] for j in range(k)]
                        out += [_str_cell(ws, ch) if ch else None for ch in chunks]
                        continue
                    if len(v) > EXCEL_CELL_LIMIT:
                        v = v[:EXCEL_CELL_LIMIT]
                        truncated += 1
                    out.append(_str_cell(ws, v) if v[:1] in ("=",) else v)
                elif isinstance(v, dt.datetime):
                    c = WriteOnlyCell(ws, value=v.replace(tzinfo=None))
                    c.number_format = dtm_fmt
                    out.append(c)
                elif isinstance(v, dt.date):
                    c = WriteOnlyCell(ws, value=v)
                    c.number_format = date_fmt
                    out.append(c)
                else:
                    out.append(v if k == 1 else None)
                    out += [None] * (k - 1)
            ws.append(out)
            done += 1
            if progress and done % 2000 == 0:
                progress(done)
        if truncated and warn:
            warn(f"{src.name}: {truncated} wartości obcięto do {EXCEL_CELL_LIMIT} znaków (limit Excela).")
    if not sources:
        wb.create_sheet("Arkusz1")
    wb.save(path)


def _str_cell(ws, v: str) -> WriteOnlyCell:
    """Komorka zawsze tekstowa (tekst zaczynajacy sie od '=' nie stanie sie formula)."""
    c = WriteOnlyCell(ws, value=v)
    c.data_type = "s"
    c.value = v
    c.data_type = "s"
    return c


def _csv_value(v: Any, decimal_comma: bool) -> Any:
    v = display_value(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "T" if v else "N"
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float):
        s = repr(v) if v != int(v) or abs(v) >= 1e16 else str(int(v))
        return s.replace(".", ",") if decimal_comma else s
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s.replace(".", ",") if decimal_comma else s
    return v


def write_csv(src: TableSource, path: Path, delimiter: str = ";", encoding: str = "utf-8-sig",
              decimal_comma: bool = True, progress: ProgressFn | None = None,
              warn: Callable[[str], None] | None = None) -> None:
    unencodable = 0
    with open(path, "w", newline="", encoding=encoding, errors="replace") as f:
        w = csv.writer(f, delimiter=delimiter, quoting=csv.QUOTE_MINIMAL)
        w.writerow([c.name for c in src.columns])
        for n, row in enumerate(src.rows(), start=1):
            vals = [_csv_value(v, decimal_comma) for v in row]
            if encoding not in ("utf-8", "utf-8-sig"):
                for v in vals:
                    if isinstance(v, str):
                        try:
                            v.encode(encoding)
                        except UnicodeEncodeError:
                            unencodable += 1
            w.writerow(vals)
            if progress and n % 5000 == 0:
                progress(n)
    if unencodable and warn:
        warn(f"{src.name}: {unencodable} wartości zawierało znaki niemożliwe do zapisania w {encoding} "
             "(zastąpiono je znakiem ?). Wybierz UTF-8, aby zachować wszystko.")
