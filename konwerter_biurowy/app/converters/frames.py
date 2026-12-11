"""Warstwa posrednia: kazdy format wejsciowy -> pandas.DataFrame -> kazdy format wyjsciowy.

DataFrame trzyma wartosci jako obiekty Pythona (dtype=object), zeby nic nie zostalo
"poprawione" po drodze: PESEL z zerem na poczatku zostaje tekstem, kwoty Decimal zostaja dokladne.
W df.attrs zapisujemy opis kolumn ze zrodla (np. dlugosci pol DBF), co pozwala zachowac typy przy zapisie.
"""
from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal
from itertools import chain, islice
from typing import Any

import pandas as pd

from .excel_io import infer_table
from .sqlserver import unique_column_names
from .tables import Column, TableSource


def to_frame(src: TableSource, max_rows: int | None = None) -> pd.DataFrame:
    names = unique_column_names(src.columns)
    rows = list(islice(src.rows(), max_rows) if max_rows else src.rows())
    df = pd.DataFrame(rows, columns=names, dtype=object) if rows else pd.DataFrame(columns=names, dtype=object)
    cols = [Column(n, c.kind, c.length, c.precision, c.scale, c.long) for n, c in zip(names, src.columns)]
    df.attrs["nazwa"] = src.name
    df.attrs["kolumny"] = cols
    df.attrs["meta"] = src.meta
    return df


def _py(v: Any) -> Any:
    """Wartosci numpy/pandas -> zwykle obiekty Pythona; puste -> None."""
    if v is None:
        return None
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, (str, int, bool, Decimal, dt.date, bytes)):
        return v
    if v is pd.NaT or (hasattr(pd, "NA") and v is pd.NA):
        return None
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    try:
        import numpy as np
        if isinstance(v, np.bool_):
            return bool(v)
        if isinstance(v, np.integer):
            return int(v)
        if isinstance(v, np.floating):
            f = float(v)
            return None if math.isnan(f) else f
        if isinstance(v, np.datetime64):
            return None if pd.isna(v) else pd.Timestamp(v).to_pydatetime()
    except ImportError:
        pass
    return v


def from_frame(df: pd.DataFrame, name: str | None = None) -> TableSource:
    name = name or df.attrs.get("nazwa") or "Arkusz"
    names = [str(c) for c in df.columns]
    cols = df.attrs.get("kolumny")

    def rows():
        for r in df.itertuples(index=False, name=None):
            yield [_py(v) for v in r]

    if cols and [c.name for c in cols] == names:
        return TableSource(name, list(cols), rows, len(df), df.attrs.get("meta", {}))
    # kolumny zmienione (np. po transformacji) - typy wyznaczamy od nowa z wartosci
    return infer_table(name, lambda: chain([names], rows()), True, df.attrs.get("meta", {}))


def preview_rows(df: pd.DataFrame, n: int = 6) -> list[list[Any]]:
    return [[_py(v) for v in r] for r in df.head(n).itertuples(index=False, name=None)]
