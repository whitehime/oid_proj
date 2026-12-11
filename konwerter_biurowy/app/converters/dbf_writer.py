"""Zapis tabeli do DBF (FoxPro 2.x lub Visual FoxPro) z polami memo w pliku .fpt.

Zapis strumieniowy (wiersz po wierszu) - duze tabele nie zajmuja pamieci.
"""
from __future__ import annotations

import datetime as dt
import re
import struct
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from .encodings import DBF_CODEPAGE_MARKS
from .tables import TableSource, display_value

MEMO_BLOCK = 64
_PL = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


@dataclass
class _Field:
    name: str
    type: str
    length: int
    dec: int = 0


def dbf_field_names(names: list[str]) -> list[str]:
    """Nazwy pol DBF: maks. 10 znakow, litery A-Z, cyfry i _, bez polskich znakow, unikalne."""
    out, used = [], set()
    for i, n in enumerate(names, start=1):
        s = unicodedata.normalize("NFKD", str(n).translate(_PL)).encode("ascii", "ignore").decode()
        s = re.sub(r"[^A-Za-z0-9_]+", "_", s).strip("_").upper() or f"POLE{i}"
        if s[0].isdigit():
            s = "F" + s
        s = s[:10]
        base, k = s, 1
        while s in used:
            k += 1
            suf = f"_{k}"
            s = base[: 10 - len(suf)] + suf
        used.add(s)
        out.append(s)
    return out


def _decimals(v: Any) -> int:
    if isinstance(v, Decimal):
        e = v.as_tuple().exponent
        return max(0, -e) if isinstance(e, int) else 0
    if isinstance(v, float):
        s = repr(v)
        if "e" in s or "E" in s:
            return 6
        return len(s.split(".")[1].rstrip("0")) if "." in s else 0
    return 0


def _plan_fields(src: TableSource, encoding: str, vfp: bool) -> tuple[list[_Field], list[str]]:
    """Pierwsze przejscie po danych: dlugosci tekstow i szerokosci liczb."""
    n = len(src.columns)
    maxlen = [0] * n
    int_w = [1] * n
    frac = [0] * n
    has_time = [False] * n
    for row in src.rows():
        for i, v in enumerate(row):
            if v is None:
                continue
            kind = src.columns[i].kind
            if kind == "text" or isinstance(v, str):
                try:
                    ln = len(str(v).encode(encoding, errors="replace"))
                except LookupError:
                    ln = len(str(v))
                maxlen[i] = max(maxlen[i], ln)
            elif isinstance(v, bool):
                pass
            elif isinstance(v, (int, float, Decimal)):
                if isinstance(v, float) and v != v:
                    continue
                d = _decimals(v)
                frac[i] = max(frac[i], min(d, 8))
                int_w[i] = max(int_w[i], len(str(int(abs(v)))) + (1 if v < 0 else 0))
            elif isinstance(v, dt.datetime):
                if (v.hour, v.minute, v.second) != (0, 0, 0):
                    has_time[i] = True
    names = dbf_field_names([c.name for c in src.columns])
    fields, notes = [], []
    for i, (c, nm) in enumerate(zip(src.columns, names)):
        if nm != str(c.name):
            notes.append(f"{c.name} → {nm}")
        k = c.kind
        if k == "text":
            if maxlen[i] > 254 or c.long:
                fields.append(_Field(nm, "M", 4 if vfp else 10))
            else:
                fields.append(_Field(nm, "C", max(1, maxlen[i], min(c.length or 0, 254))))
        elif k == "bool":
            fields.append(_Field(nm, "L", 1))
        elif k in ("int", "decimal", "float"):
            dec = frac[i] if k != "decimal" else max(frac[i], min(c.scale, 8))
            if k == "int":
                dec = 0
            width = int_w[i] + (dec + 1 if dec else 0)
            if width > 20:
                dec = max(0, dec - (width - 20))
                width = 20
            fields.append(_Field(nm, "N", max(width, 1), dec))
        elif k == "date":
            fields.append(_Field(nm, "D", 8))
        elif k == "datetime":
            if vfp:
                fields.append(_Field(nm, "T", 8))
            elif has_time[i]:
                fields.append(_Field(nm, "C", 19))
            else:
                fields.append(_Field(nm, "D", 8))
        else:  # binary
            fields.append(_Field(nm, "C", 30))
    return fields, notes


def write_dbf(src: TableSource, dbf_path: Path, encoding: str = "cp852", vfp: bool = False,
              progress: Callable[[int], None] | None = None, warn: Callable[[str], None] | None = None
              ) -> Path | None:
    """Zapisuje DBF (+ .fpt jesli sa pola memo). Zwraca sciezke .fpt albo None."""
    fields, notes = _plan_fields(src, encoding, vfp)
    if notes and warn:
        warn(f"{src.name}: nazwy pól skrócono/zmieniono do wymogów DBF (maks. 10 znaków): "
             + ", ".join(notes[:15]) + (" ..." if len(notes) > 15 else ""))
    has_memo = any(f.type == "M" for f in fields)
    mark = next((k for k, v in DBF_CODEPAGE_MARKS.items() if v == encoding), 0)
    if encoding == "mazovia":
        mark = 0
    rec_len = 1 + sum(f.length for f in fields)
    header_len = 32 + 32 * len(fields) + 1 + (263 if vfp else 0)
    if rec_len > 65535:
        from ..jobs import UserError
        raise UserError(f"{src.name}: rekord jest za długi dla formatu DBF (zbyt wiele/zbyt szerokich kolumn).")
    version = 0x30 if vfp else (0xF5 if has_memo else 0x03)
    today = dt.date.today()
    fpt_path = dbf_path.with_suffix(".fpt") if has_memo else None

    bad_chars = overflow = 0
    count = 0
    with open(dbf_path, "wb") as f:
        hdr = struct.pack("<BBBBIHH", version, today.year - 1900, today.month, today.day, 0, header_len, rec_len)
        hdr += b"\0" * 16 + bytes([0x02 if (vfp and has_memo) else 0, mark]) + b"\0\0"
        f.write(hdr)
        offset = 1
        for fl in fields:
            f.write(fl.name.encode("ascii").ljust(11, b"\0") + fl.type.encode("ascii") + struct.pack("<I", offset)
                    + bytes([fl.length, fl.dec, 0]) + b"\0" * 13)
            offset += fl.length
        f.write(b"\r" + (b"\0" * 263 if vfp else b""))

        memo = open(fpt_path, "wb") if fpt_path else None
        try:
            if memo:
                memo.write(b"\0" * 512)
            next_block = 512 // MEMO_BLOCK

            def enc(s: str) -> bytes:
                nonlocal bad_chars
                try:
                    return s.encode(encoding)
                except UnicodeEncodeError:
                    bad_chars += 1
                    return s.encode(encoding, errors="replace")

            for row in src.rows():
                rec = bytearray(b" ")
                for fl, v in zip(fields, row):
                    v = display_value(v)
                    t, ln = fl.type, fl.length
                    if t == "C":
                        if isinstance(v, dt.datetime):
                            v = v.strftime("%Y-%m-%d %H:%M:%S")
                        b = enc("" if v is None else str(v))[:ln].ljust(ln, b" ")
                    elif t == "M":
                        if v in (None, ""):
                            b = struct.pack("<I", 0) if vfp else b" " * 10
                        else:
                            data = enc(str(v))
                            blk = next_block
                            chunk = struct.pack(">II", 1, len(data)) + data
                            pad = (-len(chunk)) % MEMO_BLOCK
                            memo.write(chunk + b"\0" * pad)
                            next_block += (len(chunk) + pad) // MEMO_BLOCK
                            b = struct.pack("<I", blk) if vfp else f"{blk:>10d}".encode()
                    elif t == "N":
                        if v is None or isinstance(v, str) or (isinstance(v, float) and v != v):
                            b = b" " * ln
                        else:
                            s = f"{int(v):>{ln}d}" if fl.dec == 0 else f"{float(v) if not isinstance(v, Decimal) else v:>{ln}.{fl.dec}f}"
                            if len(s) > ln:
                                overflow += 1
                                s = "*" * ln
                            b = s.encode("ascii")
                    elif t == "D":
                        b = v.strftime("%Y%m%d").encode() if isinstance(v, (dt.date, dt.datetime)) else b" " * 8
                    elif t == "T":
                        if isinstance(v, dt.datetime) or isinstance(v, dt.date):
                            d = v if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day)
                            ms = ((d.hour * 60 + d.minute) * 60 + d.second) * 1000
                            b = struct.pack("<ii", d.toordinal() + 1721425, ms)
                        else:
                            b = b"\0" * 8
                    elif t == "L":
                        b = b"?" if v is None else (b"T" if v else b"F")
                    else:
                        b = b" " * ln
                    rec += b
                f.write(rec)
                count += 1
                if progress and count % 5000 == 0:
                    progress(count)
            f.write(b"\x1a")
            f.seek(4)
            f.write(struct.pack("<I", count))
            if memo:
                memo.seek(0)
                memo.write(struct.pack(">I", next_block) + b"\0\0" + struct.pack(">H", MEMO_BLOCK))
        finally:
            if memo:
                memo.close()
    if warn and bad_chars:
        warn(f"{src.name}: {bad_chars} wartości miało znaki niedostępne w kodowaniu {encoding} (zamienione na ?).")
    if warn and overflow:
        warn(f"{src.name}: {overflow} liczb nie zmiescilo się w polu DBF (zapisano jako *****).")
    return fpt_path
