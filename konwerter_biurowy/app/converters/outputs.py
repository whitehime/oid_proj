"""Dodatkowe formaty wyjsciowe: JSON oraz PDF (tabela do wydruku)."""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ..jobs import UserError
from .tables import TableSource, display_value

PDF_MAX_ROWS = 10_000
FONT_CANDIDATES = [
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]


def _json_default(v: Any):
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return display_value(v)
    return str(v)


def write_json(src: TableSource, path: Path, progress: Callable[[int], None] | None = None) -> None:
    names = [str(c.name) for c in src.columns]
    with open(path, "w", encoding="utf-8") as f:
        f.write("[\n")
        for n, row in enumerate(src.rows()):
            if n:
                f.write(",\n")
            f.write("  " + json.dumps(dict(zip(names, row)), ensure_ascii=False, default=_json_default))
            if progress and n % 5000 == 0:
                progress(n)
        f.write("\n]\n")


def _fmt(v: Any) -> str:
    v = display_value(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "tak" if v else "nie"
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M") if (v.hour, v.minute, v.second) != (0, 0, 0) else v.strftime("%Y-%m-%d")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, (float, Decimal)):
        s = f"{v:,.2f}" if not (isinstance(v, float) and v.is_integer() and abs(v) > 1e12) else str(v)
        return s.replace(",", " ").replace(".", ",")
    s = str(v).replace("\r", " ").replace("\n", " ")
    return s if len(s) <= 150 else s[:147] + "..."


def write_pdf_table(sources: list[TableSource], path: Path, title: str,
                    progress: Callable[[int], None] | None = None, warn: Callable[[str], None] | None = None) -> None:
    from fpdf import FPDF
    from fpdf.fonts import FontFace

    font = next(((r, b) for r, b in FONT_CANDIDATES if Path(r).exists() and Path(b).exists()), None)
    if font is None:
        raise UserError("Brak czcionki z polskimi znakami na serwerze (np. Arial) - nie można utworzyc PDF.")
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(True, margin=12)
    pdf.add_font("F", "", font[0])
    pdf.add_font("F", "B", font[1])
    pdf.set_margins(8, 10, 8)
    pdf.alias_nb_pages()

    def footer():
        pdf.set_y(-9)
        pdf.set_font("F", size=7)
        pdf.cell(0, 4, f"{title} - strona {pdf.page_no()}/{{nb}} - wygenerowano {dt.date.today().isoformat()}",
                 align="R")
    pdf.footer = footer
    done = 0
    for src in sources:
        pdf.add_page()
        pdf.set_font("F", "B", 12)
        pdf.cell(0, 8, src.name, new_x="LMARGIN", new_y="NEXT")
        names = [str(c.name) for c in src.columns]
        if not names:
            continue
        rows = []
        for i, r in enumerate(src.rows()):
            if i >= PDF_MAX_ROWS:
                if warn:
                    warn(f"{src.name}: PDF ograniczono do {PDF_MAX_ROWS} wierszy (do wydruku). "
                         "Pełne dane - wybierz Excel lub CSV.")
                break
            rows.append([_fmt(v) for v in r])
        # szerokosci kolumn wg dlugosci tresci (probka)
        sample = rows[:300]
        weights = []
        for j, n in enumerate(names):
            lens = sorted(len(r[j]) for r in sample) or [0]
            p90 = lens[int(len(lens) * 0.9)] if lens else 0
            weights.append(max(4, min(40, max(len(n), p90))))
        total = sum(weights)
        width = pdf.epw
        size = 8 if len(names) <= 10 else 7 if len(names) <= 16 else 6 if len(names) <= 24 else 5
        if len(names) > 30 and warn:
            warn(f"{src.name}: {len(names)} kolumn - w PDF będą bardzo waskie. Rozwaz Excel.")
        pdf.set_font("F", size=size)
        numeric = [c.kind in ("int", "decimal", "float") for c in src.columns]
        with pdf.table(col_widths=tuple(w / total * width for w in weights), width=width, repeat_headings=1,
                       headings_style=FontFace(emphasis="BOLD", fill_color=(225, 232, 245)),
                       line_height=size * 0.5, padding=0.8,
                       text_align=tuple("RIGHT" if n else "LEFT" for n in numeric)) as table:
            table.row(names)
            for k, r in enumerate(rows):
                table.row(r)
                done += 1
                if progress and done % 1000 == 0:
                    progress(done)
    pdf.output(str(path))
