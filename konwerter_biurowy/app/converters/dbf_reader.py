"""Odczyt plikow DBF (FoxPro, Visual FoxPro, dBase) z polami memo (.fpt / .dbt).

Biblioteka: dbfread (tylko odczyt, czysty Python). Dodatkowo:
- automatyczne wykrywanie polskiego kodowania (gdy znacznik strony kodowej brakuje lub jest bledny),
- odpornosc na uszkodzone wartosci (zla data itp.) - wartosc staje sie pusta, a uzytkownik dostaje ostrzezenie.
"""
from __future__ import annotations

import datetime as dt
import struct
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dbfread import DBF, FieldParser
from dbfread.memo import BinaryMemo, open_memofile

from ..jobs import UserError
from . import encodings as enc
from .tables import Column, TableSource

DBF_VERSIONS = {
    0x02: "FoxBASE", 0x03: "dBase III / FoxPro (bez memo)", 0x30: "Visual FoxPro", 0x31: "Visual FoxPro (autoinc)",
    0x32: "Visual FoxPro (varchar)", 0x43: "dBase IV SQL", 0x83: "dBase III z memo", 0x8B: "dBase IV z memo",
    0xF5: "FoxPro 2.x z memo", 0xFB: "FoxBASE",
}


class _SafeParser(FieldParser):
    """Parser, ktory nie przerywa konwersji przy pojedynczej blednej wartosci."""

    errors: dict[str, int] = {}

    def parse(self, field, data):
        try:
            return super().parse(field, data)
        except (ValueError, struct.error, UnicodeDecodeError, IOError):
            self.errors[field.name] = self.errors.get(field.name, 0) + 1
            return None

    def parseV(self, field, data):  # varchar Visual FoxPro
        return self.decode_text(data.rstrip(b"\0 "))

    def parseQ(self, field, data):  # varbinary
        return bytes(data)

    def parseW(self, field, data):  # blob
        return self.parseM(field, data)


def _field_column(f) -> Column | None:
    t = f.type
    if t == "0":               # _NullFlags - pole techniczne VFP
        return None
    if t in ("C", "V"):
        return Column(f.name, "text", length=f.length)
    if t == "M":
        return Column(f.name, "text", long=True)
    if t == "N":
        if f.decimal_count > 0:
            return Column(f.name, "decimal", precision=min(38, max(f.length, f.decimal_count + 1)),
                          scale=f.decimal_count)
        if f.length <= 9:
            return Column(f.name, "int")
        return Column(f.name, "decimal", precision=min(38, f.length), scale=0)
    if t in ("F", "B", "O"):
        return Column(f.name, "float")
    if t in ("I", "+"):
        return Column(f.name, "int")
    if t == "Y":
        return Column(f.name, "decimal", precision=19, scale=4)
    if t == "D":
        return Column(f.name, "date")
    if t in ("T", "@"):
        return Column(f.name, "datetime")
    if t == "L":
        return Column(f.name, "bool")
    return Column(f.name, "binary")   # G, P, Q, W


def _convert(col: Column, v):
    if v is None:
        return None
    if col.kind == "decimal" and not isinstance(v, Decimal):
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return None
    if col.kind == "int" and isinstance(v, float):
        return int(v) if v.is_integer() else Decimal(str(v))
    if col.kind == "datetime" and isinstance(v, (bytes, bytearray)):
        return None
    if isinstance(v, str) and "\x00" in v:
        v = v.replace("\x00", "")
    if isinstance(v, BinaryMemo):
        return bytes(v)
    return v


def _collect_samples(dbf_path: Path, memo_path: Path | None, max_records: int = 3000) -> list[bytes]:
    """Surowe bajty tekstow (pola C oraz memo) do wykrycia kodowania."""
    table = DBF(str(dbf_path), raw=True, ignore_missing_memofile=True)
    char_fields = [f.name for f in table.fields if f.type in ("C", "V")]
    memo_fields = [f.name for f in table.fields if f.type == "M"]
    samples: list[bytes] = []
    memo_idx: list[int] = []
    for n, rec in enumerate(table):
        if n >= max_records:
            break
        for name in char_fields:
            b = rec[name]
            if any(x >= 0x80 for x in b):
                samples.append(b.rstrip(b"\0 "))
        for name in memo_fields:
            b = rec[name]
            try:
                idx = struct.unpack("<I", b)[0] if len(b) == 4 else int(b.strip(b" \0") or 0)
            except ValueError:
                idx = 0
            if idx > 0 and len(memo_idx) < 300:
                memo_idx.append(idx)
    if memo_path and memo_idx:
        try:
            with open_memofile(str(memo_path), table.header.dbversion) as mf:
                for idx in memo_idx:
                    try:
                        m = mf[idx]
                    except (IOError, struct.error, ValueError):
                        continue
                    if m is not None and not isinstance(m, BinaryMemo):
                        samples.append(bytes(m[:4000]))
        except (IOError, struct.error, ValueError):
            pass
    return samples


def find_memo(dbf_path: Path) -> Path | None:
    for p in dbf_path.parent.iterdir():
        if p.stem.lower() == dbf_path.stem.lower() and p.suffix.lower() in (".fpt", ".dbt"):
            return p
    return None


def open_dbf(dbf_path: Path, display_name: str, encoding: str = "auto",
             include_deleted: bool = False) -> TableSource:
    """Otwiera DBF i zwraca TableSource. W meta: wykryte kodowanie, wersja, ostrzezenia."""
    with open(dbf_path, "rb") as f:
        header = f.read(32)
    if len(header) < 32 or header[0] not in DBF_VERSIONS and header[0] & 0x07 not in (2, 3, 4, 5):
        raise UserError(f"{display_name}: to nie wygląda na plik DBF.")
    version, mark = header[0], header[29]
    memo_path = find_memo(dbf_path)

    probe = DBF(str(dbf_path), raw=True, ignore_missing_memofile=True)
    has_memo_fields = any(f.type in ("M", "G", "P", "W") for f in probe.fields)
    meta: dict = {"wersja": DBF_VERSIONS.get(version, f"0x{version:02X}"), "warnings": []}
    if has_memo_fields and memo_path is None:
        raise UserError(f"{display_name}: tabela ma pola memo, ale brakuje pliku .fpt/.dbt o tej samej nazwie. "
                        "Dodaj go razem z plikiem .dbf (albo spakuj oba do ZIP).")

    mark_enc = enc.DBF_CODEPAGE_MARKS.get(mark)
    meta["znacznik_strony_kodowej"] = f"0x{mark:02X} ({mark_enc or 'brak'})"
    if encoding == "auto":
        samples = _collect_samples(dbf_path, memo_path)
        best, scores = enc.detect_encoding(samples)
        chosen = best
        # Jesli naglowek wskazuje kodowanie, ktore wypada prawie tak dobrze - ufamy naglowkowi.
        if mark_enc and scores:
            mark_score = scores.get(mark_enc)
            if mark_score is None:
                mark_score = enc.score_text(b"\n".join(samples).decode(mark_enc, errors="replace"))
            if mark_score >= scores[best] - 1:
                chosen = mark_enc
        elif mark_enc and not scores:
            chosen = mark_enc
        meta["kodowanie"] = chosen
        meta["kodowanie_zrodlo"] = "wykryte automatycznie"
        if mark_enc and chosen != mark_enc:
            meta["warnings"].append(f"{display_name}: nagłówek wskazuje {mark_enc}, ale treść wygląda na "
                                    f"{chosen} - użyto {chosen}. Sprawdź podgląd.")
    else:
        chosen = encoding
        meta["kodowanie"] = chosen
        meta["kodowanie_zrodlo"] = "wybrane ręcznie"

    parse_errors: dict[str, int] = {}
    parser = type("Parser", (_SafeParser,), {"errors": parse_errors})
    table = DBF(str(dbf_path), encoding=chosen, char_decode_errors="replace", parserclass=parser,
                ignore_missing_memofile=True, recfactory=None)
    fields = list(table.fields)
    positions: list[int] = []
    columns: list[Column] = []
    for i, f in enumerate(fields):
        c = _field_column(f)
        if c is not None:
            positions.append(i)
            columns.append(c)
    unsupported = sorted({f.type for f in fields if not table.parserclass(table).field_type_supported(f.type)})
    if unsupported:
        meta["warnings"].append(f"{display_name}: nieobsługiwane typy pól {unsupported} - będą puste.")

    def rows():
        parse_errors.clear()
        iters = [table._iter_records(b" ")]
        if include_deleted:
            iters.append(table._iter_records(b"*"))
        for it in iters:
            for rec in it:
                yield [_convert(c, rec[i][1]) for c, i in zip(columns, positions)]

    meta["rekordy"] = len(table)
    meta["usuniete"] = len(table.deleted)
    meta["parse_errors"] = parse_errors
    meta["memo"] = memo_path.name if memo_path else None
    count = meta["rekordy"] + (meta["usuniete"] if include_deleted else 0)
    return TableSource(Path(display_name).stem, columns, rows, count, meta)
