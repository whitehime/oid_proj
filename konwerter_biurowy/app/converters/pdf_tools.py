"""Narzedzia PDF: laczenie, dzielenie, wyciaganie stron, tabele z PDF do Excela."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from ..jobs import UserError
from .excel_io import infer_table, parse_polish_value
from .tables import TableSource, is_uncertain, mark_uncertain, plain_value


def _open(path: Path, name: str):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        r = PdfReader(str(path))
        if r.is_encrypted:
            try:
                if not r.decrypt(""):
                    raise UserError(f"{name}: plik jest zabezpieczony hasłem.")
            except Exception:  # noqa: BLE001
                raise UserError(f"{name}: plik jest zabezpieczony hasłem.") from None
        _ = len(r.pages)
        return r
    except UserError:
        raise
    except (PdfReadError, ValueError, OSError):
        raise UserError(f"{name}: plik PDF jest uszkodzony lub niepoprawny.") from None


def parse_ranges(spec: str, page_count: int) -> list[tuple[int, int]]:
    """'1-3, 5, 8-' -> [(1,3),(5,5),(8,N)]; numeracja od 1."""
    spec = (spec or "").replace(" ", "").replace(";", ",")
    if not spec:
        raise UserError("Podaj zakres stron, np. 1-3, 5, 8-")
    out = []
    for part in spec.split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)?(-)?(\d+)?", part)
        if not m or (not m.group(1) and not m.group(3)):
            raise UserError(f"Niepoprawny zakres stron: '{part}'. Przykład: 1-3, 5, 8-")
        a = int(m.group(1)) if m.group(1) else 1
        b = int(m.group(3)) if m.group(3) else (page_count if m.group(2) else a)
        if a < 1 or b > page_count or a > b:
            raise UserError(f"Zakres '{part}' wykracza poza dokument (liczba stron: {page_count}).")
        out.append((a, b))
    return out


def merge(inputs: list[tuple[Path, str]], out: Path, progress: Callable[[float], None]) -> int:
    from pypdf import PdfWriter
    w = PdfWriter()
    total = 0
    for i, (p, name) in enumerate(inputs):
        r = _open(p, name)
        w.append(r)
        total += len(r.pages)
        progress(100 * (i + 1) / len(inputs))
    with open(out, "wb") as f:
        w.write(f)
    return total


def write_pages(reader, pages: list[int], out: Path) -> None:
    from pypdf import PdfWriter
    w = PdfWriter()
    for p in pages:
        w.add_page(reader.pages[p - 1])
    with open(out, "wb") as f:
        w.write(f)


def rotate(reader, out: Path, angle: int, pages: set[int] | None) -> None:
    from pypdf import PdfWriter
    w = PdfWriter()
    for i, page in enumerate(reader.pages, start=1):
        if pages is None or i in pages:
            page.rotate(angle)
        w.add_page(page)
    with open(out, "wb") as f:
        w.write(f)


Progress = Callable[[float, str], None]


class OcrSettings:
    """Ustawienia odczytu skanow. engine=None - OCR niedostepny na serwerze."""

    def __init__(self, engine=None, force: bool = False, max_pages: int = 100, preview: bool = False):
        self.engine, self.force, self.max_pages, self.preview = engine, force, max_pages, preview
        self.partial = False       # podglad: odczytano tylko czesc stron
        self.keep = None           # funkcja zapisujaca obraz strony (do okna poprawiania) -> jego numer
        self.images: dict[tuple[str, int], int] = {}


PREVIEW_OCR_PAGES = 1


def _ocr_pages(images, name: str, total: int, strategy: str, ocr: OcrSettings, progress: Progress):
    """images: [(nr strony, funkcja zwracajaca obraz)] -> ([(nr, wiersze)], [(nr, linie tekstu)])."""
    from . import ocr as ocr_mod
    if len(images) > ocr.max_pages:
        raise UserError(f"{name}: skan ma {len(images)} stron do odczytu, a limit to {ocr.max_pages}. "
                        "Podziel plik na mniejsze (narzędzie „Podziel PDF”).")
    if ocr.preview and len(images) > PREVIEW_OCR_PAGES:
        images, ocr.partial = images[:PREVIEW_OCR_PAGES], True
    tables, texts = [], []
    for k, (no, get) in enumerate(images):
        progress(100 * k / len(images), f"Odczyt skanu (OCR): {name} – strona {no} z {total}...")
        found, is_table, page = ocr_mod.read_page(get(), ocr.engine, strategy == "text")
        if ocr.keep is not None:
            ocr.images[(name, no)] = ocr.keep(page)
        (tables if is_table else texts).extend((no, t) for t in found)
    return tables, texts


def _same_header(a: list, b: list) -> bool:
    if a == b:
        return True
    from difflib import SequenceMatcher
    if len(a) != len(b):
        return False
    return SequenceMatcher(None, " ".join(map(str, a)).lower(), " ".join(map(str, b)).lower()).ratio() >= 0.85


def _build(name: str, tables: list[tuple[int, list[list]]], texts: list[tuple[int, list[list]]], ocr_pages: set[int],
           convert_numbers: bool, one_sheet: bool, ocr: OcrSettings, warn: Callable[[str], None]) -> list[TableSource]:
    from . import ocr as ocr_mod
    prose = False
    if texts and tables:
        nums = ", ".join(str(n) for n, _ in texts[:20])
        warn(f"{name}: na stronach {nums} nie znaleziono tabeli – pominięto.")
    elif texts:
        # sam tekst, bez tabeli: jedna kolumna, linia pod linia
        tables = [(n, [["Tekst"]] + rows) for n, rows in texts]
        prose, convert_numbers = True, False       # pismo zostaje dokladnie takie, jak odczytano
        warn(f"{name}: nie znaleziono tabeli – zapisano tekst linia po linii."
             + (" Pojedyncze nieczytelne znaki spoza tekstu (tło zdjęcia, cienie) pominięto." if ocr_pages else ""))

    bad_numbers = uncertain = cells = unread = 0
    meta: dict = {"pismo": prose, "z_pdf": not prose}
    if ocr_pages:
        meta = {"mieszane": True, "ocr": True, "niepelne": ocr.partial, "pismo": prose, "z_pdf": not prose}
        for n, rows in tables:
            if n in ocr_pages:
                head = next((r for m, t in tables for r in t[:1] if len(r) == len(rows[0])), rows[0])
                own = _same_header(rows[0], head)
                bad_numbers += ocr_mod.check_numbers(head, rows[1:] if own else rows)
                for r in rows:
                    cells += sum(1 for v in r if v)
                    uncertain += sum(1 for v in r if is_uncertain(v))
                    unread += sum(1 for v in r if v == ocr_mod.UNREAD)
        warn(f"OCR: {name} – dane odczytano ze skanu ({cells} komórek). Porównaj wynik z oryginałem, "
             "zwłaszcza kwoty i numery: OCR może się pomylić także w komórkach, których nie oznaczył.")
        if uncertain > 0.25 * max(1, cells):
            warn(f"OCR: {name} – SKAN JEST ZBYT SŁABY: {100 * uncertain // cells}% komórek jest niepewnych lub nieczytelnych. "
                 "Nie używaj tego wyniku – zeskanuj dokument ponownie w jakości 300 dpi.")
        if uncertain:
            warn(f"OCR: {name} – niepewne komórki: {uncertain}"
                 + (f" (w tym PESEL/NIP z błędną sumą kontrolną: {bad_numbers})" if bad_numbers else "")
                 + (f", w tym nieodczytane („???”): {unread}" if unread else "")
                 + ". W podglądzie i w pliku Excel lub Word są zaznaczone na żółto.")

    def conv(v):
        out = parse_polish_value(v) if convert_numbers and isinstance(v, str) else (v or None)
        if isinstance(out, str) and out == v:
            return v                        # tekst bez zmian - zostaja oznaczenia niepewnych slow
        return mark_uncertain(out) if is_uncertain(v) and not is_uncertain(out) else out

    stem = Path(name).stem
    images = {p: ocr.images[(name, p)] for p, _ in tables if (name, p) in ocr.images}

    def located(rows_by_page: list[tuple[int, list]]) -> dict:
        """meta dla okna poprawiania: gdzie na ktorej stronie lezy kazdy wiersz danych."""
        if not images:
            return dict(meta)
        pos = [[p, *r.y] if getattr(r, "y", None) and p in images else None for p, r in rows_by_page]
        return dict(meta, pozycje=pos, obrazy={str(p): i for p, i in images.items()})

    if one_sheet:
        # wszystkie tabele jedna pod druga, z kolumna "Strona"; naglowek z pierwszej tabeli
        first_header = tables[0][1][0]
        data_rows = [(page_no, r) for k, (page_no, rows) in enumerate(tables) for j, r in enumerate(rows)
                     if not (j == 0 and (k == 0 or _same_header(r, first_header)))]

        def raw():
            yield ["Strona"] + [plain_value(h) for h in first_header]
            for k, (page_no, rows) in enumerate(tables):
                for j, r in enumerate(rows):
                    if j == 0 and (k == 0 or _same_header(r, first_header)):
                        continue  # powtorzony naglowek na kolejnych stronach
                    yield [page_no] + [conv(v) for v in r]
        return [infer_table(stem, raw, True, located(data_rows))]
    out = []
    for k, (page_no, rows) in enumerate(tables, start=1):
        def raw(rows=rows):
            yield [plain_value(h) for h in rows[0]]
            for r in rows[1:]:
                yield [conv(v) for v in r]
        out.append(infer_table(f"Str{page_no}_tab{k}", raw, True, located([(page_no, r) for r in rows[1:]])))
    return out


def extract_tables(path: Path, name: str, strategy: str, convert_numbers: bool, one_sheet: bool,
                   progress: Progress, warn: Callable[[str], None], ocr: OcrSettings | None = None
                   ) -> list[TableSource]:
    """Tabele z PDF. Strony-skany (bez warstwy tekstowej) odczytuje lokalny OCR, jesli jest dostepny."""
    import pdfplumber
    ocr = ocr or OcrSettings()
    settings = None
    if strategy == "text":
        settings = {"vertical_strategy": "text", "horizontal_strategy": "text"}
    tables: list[tuple[int, list[list]]] = []
    scanned: list[int] = []
    plain: list[tuple[int, list[list]]] = []      # zwykly tekst stron - gdyby w calym PDF nie bylo tabel
    try:
        pdf = pdfplumber.open(str(path))
    except Exception:  # noqa: BLE001
        raise UserError(f"{name}: nie można otworzyć PDF (uszkodzony lub zabezpieczony hasłem).") from None
    with pdf:
        n = len(pdf.pages)
        for i, page in enumerate(pdf.pages, start=1):
            progress(0 if ocr.force else 20 * i / n, f"Odczyt {name}...")
            if ocr.force:
                scanned.append(i)
                continue
            found = []
            for t in (page.extract_tables(settings) if settings else page.extract_tables()):
                rows = [[(c or "").replace("\n", " ").strip() for c in row] for row in t]
                rows = [r for r in rows if any(r)]
                if rows:
                    found.append((i, rows))
            area = float(page.width * page.height) or 1.0
            image = max((abs((im["x1"] - im["x0"]) * (im["bottom"] - im["top"])) / area for im in page.images), default=0)
            no_text = not page.chars and (page.images or page.curves or page.rects)
            # skan = brak tekstu, albo obraz na wiekszosc strony i zadnej tabeli w warstwie tekstowej
            if no_text or (image > 0.5 and not found):
                scanned.append(i)
            else:
                tables += found
                if not tables and page.chars:
                    lines = [ln.strip() for ln in (page.extract_text() or "").splitlines() if ln.strip()]
                    if lines:
                        plain.append((i, [["• " + ln.lstrip("•").strip()] if ln.startswith("•") else [ln] for ln in lines]))
            page.flush_cache()
    texts: list[tuple[int, list[list]]] = []
    if scanned and ocr.engine is not None:
        from . import ocr as ocr_mod
        images = [(i, lambda i=i: ocr_mod.pdf_page_image(path, i)) for i in scanned]
        t2, texts = _ocr_pages(images, name, n, strategy, ocr, lambda p, m: progress(20 + 0.8 * p, m))
        tables = sorted(tables + t2, key=lambda t: t[0])
    elif scanned:
        warn(f"{name}: strony {', '.join(map(str, scanned[:20]))} to skany, a odczyt skanów (OCR) "
             "nie jest włączony na tym serwerze.")
    if not tables and plain:
        texts = sorted(texts + plain, key=lambda t: t[0])
    if not tables and not texts:
        hint = " Spróbuj trybu 'tekst (tabele bez linii)'." if strategy != "text" and not scanned else ""
        raise UserError(f"{name}: nie znaleziono tabel.{hint}")
    return _build(name, tables, texts, set(scanned), convert_numbers, one_sheet, ocr, warn)


def extract_image(path: Path, name: str, strategy: str, convert_numbers: bool, one_sheet: bool,
                  progress: Progress, warn: Callable[[str], None], ocr: OcrSettings) -> list[TableSource]:
    """Tabela ze skanu / zdjecia (PNG, JPG, TIFF) - lokalny OCR."""
    from itertools import islice

    from . import ocr as ocr_mod
    if ocr.engine is None:
        raise UserError(f"{name}: odczyt skanów (OCR) nie jest włączony na tym serwerze.")
    n = ocr_mod.image_page_count(path, name)
    images = [(i, lambda i=i: next(islice(ocr_mod.image_pages(path, name), i - 1, None))) for i in range(1, n + 1)]
    tables, texts = _ocr_pages(images, name, n, strategy, ocr, progress)
    if not tables and not texts:
        raise UserError(f"{name}: OCR nie znalazł na obrazie żadnego tekstu.")
    return _build(name, tables, texts, set(range(1, n + 1)), convert_numbers, one_sheet, ocr, warn)
