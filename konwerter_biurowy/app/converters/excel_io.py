"""Odczyt arkuszy: .xlsx/.xlsm (openpyxl), .xls (xlrd), .csv/.txt - jako TableSource."""
from __future__ import annotations

import csv
import datetime as dt
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable

from ..jobs import UserError
from .encodings import detect_text_file_encoding
from .tables import Column, TableSource, is_uncertain, mark_uncertain

csv.field_size_limit(64 * 1024 * 1024)


def _header_names(first: list[Any], width: int, has_header: bool) -> list[str]:
    if not has_header:
        return [f"KOLUMNA_{i + 1}" for i in range(width)]
    names = []
    for i in range(width):
        v = first[i] if i < len(first) else None
        s = str(v).strip() if v is not None else ""
        if isinstance(v, float) and v.is_integer():
            s = str(int(v))
        names.append(s or f"KOLUMNA_{i + 1}")
    return names


def _kind_of(v: Any) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, (float, Decimal)):
        return "float" if not (isinstance(v, float) and v.is_integer() and abs(v) < 2**53) else "intf"
    if isinstance(v, dt.datetime):
        return "date" if (v.hour, v.minute, v.second, v.microsecond) == (0, 0, 0, 0) else "datetime"
    if isinstance(v, dt.date):
        return "date"
    if isinstance(v, dt.time):
        return "text"
    return "text"


def infer_table(name: str, raw_rows: Callable[[], Iterable[list[Any]]], has_header: bool,
                meta: dict | None = None) -> TableSource:
    """Pierwsze przejscie: szerokosc, typy i dlugosci kolumn. Drugie (rows) - dane z konwersja typow."""
    width = 0
    first: list[Any] | None = None
    kinds: list[set[str]] = []
    lengths: list[int] = []
    count = 0
    for r in raw_rows():
        # przytnij puste komorki z prawej
        last = len(r)
        while last and (r[last - 1] is None or r[last - 1] == ""):
            last -= 1
        if last == 0:
            continue
        r = list(r[:last])
        if first is None and has_header:
            first = r
            width = max(width, last)
            continue
        if last > width:
            width = last
        while len(kinds) < width:
            kinds.append(set())
            lengths.append(0)
        for i, v in enumerate(r):
            if v is None or v == "":
                continue
            kinds[i].add(_kind_of(v))
            if isinstance(v, str):
                lengths[i] = max(lengths[i], len(v))
            else:
                lengths[i] = max(lengths[i], len(str(v)))
        count += 1
    while len(kinds) < width:
        kinds.append(set())
        lengths.append(0)
    names = _header_names(first or [], width, has_header)

    columns: list[Column] = []
    for i in range(width):
        k = kinds[i]
        if not k:
            columns.append(Column(names[i], "text", length=1))
        elif k <= {"int", "intf"}:
            columns.append(Column(names[i], "int", length=-1))
        elif k <= {"int", "intf", "float"}:
            columns.append(Column(names[i], "float"))
        elif k == {"date"}:
            columns.append(Column(names[i], "date"))
        elif k <= {"date", "datetime"}:
            columns.append(Column(names[i], "datetime"))
        elif k == {"bool"}:
            columns.append(Column(names[i], "bool"))
        else:
            ln = lengths[i]
            columns.append(Column(names[i], "text", length=ln if ln <= 4000 else 0, long=ln > 4000))

    mixed = bool((meta or {}).get("mieszane"))   # OCR: jedna zle odczytana komorka nie zamienia kolumny kwot na tekst

    def convert(c: Column, v: Any) -> Any:
        out = convert_plain(c, v)
        return mark_uncertain(out) if is_uncertain(v) and not is_uncertain(out) else out

    def convert_plain(c: Column, v: Any) -> Any:
        if v is None or v == "":
            return None
        if c.kind == "text":
            if mixed:
                return v
            if isinstance(v, str):
                return v
            if isinstance(v, float) and v.is_integer():
                return str(int(v))
            if isinstance(v, dt.datetime):
                return v.isoformat(sep=" ") if v.time() != dt.time(0) else v.date().isoformat()
            return str(v)
        if c.kind == "int" and isinstance(v, float):
            return int(v)
        if c.kind == "date" and isinstance(v, dt.datetime):
            return v.date()
        if c.kind == "datetime" and type(v) is dt.date:
            return dt.datetime(v.year, v.month, v.day)
        return v

    def rows():
        skipped_header = not has_header
        for r in raw_rows():
            if all(v is None or v == "" for v in r):
                continue
            if not skipped_header:
                skipped_header = True
                continue
            r = list(r[:width]) + [None] * (width - len(r))
            yield [convert(c, v) for c, v in zip(columns, r)]

    return TableSource(name, columns, rows, count, meta or {})


# ---------- XLSX / XLSM ----------

def read_xlsx(path: Path, has_header: bool = True, only_first: bool = False) -> list[TableSource]:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise UserError(f"Nie można otworzyć pliku Excel ({type(e).__name__}). "
                        "Plik może być uszkodzony lub zabezpieczony hasłem.") from None
    names = wb.sheetnames
    wb.close()
    if only_first:
        names = names[:1]
    out = []
    for sheet in names:
        def raw(sheet=sheet):
            wbk = load_workbook(path, read_only=True, data_only=True)
            try:
                ws = wbk[sheet]
                for r in ws.iter_rows(values_only=True):
                    yield list(r)
            finally:
                wbk.close()
        out.append(infer_table(sheet, raw, has_header))
    return out


# ---------- XLS (stary Excel 97-2003) ----------

def read_xls(path: Path, has_header: bool = True, only_first: bool = False) -> list[TableSource]:
    import xlrd
    try:
        book = xlrd.open_workbook(str(path), on_demand=True)
    except Exception as e:  # noqa: BLE001
        raise UserError(f"Nie można otworzyć pliku .xls ({type(e).__name__}). Plik może być uszkodzony "
                        "lub zabezpieczony hasłem.") from None
    names = book.sheet_names()
    book.release_resources()
    if only_first:
        names = names[:1]
    out = []
    for sheet in names:
        def raw(sheet=sheet):
            bk = xlrd.open_workbook(str(path), on_demand=True)
            try:
                sh = bk.sheet_by_name(sheet)
                for rx in range(sh.nrows):
                    row = []
                    for cell in sh.row(rx):
                        t, v = cell.ctype, cell.value
                        if t == xlrd.XL_CELL_DATE:
                            try:
                                v = xlrd.xldate_as_datetime(v, bk.datemode)
                            except (ValueError, OverflowError):
                                pass
                        elif t == xlrd.XL_CELL_BOOLEAN:
                            v = bool(v)
                        elif t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                            v = None
                        row.append(v)
                    yield row
            finally:
                bk.release_resources()
        out.append(infer_table(sheet, raw, has_header))
    return out


# ---------- CSV ----------

_NUM_PL = re.compile(r"^-?\d{1,3}(?:[  ]\d{3})*(?:,\d+)?$|^-?\d+,\d+$")
_INT = re.compile(r"^-?[1-9]\d{0,8}$|^0$")
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$|^(\d{2})\.(\d{2})\.(\d{4})$")


def parse_polish_value(s: str) -> Any:
    """'1 234,56' -> 1234.56; '2024-01-31' / '31.01.2024' -> data. Numery z zerem na poczatku (PESEL) zostaja tekstem."""
    t = s.strip()
    if not t:
        return None
    if _INT.match(t):
        return int(t)
    if _NUM_PL.match(t) and ("," in t or " " in t or " " in t):
        return float(t.replace(" ", "").replace(" ", "").replace(",", "."))
    m = _DATE.match(t)
    if m:
        try:
            if m.group(1):
                return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return dt.date(int(m.group(6)), int(m.group(5)), int(m.group(4)))
        except ValueError:
            return s
    return s


def sniff_csv(path: Path, encoding: str = "auto", delimiter: str = "auto") -> tuple[str, str]:
    with open(path, "rb") as f:
        head = f.read(256 * 1024)
    if encoding == "auto":
        encoding = detect_text_file_encoding(head)
    if delimiter == "auto":
        text = head.decode(encoding, errors="replace")
        lines = [ln for ln in text.splitlines()[:50] if ln.strip()]
        best, best_score = ";", -1.0
        for d in (";", ",", "\t", "|"):
            counts = [ln.count(d) for ln in lines]
            if not counts or max(counts) == 0:
                continue
            # najlepszy separator wystepuje w kazdej linii tyle samo razy
            common = max(set(counts), key=counts.count)
            score = counts.count(common) / len(counts) * 10 + min(common, 50) / 50
            if common > 0 and score > best_score:
                best, best_score = d, score
        delimiter = best
    return encoding, delimiter


def read_csv(path: Path, display_name: str, has_header: bool = True, encoding: str = "auto",
             delimiter: str = "auto", detect_types: bool = False) -> TableSource:
    encoding, delimiter = sniff_csv(path, encoding, delimiter)

    def raw():
        with open(path, "r", encoding=encoding, errors="replace", newline="") as f:
            for r in csv.reader(f, delimiter=delimiter):
                yield [parse_polish_value(v) for v in r] if detect_types else r

    names = {";": "srednik", ",": "przecinek", "\t": "tabulator", "|": "kreska |"}
    meta = {"kodowanie": encoding, "separator": names.get(delimiter, delimiter)}
    return infer_table(Path(display_name).stem, raw, has_header, meta)


def read_any(path: Path, display_name: str, has_header: bool = True, only_first: bool = False,
             csv_encoding: str = "auto", csv_delimiter: str = "auto", detect_types: bool = False
             ) -> list[TableSource]:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        return read_xlsx(path, has_header, only_first)
    if ext == ".xls":
        return read_xls(path, has_header, only_first)
    if ext in (".csv", ".txt"):
        return [read_csv(path, display_name, has_header, csv_encoding, csv_delimiter, detect_types)]
    raise UserError(f"Nieobsługiwany format: {ext}")


def text_preview(src: TableSource, n: int = 6) -> list[list[Any]]:
    out = []
    for i, r in enumerate(src.rows()):
        if i >= n:
            break
        out.append(r)
    return out

