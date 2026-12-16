"""Zapis do Worda (.docx) bez dodatkowych bibliotek: plik .docx to ZIP z dokumentem XML.

Pismo (tekst odczytany ze skanu lub PDF) -> akapity; tabela -> tabela Worda.
Wartosci niepewne po OCR sa podswietlone na zolto, tak jak w Excelu.
"""
from __future__ import annotations

import datetime as dt
import re
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from xml.sax.saxutils import escape

from .tables import TableSource, display_value, is_uncertain, plain_value, weak_spans

DOCX_MAX_ROWS = 5000
_BAD_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")

_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>"""
_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>"""
_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="pl-PL"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="100" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style></w:styles>"""
_HEAD = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>"""


def _text(v: Any) -> str:
    v = display_value(plain_value(v))
    if v is None:
        return ""
    if isinstance(v, bool):
        return "tak" if v else "nie"
    if isinstance(v, dt.datetime):
        return v.strftime("%d.%m.%Y %H:%M") if (v.hour, v.minute, v.second) != (0, 0, 0) else v.strftime("%d.%m.%Y")
    if isinstance(v, dt.date):
        return v.strftime("%d.%m.%Y")
    if isinstance(v, (float, Decimal)):
        return f"{v:,.2f}".replace(",", "\u00a0").replace(".", ",")
    return str(v)


def _run(text: str, yellow: bool = False, bold: bool = False, size: int = 0) -> str:
    pr = ("<w:b/>" if bold else "") + (f'<w:sz w:val="{size * 2}"/>' if size else "") + (
        '<w:highlight w:val="yellow"/>' if yellow else "")
    text = escape(_BAD_XML.sub("", text))
    parts = re.split(r"\r\n|\r|\n", text)
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{p}</w:t>' for p in parts)
    return f"<w:r>{f'<w:rPr>{pr}</w:rPr>' if pr else ''}{body}</w:r>"


def _marked(value: Any, text: str, prefix: str = "", size: int = 0) -> str:
    """Tekst z podswietlonymi tylko niepewnymi fragmentami (slowami)."""
    if not is_uncertain(value):
        return _run(prefix + text, size=size)
    spans = weak_spans(value) if isinstance(plain_value(value), str) else [(0, len(text))]
    shift = len(str(plain_value(value))) - len(str(plain_value(value)).lstrip())   # tekst byl przyciety
    out, pos = _run(prefix, size=size) if prefix else "", 0
    for a, b in sorted((max(0, a - shift), min(len(text), b - shift)) for a, b in spans):
        if b <= pos:
            continue
        a = max(a, pos)
        if a > pos:
            out += _run(text[pos:a], size=size)
        out += _run(text[a:b], True, size=size)
        pos = b
    if pos < len(text):
        out += _run(text[pos:], size=size)
    return out


def _par(runs: str, pr: str = "") -> str:
    return f"<w:p>{f'<w:pPr>{pr}</w:pPr>' if pr else ''}{runs}</w:p>"


_BREAK = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
_BULLET = '<w:ind w:left="426" w:hanging="284"/>'


def _is_prose(src: TableSource) -> bool:
    return bool(src.meta.get("pismo")) and any(c.name == "Tekst" for c in src.columns)


def _prose(src: TableSource, out: Callable[[str], None]) -> None:
    """Linie tekstu -> akapity. Linia zaczynajaca sie mala litera jest dalszym ciagiem poprzedniej."""
    names = [c.name for c in src.columns]
    page_col = names.index("Strona") if "Strona" in names else None
    text_col = names.index("Tekst")
    page = None
    runs, last, bullet = "", "", False

    def flush() -> None:
        nonlocal runs
        if runs:
            out(_par(runs, _BULLET if bullet else ""))
        runs = ""

    for row in src.rows():
        value = row[text_col]
        text = _text(value).strip()
        if page_col is not None and row[page_col] != page:
            if page is not None:
                flush()
                out(_BREAK)
                last = ""
            page = row[page_col]
        if not text:
            continue
        is_item = text.startswith("• ")
        follows = bool(runs) and not is_item and text[0].islower() and last[-1:] not in (".", ":", ";", "!", "?")
        if follows:
            runs += _marked(value, text, "" if last.endswith("-") else " ")
        else:
            flush()
            bullet = is_item
            runs = _marked(value, text)
        last = text
    flush()


def _table(src: TableSource, out: Callable[[str], None], width: int, title: bool,
           tick: Callable[[int], None], warn: Callable[[str], None] | None) -> None:
    names = [str(c.name) for c in src.columns]
    if title:
        out(_par(_run(src.name, bold=True, size=13)))
    if not names:
        return
    sample = []
    for i, r in enumerate(src.rows()):
        if i >= 200:
            break
        sample.append([len(_text(v)) for v in r])
    weights = [max(4, min(45, max([len(n)] + [r[j] for r in sample if j < len(r)]))) for j, n in enumerate(names)]
    widths = [max(300, int(width * w / sum(weights))) for w in weights]
    size = 10 if len(names) <= 6 else 9 if len(names) <= 10 else 7
    border = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
                     for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out(f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{border}</w:tblBorders>'
        '<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>'
        + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>")

    def cell(j: int, runs: str, extra: str = "", right: bool = False) -> str:
        return (f'<w:tc><w:tcPr><w:tcW w:w="{widths[j]}" w:type="dxa"/>{extra}</w:tcPr>'
                + _par(runs, '<w:spacing w:after="0"/>' + ('<w:jc w:val="right"/>' if right else "")) + "</w:tc>")

    shade = '<w:shd w:val="clear" w:color="auto" w:fill="E1E8F5"/>'
    out("<w:tr><w:trPr><w:tblHeader/></w:trPr>"
        + "".join(cell(j, _run(n, bold=True, size=size), shade) for j, n in enumerate(names)) + "</w:tr>")
    numeric = [c.kind in ("int", "decimal", "float") for c in src.columns]
    for i, r in enumerate(src.rows()):
        if i >= DOCX_MAX_ROWS:
            if warn:
                warn(f"{src.name}: w Wordzie zapisano pierwsze {DOCX_MAX_ROWS} wierszy. "
                     "Pełne dane – wybierz Excel lub CSV.")
            break
        out("<w:tr><w:trPr><w:cantSplit/></w:trPr>"
            + "".join(cell(j, _marked(v, _text(v), size=size), right=numeric[j])
                      for j, v in enumerate(r[:len(names)])) + "</w:tr>")
        tick(i + 1)
    out("</w:tbl>")
    out(_par(""))


def write_docx(sources: list[TableSource], path: Path, progress: Callable[[int], None] | None = None,
               warn: Callable[[str], None] | None = None) -> None:
    tabular = [s for s in sources if not _is_prose(s)]
    landscape = any(len(s.columns) > 6 for s in tabular)
    pw, ph = (16838, 11906) if landscape else (11906, 16838)      # A4 w 1/20 punktu
    margin = 850 if landscape else 1134
    done = [0]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/styles.xml", _STYLES)
        with z.open("word/document.xml", "w", force_zip64=True) as f:
            def out(xml: str) -> None:
                f.write(xml.encode("utf-8"))

            def tick(n: int) -> None:
                if progress and n % 500 == 0:
                    progress(done[0] + n)

            out(_HEAD)
            for k, s in enumerate(sources):
                if k:
                    out(_BREAK)
                if _is_prose(s):
                    _prose(s, out)
                else:
                    _table(s, out, pw - 2 * margin, len(sources) > 1, tick, warn)
                done[0] += s.row_count or 0
            out(f'<w:sectPr><w:pgSz w:w="{pw}" w:h="{ph}"' + (' w:orient="landscape"' if landscape else "")
                + f'/><w:pgMar w:top="{margin}" w:right="{margin}" w:bottom="{margin}" w:left="{margin}" '
                  'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
