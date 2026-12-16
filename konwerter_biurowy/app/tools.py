"""Rejestr narzędzi: opis, akceptowane pliki, opcje formularza i funkcja przetwarzająca.

Wszystkie narzędzia tabelaryczne działają według schematu:
    dowolny format wejściowy  ->  pandas.DataFrame  ->  dowolny format wyjściowy
Nowe narzędzie = nowa funkcja + wpis w build_tools(). Interfejs buduje się automatycznie.
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .config import Config, SqlTarget
from .converters import dbf_reader, excel_io, office, pdf_tools
from .converters.dbf_writer import write_dbf
from .converters.frames import from_frame, preview_rows, to_frame
from .converters.outputs import write_json, write_pdf_table
from .converters.sqlserver import SqlImporter, table_name_from_file, validate_identifier, write_sql_script
from .converters.word_out import write_docx
from .converters.tables import TableSource, is_uncertain, plain_value, write_csv, write_xlsx
from .jobs import InputFile, JobContext, UserError, safe_filename


@dataclass
class Option:
    name: str
    label: str
    type: str = "select"                 # select | tiles (duże kafelki do kliknięcia) | text | checkbox
    choices: dict[str, str] = field(default_factory=dict)
    default: Any = None
    show_if: dict[str, list[str]] = field(default_factory=dict)
    help: str = ""
    max_len: int = 200
    section: str = "wynik"               # glowne | wynik | zrodlo (zaawansowane ustawienia odczytu)
    hints: dict[str, str] = field(default_factory=dict)    # podpis pod kafelkiem
    icons: dict[str, str] = field(default_factory=dict)    # ikona kafelka
    choice_show_if: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # kafelek widoczny tylko gdy...


@dataclass
class Tool:
    id: str
    group: str
    name: str
    short: str
    description: str
    accept: list[str]
    handler: Callable[[JobContext], None]
    options: list[Option] = field(default_factory=list)
    multiple: bool = True
    ordered: bool = False                # kolejność plików ma znaczenie (łączenie PDF)
    needs_libreoffice: bool = False
    featured: bool = False
    action: str = "Przetwórz"            # napis na głównym przycisku
    icon: str = "•"
    subtitle: str = ""                   # krótki opis w menu i na stronie startowej


# ====================== formaty ======================

SOURCE_EXT = {
    "dbf": [".dbf", ".fpt", ".dbt"],
    "excel": [".xlsx", ".xlsm", ".xls", ".ods"],
    "csv": [".csv", ".txt"],
    "pdf": [".pdf"],
    "json": [".json"],
    "skan": [".png", ".jpg", ".jpeg", ".jfif", ".tif", ".tiff", ".bmp"],
}
SOURCE_LABELS = {
    "auto": "Automatycznie (wg rozszerzenia pliku)",
    "dbf": "DBF / FoxPro (.dbf + .fpt)",
    "excel": "Excel (.xlsx, .xls)",
    "csv": "CSV / TXT",
    "pdf": "PDF - tabele",
    "json": "JSON",
    "skan": "Skan / zdjęcie (OCR)",
}
TARGET_ICONS = {"xlsx": "📊", "docx": "📝", "csv": "📄", "dbf_fox": "🗃️", "dbf_vfp": "🗃️", "json": "{ }", "pdf": "🖨️",
                "sql_script": "📜", "sqlserver": "🛢️"}
TARGET_HINTS = {
    "xlsx": "do otwarcia w Excelu", "docx": "pisma ze skanu i tabele", "csv": "tekst, np. do innych programów", "dbf_fox": "FoxPro 2.x (DOS)",
    "dbf_vfp": "Visual FoxPro, z memo", "json": "dla systemów i programistów", "pdf": "tabela do wydruku",
    "sql_script": "do uruchomienia w SSMS", "sqlserver": "import prosto do bazy",
}
TARGET_SHORT = {"xlsx": "Excel", "docx": "Word", "csv": "CSV", "dbf_fox": "DBF FoxPro", "dbf_vfp": "DBF Visual FoxPro",
                "json": "JSON", "pdf": "PDF", "sql_script": "Skrypt SQL", "sqlserver": "SQL Server"}
TARGET_LABELS = {
    "xlsx": "Excel (.xlsx)",
    "docx": "Word (.docx)",
    "csv": "CSV",
    "dbf_fox": "DBF - FoxPro 2.x (DOS)",
    "dbf_vfp": "DBF - Visual FoxPro",
    "json": "JSON",
    "pdf": "PDF (tabela do wydruku)",
    "sql_script": "Skrypt SQL Server (.sql)",
    "sqlserver": "Import bezpośrednio do SQL Server",
}


def kind_of(f: InputFile) -> str | None:
    for k, exts in SOURCE_EXT.items():
        if f.ext in exts:
            return k
    return None


def source_options(lo: bool, ocr: bool = False) -> list[Option]:
    src = {k: v for k, v in SOURCE_LABELS.items() if ocr or k != "skan"}
    if not lo:
        src["excel"] = "Excel (.xlsx, .xls)"
    return [
        Option("source", "Z formatu", choices=src, default="auto", section="zrodlo",
               help="„Skan / zdjęcie (OCR)” wymusza OCR także dla PDF, gdy zwykły odczyt daje złe dane." if ocr else ""),
        Option("encoding", "Kodowanie polskich znaków (DBF)", choices={
            "auto": "Automatycznie (zalecane)", "cp852": "CP852 - DOS Latin-2 (FoxPro DOS)",
            "cp1250": "CP1250 - Windows (Visual FoxPro)", "mazovia": "Mazovia - stary polski standard DOS",
            "cp1252": "CP1252 - Windows zachodnioeuropejskie", "cp437": "CP437 - DOS USA",
            "iso8859_2": "ISO-8859-2", "utf-8": "UTF-8"}, default="auto", show_if={"source": ["dbf"]},
            help="Jeśli w podglądzie widać 'krzaczki', wybierz kodowanie ręcznie i przetwórz ponownie.",
            section="zrodlo"),
        Option("include_deleted", "Dołącz rekordy oznaczone jako usunięte", type="checkbox", default=False,
               show_if={"source": ["dbf"]}, section="zrodlo"),
        Option("sheets", "Arkusze", choices={"all": "Wszystkie", "first": "Tylko pierwszy"}, default="all",
               show_if={"source": ["excel"]}, section="zrodlo"),
        Option("has_header", "Pierwszy wiersz to nagłówki kolumn", type="checkbox", default=True,
               show_if={"source": ["excel", "csv"]}, section="zrodlo"),
        Option("in_encoding", "Kodowanie pliku CSV", choices={"auto": "Automatycznie", "utf-8": "UTF-8",
                                                             "cp1250": "Windows-1250", "cp852": "CP852 (DOS)"},
               default="auto", show_if={"source": ["csv"]}, section="zrodlo"),
        Option("in_delimiter", "Separator w pliku CSV", choices={"auto": "Automatycznie", ";": "średnik ;",
                                                                ",": "przecinek ,", "tab": "tabulator", "|": "kreska |"},
               default="auto", show_if={"source": ["csv"]}, section="zrodlo"),
        Option("detect_types", "Rozpoznawaj liczby i daty (1 234,56 / 31.12.2024)", type="checkbox", default=False,
               show_if={"source": ["csv"]}, help="Numery z zerem na początku (np. PESEL) zawsze zostają tekstem.",
               section="zrodlo"),
        Option("strategy", "Rodzaj tabel w PDF", choices={"lines": "Tabele z liniami / ramkami",
                                                         "text": "Tabele bez linii (kolumny wyrównane tekstem)"},
               default="lines", show_if={"source": ["pdf", "skan"]}, section="zrodlo"),
        Option("layout", "Tabele z kolejnych stron PDF", choices={
            "one": "Połącz w jedną tabelę (z kolumną 'Strona')", "separate": "Każda tabela osobno"},
            default="one", show_if={"source": ["pdf", "skan"]}, section="zrodlo"),
        Option("convert_numbers", "Zamieniaj liczby (1 234,56) i daty na wartości", type="checkbox", default=True,
               show_if={"source": ["pdf", "skan"]}, section="zrodlo"),
    ]


def output_options(sql_targets: list[SqlTarget], formats: list[str] | None = None,
                   one_workbook: bool = True) -> list[Option]:
    fmts = {k: TARGET_SHORT[k] for k in TARGET_LABELS if (formats is None or k in formats)}
    if not sql_targets:
        fmts.pop("sqlserver", None)
    sql = ["sql_script", "sqlserver"]
    opts = [
        Option("format", "Na jaki format zapisać?", type="tiles", choices=fmts, default="xlsx",
               hints=TARGET_HINTS, icons=TARGET_ICONS),
    ]
    if one_workbook:
        opts.append(Option("one_workbook", "Wszystkie tabele w jednym pliku Excel (osobne arkusze)", type="checkbox",
                           default=False, show_if={"format": ["xlsx"]}))
    opts += [
        Option("memo_mode", "Teksty dłuższe niż 32 767 znaków (limit komórki Excela)",
               choices={"split": "Podziel na kolejne kolumny (nic nie ginie)", "truncate": "Obetnij"},
               default="split", show_if={"format": ["xlsx"]}),
        Option("csv_delimiter", "Separator CSV", choices={";": "średnik ; (polski Excel)", ",": "przecinek ,",
                                                           "tab": "tabulator", "|": "kreska |"},
               default=";", show_if={"format": ["csv"]}),
        Option("csv_encoding", "Kodowanie CSV", choices={"utf-8-sig": "UTF-8 (zalecane)",
                                                         "cp1250": "Windows-1250 (stare programy)",
                                                         "cp852": "CP852 (programy DOS)"},
               default="utf-8-sig", show_if={"format": ["csv"]}),
        Option("decimal_comma", "Przecinek dziesiętny w liczbach (1234,56)", type="checkbox", default=True,
               show_if={"format": ["csv"]}),
        Option("dbf_encoding", "Kodowanie polskich znaków w DBF", choices={
            "auto": "Standardowe (FoxPro DOS: CP852, Visual FoxPro: CP1250)", "cp852": "CP852",
            "cp1250": "CP1250", "mazovia": "Mazovia"}, default="auto", show_if={"format": ["dbf_fox", "dbf_vfp"]}),
        Option("table_mode", "Tabele w bazie", choices={"per_file": "Osobna tabela dla każdego pliku/arkusza",
                                                        "one": "Wszystko do jednej tabeli"},
               default="per_file", show_if={"format": sql}),
        Option("table_name", "Nazwa tabeli", type="text", default="",
               help="Dla 'jednej tabeli' wymagana. Przy osobnych tabelach - opcjonalny przedrostek.",
               show_if={"format": sql}, max_len=100),
        Option("if_exists", "Jeśli tabela już istnieje", choices={"fail": "Przerwij (nic nie zmieniaj)",
                                                                  "append": "Dopisz wiersze"},
               default="fail", show_if={"format": sql}),
        Option("schema", "Schemat (dla skryptu)", type="text", default="dbo", show_if={"format": ["sql_script"]},
               max_len=100),
    ]
    if sql_targets:
        opts.append(Option("sql_target", "Docelowa baza", choices={t.name: t.name for t in sql_targets},
                           default=sql_targets[0].name, show_if={"format": ["sqlserver"]}))
    return opts


# ====================== zapis ======================

def _table_names(ctx: JobContext, sources: list[TableSource]) -> list[str]:
    o = ctx.options
    if o.get("table_mode") == "one":
        if not o.get("table_name"):
            raise UserError("Podaj nazwę tabeli docelowej.")
        name = validate_identifier(o["table_name"])
        return [name] * len(sources)
    prefix = o.get("table_name", "").strip()
    names, used = [], set()
    for s in sources:
        n = table_name_from_file((prefix + "_" if prefix else "") + s.name)
        base, k = n, 1
        while n.lower() in used:
            k += 1
            n = f"{base}_{k}"
        used.add(n.lower())
        names.append(validate_identifier(n))
    return names


def _strict(src: TableSource) -> TableSource:
    """Baza i DBF wymagaja jednego typu w kolumnie: w kolumnach tekstowych liczby/daty (z OCR) zamieniamy na tekst."""
    if not src.meta.get("mieszane"):
        return src
    text = [c.kind == "text" for c in src.columns]

    def rows():
        for r in src.rows():
            vals = [plain_value(v) for v in r]
            yield [str(v) if t and v is not None and not isinstance(v, str) else v for t, v in zip(text, vals)]
    return TableSource(src.name, src.columns, rows, src.row_count, src.meta)


def emit_tables(ctx: JobContext, groups: list[tuple[str, list[TableSource]]], p0: float = 30, p1: float = 99
                ) -> None:
    """Zapisuje tabele w wybranym formacie. groups: [(nazwa pliku wynikowego bez rozszerzenia, [tabele])]."""
    fmt = ctx.options.get("format", "xlsx")
    groups = [(g, ss) for g, ss in groups if ss]
    if not groups:
        raise UserError("Brak danych do zapisania.")
    if fmt in ("dbf_fox", "dbf_vfp", "sql_script", "sqlserver"):
        groups = [(g, [_strict(s) for s in ss]) for g, ss in groups]
    all_sources = [s for _, ss in groups for s in ss]
    total = sum((s.row_count or 0) for s in all_sources) or 1
    done_before = [0]

    def prog(n: int) -> None:
        ctx.progress(p0 + (p1 - p0) * min(1.0, (done_before[0] + n) / total),
                     f"Zapisywanie... {done_before[0] + n:,} wierszy".replace(",", " "))

    def per_table(ext: str, write: Callable[[TableSource, Path], Any]) -> None:
        for out_name, sources in groups:
            for s in sources:
                name = out_name if len(sources) == 1 else f"{out_name}_{s.name}"
                path = ctx.output_path(name + ext)
                extra = write(s, path)
                done_before[0] += s.row_count or 0
                ctx.add_output(path)
                if isinstance(extra, Path):
                    ctx.add_output(extra)   # np. plik memo .fpt obok .dbf

    if fmt == "xlsx":
        if ctx.options.get("one_workbook") and len(groups) > 1:
            groups = [("tabele", all_sources)]
        for out_name, sources in groups:
            path = ctx.output_path(out_name + ".xlsx")
            write_xlsx(sources, path, ctx.options.get("memo_mode", "split"), prog, ctx.warn)
            done_before[0] += sum(s.row_count or 0 for s in sources)
            ctx.add_output(path)
    elif fmt == "csv":
        delim = {"tab": "\t"}.get(ctx.options.get("csv_delimiter", ";"), ctx.options.get("csv_delimiter", ";"))
        per_table(".csv", lambda s, p: write_csv(s, p, delim, ctx.options.get("csv_encoding", "utf-8-sig"),
                                                 bool(ctx.options.get("decimal_comma", True)), prog, ctx.warn))
    elif fmt == "json":
        per_table(".json", lambda s, p: write_json(s, p, prog))
    elif fmt in ("dbf_fox", "dbf_vfp"):
        vfp = fmt == "dbf_vfp"
        encoding = ctx.options.get("dbf_encoding", "auto")
        if encoding == "auto":
            encoding = "cp1250" if vfp else "cp852"

        per_table(".dbf", lambda s, p: write_dbf(s, p, encoding, vfp, prog, ctx.warn))
        ctx.info(f"Zapisano DBF ({'Visual FoxPro' if vfp else 'FoxPro 2.x'}, kodowanie {encoding}). "
                 "Teksty dłuższe niż 254 znaki trafiły do pól memo (plik .fpt - trzymaj go obok .dbf).")
    elif fmt == "docx":
        for out_name, sources in groups:
            path = ctx.output_path(out_name + ".docx")
            write_docx(sources, path, prog, ctx.warn)
            done_before[0] += sum(s.row_count or 0 for s in sources)
            ctx.add_output(path)
        if any(s.meta.get("z_pdf") for s in all_sources):
            ctx.info("Do Worda zapisano tabele. Tekst spoza tabel nie jest przenoszony.")
    elif fmt == "pdf":
        for out_name, sources in groups:
            path = ctx.output_path(out_name + ".pdf")
            write_pdf_table(sources, path, out_name, prog, ctx.warn)
            done_before[0] += sum(s.row_count or 0 for s in sources)
            ctx.add_output(path)
    elif fmt == "sql_script":
        names = _table_names(ctx, all_sources)
        base = groups[0][0] if len(groups) == 1 else "import"
        path = ctx.output_path(base + ".sql")
        write_sql_script(list(zip(all_sources, names)), path, ctx.options.get("schema") or "dbo",
                         ctx.options.get("if_exists", "fail"), prog)
        ctx.add_output(path)
        ctx.info("Skrypt działa w jednej transakcji: jeśli cokolwiek się nie uda, baza wraca do stanu sprzed "
                 "uruchomienia. Uruchom go w SQL Server Management Studio na właściwej bazie.")
    elif fmt == "sqlserver":
        target: SqlTarget | None = ctx.options.get("_sql_target")
        if target is None:
            raise UserError("Nie wybrano bazy docelowej.")
        names = _table_names(ctx, all_sources)
        if_exists = ctx.options.get("if_exists", "fail")
        ctx.progress(p0, f"Łączenie z bazą {target.name}...")
        summary = []
        with SqlImporter(target) as imp:
            created: set[str] = set()
            for s, t in zip(all_sources, names):
                mode = "append" if t.lower() in created else if_exists
                n = imp.import_table(s, t, mode, prog, ctx.check_cancel)
                created.add(t.lower())
                done_before[0] += s.row_count or 0
                summary.append((s.name, t, n, s.row_count))
        from . import audit
        for src_name, t, n, expected in summary:
            ctx.info(f"Zaimportowano {_num(n)} wierszy do {target.name}: {target.schema}.{t}")
            if expected is not None and expected != n:
                ctx.warn(f"{src_name}: oczekiwano {expected} wierszy, zaimportowano {n}.")
            audit.log("import_sql", ctx.user, baza=target.name, tabela=f"{target.schema}.{t}", wierszy=n)
        ctx.info("Wszystkie dane zapisano w jednej transakcji (zatwierdzona).")
    else:
        raise UserError("Nieznany format wynikowy.")


# ====================== pliki wejściowe / ZIP ======================

def expand_zips(ctx: JobContext, allowed: set[str]) -> list[InputFile]:
    """Rozpakowuje ZIP-y (ze strażnikami przed 'bombami ZIP' i ścieżkami ../)."""
    out: list[InputFile] = []
    max_total = ctx.cfg.max_upload_bytes * 4
    for f in ctx.inputs:
        if f.ext != ".zip":
            out.append(f)
            continue
        try:
            z = zipfile.ZipFile(f.path)
        except zipfile.BadZipFile:
            raise UserError(f"{f.name}: uszkodzone archiwum ZIP.") from None
        with z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if len(infos) > 500:
                raise UserError(f"{f.name}: zbyt wiele plików w archiwum (maks. 500).")
            if sum(i.file_size for i in infos) > max_total:
                raise UserError(f"{f.name}: archiwum po rozpakowaniu jest zbyt duże.")
            dest = ctx.tmp_dir / ("zip_" + str(len(out)))
            dest.mkdir(parents=True, exist_ok=True)
            for i in infos:
                if i.flag_bits & 0x1:
                    raise UserError(f"{f.name}: archiwum zabezpieczone hasłem nie jest obsługiwane.")
                name = safe_filename(i.filename)
                if Path(name).suffix.lower() not in allowed:
                    continue
                target = dest / name
                n = 2
                while target.exists():
                    target = dest / f"{Path(name).stem}_{n}{Path(name).suffix}"
                    n += 1
                written = 0
                with z.open(i) as src, open(target, "wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        written += len(chunk)
                        if written > i.file_size + 1024 or written > max_total:
                            raise UserError(f"{f.name}: podejrzane archiwum ZIP - przerwano.")
                        dst.write(chunk)
                out.append(InputFile(name, target))
    return out


def _read_json(f: InputFile) -> TableSource:
    try:
        data = json.loads(f.path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise UserError(f"{f.name}: niepoprawny plik JSON.") from None
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) != 1:
            raise UserError(f"{f.name}: oczekiwano listy rekordów, np. [{{\"kolumna\": wartość}}, ...].")
        data = lists[0]
    if not isinstance(data, list):
        raise UserError(f"{f.name}: oczekiwano listy rekordów.")
    if data and all(isinstance(r, list) for r in data):
        rows = data
    else:
        records = [r for r in data if isinstance(r, dict)]
        df = pd.json_normalize(records, sep=".") if records else pd.DataFrame()
        names = [str(c) for c in df.columns]
        rows = [names] + [[None if (isinstance(v, float) and v != v) else
                           (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
                           for v in r] for r in df.astype(object).itertuples(index=False, name=None)]
    return excel_io.infer_table(f.stem, lambda: iter(rows), True)


def _ods_to_xlsx(ctx: JobContext, f: InputFile) -> InputFile:
    if not ctx.cfg.libreoffice_available:
        raise UserError("Pliki .ods wymagają LibreOffice na serwerze (nie skonfigurowano).")
    p = office.convert(ctx.cfg.libreoffice_path, f.path, ctx.tmp_dir / "lo_out", "xlsx", ctx.tmp_dir / "lo_prof")
    return InputFile(Path(f.name).stem + ".xlsx", p)


ALL_TABLE_EXT = {e for exts in SOURCE_EXT.values() for e in exts}


def pl(n: int, one: str, few: str, many: str) -> str:
    """Polska odmiana po liczebniku: 1 plik, 2 pliki, 5 plików."""
    if n == 1:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def _num(n: int) -> str:
    """Liczba z odstępem tysięcy (twarda spacja), np. 100 000."""
    return f"{n:,}".replace(",", " ")


def _ocr_settings(ctx: JobContext, force: bool, preview: bool) -> pdf_tools.OcrSettings:
    engine = None
    if ctx.cfg.ocr_available:
        from .converters.ocr import OcrEngine
        engine = OcrEngine(Path(ctx.cfg.ocr_path), ctx.cfg.ocr_tessdata, ctx.tmp_dir)
    elif force:
        raise UserError("Odczyt skanów (OCR) nie jest włączony na tym serwerze.")
    settings = pdf_tools.OcrSettings(engine, force, ctx.cfg.ocr_max_pages, preview)
    if not preview and ctx.options.get("format") != "sqlserver":
        from . import corrections
        settings.keep = corrections.keeper(ctx)      # obrazy stron do okna poprawiania
    return settings


def load_frames(ctx: JobContext, p0: float = 0, p1: float = 30, only_first_sheet: bool | None = None,
                max_rows: int | None = None) -> list[tuple[str, list[pd.DataFrame]]]:
    """Każdy plik wejściowy -> lista DataFrame (arkusze / tabele). Zwraca [(nazwa pliku, [df, ...])].

    max_rows - tryb podglądu: wczytuje tylko pierwsze wiersze (szybko także dla dużych plików).
    """
    o = ctx.options
    if o.get("_poprawione") is not None:
        # ponowny zapis po poprawkach z okna poprawiania - dane juz sa, plikow wejsciowych nie ma
        from . import corrections
        groups = o["_poprawione"]
        ctx.warn_many(corrections.ocr_warnings(ctx.job))
        ctx.info(o.get("_poprawki_info", "Zapisano poprawki."))
        for name, frames in groups:
            for df in frames:
                ctx.preview(name, list(df.columns), preview_rows(df))
        return groups
    files = expand_zips(ctx, ALL_TABLE_EXT)
    forced = o.get("source", "auto")  # wymuszony format: wszystkie pliki czytane jako ten typ
    memos = {f.stem.lower(): f for f in files if f.ext in (".fpt", ".dbt")}
    main_files = [f for f in files if f.ext not in (".fpt", ".dbt")]
    if not main_files:
        raise UserError("Nie znaleziono plików z danymi (dla DBF potrzebny jest plik .dbf).")
    result: list[tuple[str, list[pd.DataFrame]]] = []
    ocr = _ocr_settings(ctx, forced == "skan", max_rows is not None)
    for k, f in enumerate(main_files):
        ctx.progress(p0 + (p1 - p0) * k / len(main_files), f"Odczyt {f.name}...")
        kind = forced if forced not in (None, "auto") else kind_of(f)
        sources: list[TableSource]
        if kind == "dbf":
            d = ctx.tmp_dir / f"dbf_{k}"
            d.mkdir(parents=True, exist_ok=True)
            dbf_path = d / "tabela.dbf"
            f.path.replace(dbf_path)
            memo = memos.get(f.stem.lower())
            if memo:
                memo.path.replace(d / ("tabela" + memo.ext))
            src = dbf_reader.open_dbf(dbf_path, f.name, o.get("encoding", "auto"), bool(o.get("include_deleted")))
            m = src.meta
            ctx.info(f"{f.name}: {m['wersja']}, " + f"{m['rekordy']:,} rekordów".replace(",", " ")
                     + (f", usuniętych (pominiętych): {m['usuniete']}" if m["usuniete"] and not o.get("include_deleted") else "")
                     + (", memo: tak" if m["memo"] else "")
                     + f", kodowanie: {m['kodowanie']} ({m['kodowanie_zrodlo']})")
            for w in m["warnings"]:
                ctx.warn(w)
            sources = [src]
        elif kind in ("excel", "csv"):
            src_file = _ods_to_xlsx(ctx, f) if f.ext == ".ods" else f
            path = src_file.path
            if kind == "csv" and f.ext not in (".csv", ".txt"):
                path = path.rename(path.with_suffix(".csv"))
            first = (o.get("sheets") == "first") if only_first_sheet is None else only_first_sheet
            delim = {"tab": "\t"}.get(o.get("in_delimiter", "auto"), o.get("in_delimiter", "auto"))
            sources = excel_io.read_any(path, f.name, bool(o.get("has_header", True)), first,
                                        o.get("in_encoding", "auto"), delim, bool(o.get("detect_types")))
            for s in sources:
                if s.meta.get("kodowanie"):
                    ctx.info(f"{f.name}: kodowanie {s.meta['kodowanie']}, separator: {s.meta['separator']}, "
                             f"wierszy: {s.row_count}")
                else:
                    ctx.info(f"{f.name} / {s.name}: wierszy: {s.row_count}, kolumn: {len(s.columns)}")
        elif kind in ("pdf", "skan"):
            if f.ext not in SOURCE_EXT["pdf"] + SOURCE_EXT["skan"]:
                raise UserError(f"{f.name}: to nie jest skan ani PDF. Ustaw „Z formatu” na „Automatycznie”.")
            lo, span = p0 + (p1 - p0) * k / len(main_files), (p1 - p0) / len(main_files)
            extract = pdf_tools.extract_tables if f.ext in SOURCE_EXT["pdf"] else pdf_tools.extract_image
            sources = extract(f.path, f.name, o.get("strategy", "lines"), bool(o.get("convert_numbers", True)),
                              o.get("layout", "one") == "one",
                              lambda p, msg, lo=lo, span=span: ctx.progress(lo + span * p / 100, msg), ctx.warn, ocr)
            ctx.info(f"{f.name}: znaleziono tabel: {len(sources)}" if o.get("layout") == "separate"
                     else f"{f.name}: tabele połączone w jedną ({sources[0].row_count} wierszy)")
        elif kind == "json":
            sources = [_read_json(f)]
            ctx.info(f"{f.name}: wierszy: {sources[0].row_count}, kolumn: {len(sources[0].columns)}")
        else:
            raise UserError(f"{f.name}: nieobsługiwany typ pliku.")
        frames = []
        for s in sources:
            df = to_frame(s, max_rows)
            df.attrs["razem"] = None if s.meta.get("niepelne") else s.row_count
            parse_errors = s.meta.get("parse_errors") or {}
            for fld, n in parse_errors.items():
                ctx.warn(f"{f.name}: pole {fld} - {n} {pl(n, 'niepoprawna wartość', 'niepoprawne wartości', 'niepoprawnych wartości')}"
                        " (np. błędna data) – zapisano jako puste.")
            frames.append(df)
        if frames and max_rows is None:
            enc = frames[0].attrs.get("meta", {}).get("kodowanie")
            title = f"{f.name}" + (f" - {frames[0].attrs['nazwa']}" if len(frames) > 1 or kind == "excel" else "")
            ctx.preview(title + (f" (kodowanie {enc})" if enc and kind == "dbf" else ""),
                        list(frames[0].columns), preview_rows(frames[0]))
        result.append((f.stem, frames))
    if max_rows is None:
        from . import corrections
        corrections.save(ctx, result)
    return result


def frames_to_groups(groups: list[tuple[str, list[pd.DataFrame]]]) -> list[tuple[str, list[TableSource]]]:
    return [(name, [from_frame(df) for df in dfs]) for name, dfs in groups]


# ====================== narzędzia tabelaryczne ======================

def handle_convert(ctx: JobContext) -> None:
    groups = load_frames(ctx)
    emit_tables(ctx, frames_to_groups(groups))


def _canon_columns(frames: list[pd.DataFrame]) -> list[pd.DataFrame]:
    """Ujednolica nazwy kolumn (wielkość liter, spacje), żeby łączenie dopasowało je po nazwie."""
    canon: dict[str, str] = {}
    out = []
    for df in frames:
        ren = {}
        for c in df.columns:
            key = str(c).strip().lower()
            canon.setdefault(key, str(c).strip())
            ren[c] = canon[key]
        d = df.rename(columns=ren)
        d = d.loc[:, ~d.columns.duplicated()]
        out.append(d)
    return out


def _named_sources(groups: list[tuple[str, list[pd.DataFrame]]]) -> list[TableSource]:
    """Każda tabela osobno, nazwana od pliku (i arkusza) - np. jako arkusze jednego Excela."""
    sources = []
    for name, frames in groups:
        for df in frames:
            s = from_frame(df)
            s.name = name if len(frames) == 1 else f"{name}-{s.name}"
            sources.append(s)
    return sources


def _merge_frames(ctx: JobContext, groups: list[tuple[str, list[pd.DataFrame]]]) -> pd.DataFrame:
    """Wszystkie tabele w jedną: wiersze dopisane, kolumny dopasowane po nagłówkach."""
    parts = []
    for name, frames in groups:
        for df in frames:
            label = name if len(frames) == 1 else f"{name} / {df.attrs.get('nazwa', '')}"
            parts.append((label, df))
    frames = _canon_columns([df for _, df in parts])
    if ctx.options.get("add_source", True):
        frames = [df.assign(**{"Plik źródłowy": label}) for (label, _), df in zip(parts, frames)]
    merged = pd.concat(frames, ignore_index=True, sort=False).astype(object)
    if ctx.options.get("add_source", True):
        cols = ["Plik źródłowy"] + [c for c in merged.columns if c != "Plik źródłowy"]
        merged = merged[cols]
    if ctx.options.get("dedupe"):
        before = len(merged)
        subset = [c for c in merged.columns if c != "Plik źródłowy"]
        merged = merged.drop_duplicates(subset=subset).reset_index(drop=True)
        ctx.info(f"Usunięto duplikaty: {before - len(merged)} wierszy.")
    mixed = any((df.attrs.get("meta") or {}).get("mieszane") for _, df in parts)
    merged.attrs = {"nazwa": "Połączone", "meta": {"mieszane": True} if mixed else {}}
    ctx.info(f"Połączono tabel: {len(parts)}. Wynik: {_num(len(merged))} wierszy, {merged.shape[1]} kolumn.")
    ctx.preview("Połączone - podgląd", list(merged.columns), preview_rows(merged))
    return merged


def handle_merge(ctx: JobContext) -> None:
    groups = load_frames(ctx)
    if sum(len(f) for _, f in groups) < 2:
        raise UserError("Wybierz co najmniej 2 pliki (lub arkusze) do połączenia.")
    if ctx.options.get("merge_mode") == "sheets":
        ctx.options["format"] = "xlsx"
        ctx.options["one_workbook"] = False
        emit_tables(ctx, [("polaczone", _named_sources(groups))])
        return
    merged = _merge_frames(ctx, groups)
    emit_tables(ctx, [("polaczone", [from_frame(merged, "Połączone")])])


MULTI_TABLE_FORMATS = ["xlsx", "docx", "pdf", "sql_script", "sqlserver"]   # formaty mieszczące kilka tabel w 1 pliku


def handle_bulk(ctx: JobContext) -> None:
    """Masowy konwerter: wiele plików -> osobny plik dla każdego albo wszystko w jednym pliku."""
    mode = ctx.options.get("result_mode", "separate")
    fmt = ctx.options.get("format", "xlsx")
    groups = load_frames(ctx)
    n_tables = sum(len(f) for _, f in groups)
    name = (ctx.options.get("out_name") or "wynik").strip() or "wynik"
    n_files = len(groups)
    ctx.info(f"Wczytano {n_files} {pl(n_files, 'plik', 'pliki', 'plików')} "
             f"({n_tables} {pl(n_tables, 'tabela', 'tabele', 'tabel')}).")
    if mode == "one_table":
        merged = _merge_frames(ctx, groups)
        emit_tables(ctx, [(name, [from_frame(merged, name)])])
    elif mode == "one_file":
        if fmt not in MULTI_TABLE_FORMATS:
            raise UserError(f"Format {TARGET_SHORT.get(fmt, fmt)} nie mieści kilku tabel w jednym pliku. "
                            "Wybierz „Jedna wspólna tabela” albo „Osobny plik dla każdego”.")
        ctx.options["one_workbook"] = False
        emit_tables(ctx, [(name, _named_sources(groups))])
    else:
        ctx.options["one_workbook"] = False
        emit_tables(ctx, frames_to_groups(groups))


def handle_split(ctx: JobContext) -> None:
    mode = ctx.options.get("split_mode", "sheets")
    groups = load_frames(ctx, only_first_sheet=(mode == "column"))
    out: list[tuple[str, list[TableSource]]] = []
    if mode == "sheets":
        for name, frames in groups:
            for df in frames:
                out.append((f"{name}_{df.attrs.get('nazwa', 'arkusz')}", [from_frame(df)]))
    else:
        col = (ctx.options.get("split_column") or "").strip().lower()
        if not col:
            raise UserError("Podaj nazwę kolumny, według której dzielić.")
        for name, frames in groups:
            df = frames[0]
            match = [c for c in df.columns if str(c).strip().lower() == col]
            if not match:
                raise UserError(f"{name}: brak kolumny '{ctx.options.get('split_column')}'. "
                                f"Dostępne: {', '.join(map(str, list(df.columns)[:30]))}")
            keys = df[match[0]].map(lambda v: "" if v is None or (isinstance(v, float) and v != v) else str(v))
            if keys.nunique() > 500:
                raise UserError("Zbyt wiele różnych wartości w kolumnie (maks. 500 plików).")
            for key, part in df.groupby(keys, sort=False):
                part = part.reset_index(drop=True)
                part.attrs = dict(df.attrs)
                out.append((f"{name}_{key or 'puste'}", [from_frame(part)]))
            ctx.info(f"{name}: podzielono na {keys.nunique()} części wg kolumny {match[0]}.")
    emit_tables(ctx, out)


# ====================== PDF ======================

def handle_pdf_merge(ctx: JobContext) -> None:
    if len(ctx.inputs) < 2:
        raise UserError("Wybierz co najmniej 2 pliki PDF.")
    out = ctx.output_path((ctx.options.get("out_name") or "polaczony").removesuffix(".pdf") + ".pdf")
    pages = pdf_tools.merge([(f.path, f.name) for f in ctx.inputs], out, lambda p: ctx.progress(p, "Łączenie..."))
    ctx.add_output(out)
    n_in = len(ctx.inputs)
    ctx.info(f"Połączono {n_in} {pl(n_in, 'plik', 'pliki', 'plików')}, razem {pages} {pl(pages, 'strona', 'strony', 'stron')}.")


def handle_pdf_split(ctx: JobContext) -> None:
    mode = ctx.options.get("split_mode", "each")
    for f in ctx.inputs:
        r = pdf_tools._open(f.path, f.name)
        n = len(r.pages)
        stem = Path(f.name).stem
        if mode == "each":
            for i in range(1, n + 1):
                p = ctx.output_path(f"{stem}_str{i:03d}.pdf")
                pdf_tools.write_pages(r, [i], p)
                ctx.add_output(p)
                ctx.progress(100 * i / n)
        else:
            ranges = pdf_tools.parse_ranges(ctx.options.get("ranges", ""), n)
            if mode == "ranges":
                for a, b in ranges:
                    p = ctx.output_path(f"{stem}_str{a}-{b}.pdf" if a != b else f"{stem}_str{a}.pdf")
                    pdf_tools.write_pages(r, list(range(a, b + 1)), p)
                    ctx.add_output(p)
            else:
                pages = [i for a, b in ranges for i in range(a, b + 1)]
                p = ctx.output_path(f"{stem}_wybrane.pdf")
                pdf_tools.write_pages(r, pages, p)
                ctx.add_output(p)
        ctx.info(f"{f.name}: {n} {pl(n, 'strona', 'strony', 'stron')}.")


def handle_pdf_rotate(ctx: JobContext) -> None:
    angle = int(ctx.options.get("angle", "90"))
    for f in ctx.inputs:
        r = pdf_tools._open(f.path, f.name)
        spec = (ctx.options.get("pages") or "").strip()
        pages = None
        if spec:
            pages = {i for a, b in pdf_tools.parse_ranges(spec, len(r.pages)) for i in range(a, b + 1)}
        p = ctx.output_path(f"{Path(f.name).stem}_obrocony.pdf")
        pdf_tools.rotate(r, p, angle, pages)
        ctx.add_output(p)


def handle_office_pdf(ctx: JobContext) -> None:
    if not ctx.cfg.libreoffice_available:
        raise UserError("Ta funkcja wymaga LibreOffice na serwerze.")
    for k, f in enumerate(ctx.inputs):
        ctx.progress(100 * k / len(ctx.inputs), f"Konwersja {f.name}...")
        p = office.convert(ctx.cfg.libreoffice_path, f.path, ctx.tmp_dir / f"lo_{k}", "pdf", ctx.tmp_dir / "lo_prof")
        dst = ctx.output_path(Path(f.name).stem + ".pdf")
        p.replace(dst)
        ctx.add_output(dst)


# ====================== rejestr ======================

def build_tools(cfg: Config) -> list[Tool]:
    sql = cfg.sql_targets
    lo = cfg.libreoffice_available
    ocr = cfg.ocr_available
    table_in = sorted(ALL_TABLE_EXT - ({".ods"} if not lo else set())
                      - (set(SOURCE_EXT["skan"]) if not ocr else set())) + [".zip"]
    src_opts = source_options(lo, ocr)
    tools = [
        Tool("konwerter", "Konwersja", "Konwerter plików", "Konwerter plików",
             "Zamień plik na inny format, np. DBF z FoxPro na Excel"
             + (" albo skan na Excel (OCR na tym serwerze, bez internetu)" if ocr else "")
             + ". Polskie znaki w DBF są rozpoznawane automatycznie.",
             table_in, handle_convert, [*src_opts, *output_options(sql)], featured=True, action="Konwertuj",
             icon="⇄", subtitle="jeden plik → inny format"),
        Tool("masowy", "Konwersja", "Masowy konwerter", "Masowy konwerter",
             "Wrzuć wiele plików naraz (albo ZIP) i zdecyduj: osobny plik wynikowy dla każdego, jedna wspólna "
             "tabela albo wszystko w jednym pliku (np. każdy plik jako osobny arkusz Excela).",
             table_in, handle_bulk,
             [Option("result_mode", "Co zrobić z wieloma plikami?", type="tiles", choices={
                 "separate": "Osobny plik dla każdego", "one_table": "Jedna wspólna tabela",
                 "one_file": "Jeden plik, osobne arkusze"},
                 hints={"separate": "np. 10 × DBF → 10 × Excel (w ZIP)",
                        "one_table": "wiersze ze wszystkich plików razem",
                        "one_file": "każdy plik na osobnym arkuszu"},
                 icons={"separate": "🗂️", "one_table": "🧩", "one_file": "📚"},
                 default="separate", section="glowne"),
              Option("add_source", "Dodaj kolumnę z nazwą pliku źródłowego", type="checkbox", default=True,
                     show_if={"result_mode": ["one_table"]}, section="glowne"),
              Option("dedupe", "Usuń powtórzone wiersze (duplikaty)", type="checkbox", default=False,
                     show_if={"result_mode": ["one_table"]}, section="glowne"),
              Option("out_name", "Nazwa pliku wynikowego", type="text", default="wynik", max_len=100,
                     show_if={"result_mode": ["one_table", "one_file"]}, section="glowne"),
              *src_opts,
              *[(Option(**{**o.__dict__, "choice_show_if": {k: {"result_mode": ["separate", "one_table"]}
                                                            for k in o.choices if k not in MULTI_TABLE_FORMATS}})
                 if o.name == "format" else o) for o in output_options(sql, one_workbook=False)]],
             featured=True, action="Konwertuj wszystko", icon="⧉", subtitle="wiele plików naraz"),
        Tool("polacz_tabele", "Tabele", "Połącz tabele (wiele plików w jeden)", "Połącz tabele",
             "Wiele plików (Excel, CSV, DBF, JSON...) w jedną tabelę - kolumny dopasowane po nagłówkach - "
             "albo każdy plik jako osobny arkusz.",
             table_in, handle_merge,
             [Option("merge_mode", "Jak połączyć?", type="tiles",
                     choices={"rows": "Jedna tabela", "sheets": "Osobne arkusze Excela"},
                     hints={"rows": "wiersze dopisane pod sobą", "sheets": "każdy plik na swoim arkuszu"},
                     icons={"rows": "🧩", "sheets": "📚"}, default="rows", section="glowne"),
              Option("add_source", "Dodaj kolumnę z nazwą pliku źródłowego", type="checkbox", default=True,
                     show_if={"merge_mode": ["rows"]}, section="glowne"),
              Option("dedupe", "Usuń powtórzone wiersze (duplikaty)", type="checkbox", default=False,
                     show_if={"merge_mode": ["rows"]}, section="glowne"),
              *src_opts, *output_options(sql)], ordered=True, action="Połącz", icon="🧩",
             subtitle="wiele tabel w jedną"),
        Tool("podziel_tabele", "Tabele", "Podziel tabelę", "Podziel tabelę",
             "Każdy arkusz do osobnego pliku albo podział wierszy według wartości kolumny "
             "(np. osobny plik dla każdego działu).", table_in, handle_split,
             [Option("split_mode", "Jak podzielić?", type="tiles",
                     choices={"column": "Według kolumny", "sheets": "Każdy arkusz osobno"},
                     hints={"column": "np. osobny plik dla każdego działu", "sheets": "arkusze Excela → pliki"},
                     icons={"column": "✂️", "sheets": "📑"}, default="column", section="glowne"),
              Option("split_column", "Nazwa kolumny", type="text", default="", show_if={"split_mode": ["column"]},
                     help="Wpisz nagłówek kolumny, np. DZIAL. Nagłówki zobaczysz w „Podglądzie danych”.",
                     section="glowne"),
              *src_opts, *output_options(sql, ["xlsx", "docx", "csv", "dbf_fox", "dbf_vfp", "json", "pdf"])],
             action="Podziel", icon="✂️", subtitle="jedna tabela na kilka plików"),
        Tool("pdf_merge", "PDF", "Połącz PDF", "Połącz PDF", "Kilka plików PDF w jeden, w wybranej kolejności.",
             [".pdf"], handle_pdf_merge,
             [Option("out_name", "Nazwa pliku wynikowego", type="text", default="polaczony", max_len=100,
                     section="glowne")],
             ordered=True, action="Połącz PDF", icon="📎", subtitle="kilka PDF w jeden"),
        Tool("pdf_split", "PDF", "Podziel PDF / wyciągnij strony", "Podziel PDF",
             "Każda strona osobno, wybrane zakresy jako osobne pliki albo wybrane strony w jednym pliku.",
             [".pdf"], handle_pdf_split,
             [Option("split_mode", "Co zrobić?", type="tiles",
                     choices={"each": "Każda strona osobno", "ranges": "Zakresy osobno",
                              "extract": "Wybrane strony"},
                     hints={"each": "1 strona = 1 plik", "ranges": "np. 1-3 i 4-6 → 2 pliki",
                            "extract": "wybrane strony w 1 pliku"},
                     icons={"each": "📄", "ranges": "🗂️", "extract": "✂️"}, default="each", section="glowne"),
              Option("ranges", "Strony", type="text", default="", help="np. 1-3, 5, 8-",
                     show_if={"split_mode": ["ranges", "extract"]}, section="glowne")],
             action="Podziel PDF", icon="✂️", subtitle="strony do osobnych plików"),
        Tool("pdf_rotate", "PDF", "Obróć strony PDF", "Obróć PDF", "Obrót wszystkich lub wybranych stron.",
             [".pdf"], handle_pdf_rotate,
             [Option("angle", "O ile obrócić?", type="tiles",
                     choices={"90": "90° w prawo", "180": "180°", "270": "90° w lewo"},
                     icons={"90": "↻", "180": "⟲", "270": "↺"}, default="90", section="glowne"),
              Option("pages", "Strony (puste = wszystkie)", type="text", default="", help="np. 1, 3-4",
                     section="glowne")],
             action="Obróć", icon="↻", subtitle="obrót stron"),
    ]
    if lo:
        tools.append(Tool("office_pdf", "PDF", "Word / Excel → PDF", "Word/Excel → PDF",
                          "Dokumenty biurowe do PDF z zachowaniem wyglądu (LibreOffice).",
                          [".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".odp"],
                          handle_office_pdf, [], needs_libreoffice=True, action="Zamień na PDF", icon="🖨️",
                          subtitle="dokumenty do PDF"))
    return tools


def validate_options(tool: Tool, raw: dict[str, str], cfg: Config, user_groups: frozenset, dev: bool) -> dict:
    """Przyjmuje tylko znane opcje i dozwolone wartości (nic spoza listy nie przejdzie dalej)."""
    out: dict[str, Any] = {}
    for o in tool.options:
        v = raw.get(o.name)
        if o.type == "checkbox":
            out[o.name] = v in ("1", "on", "true") if v is not None else False
        elif o.type in ("select", "tiles"):
            out[o.name] = v if v in o.choices else o.default
        else:
            v = (v if v is not None else (o.default or "")).strip()
            if len(v) > o.max_len:
                raise UserError(f"Pole '{o.label}' jest za długie.")
            out[o.name] = v
    if out.get("format") == "sqlserver":
        t = next((t for t in cfg.sql_targets if t.name == out.get("sql_target")), None)
        if t is None or (t.allowed_group and t.allowed_group.lower() not in user_groups and not dev):
            raise UserError("Brak uprawnień do wybranej bazy danych.")
        out["_sql_target"] = t
    return out


def allowed_targets(cfg: Config, user_groups: frozenset, dev: bool) -> list[str]:
    return [t.name for t in cfg.sql_targets
            if not t.allowed_group or dev or t.allowed_group.lower() in user_groups]


def preview_files(ctx: JobContext, max_rows: int = 100) -> dict:
    """Podgląd wgranych plików: pierwsze wiersze każdej tabeli + informacje o odczycie (kodowanie itp.)."""
    from .jobs import preview_cell
    groups = load_frames(ctx, max_rows=max_rows)
    tables = []
    for name, frames in groups:
        for df in frames:
            meta = df.attrs.get("meta", {}) or {}
            tables.append({
                "plik": name, "nazwa": df.attrs.get("nazwa", name),
                "kolumny": [str(c) for c in df.columns],
                "wiersze": [[preview_cell(v, 300) for v in r] for r in preview_rows(df, max_rows)],
                "razem": df.attrs.get("razem") if df.attrs.get("razem") is not None
                else (len(df) if len(df) < max_rows and not meta.get("niepelne") else None),
                "niepewne": [[i, j] for i, r in enumerate(preview_rows(df, max_rows))
                             for j, v in enumerate(r) if is_uncertain(v)],
                "kodowanie": meta.get("kodowanie"), "kodowanie_zrodlo": meta.get("kodowanie_zrodlo"),
                "dbf": "wersja" in meta,
            })
    if any((df.attrs.get("meta") or {}).get("niepelne") for _, fs in groups for df in fs):
        ctx.warn("OCR: podgląd skanu pokazuje tylko pierwszą stronę. Przy konwersji odczytane będą wszystkie.")
    return {"tabele": tables, "informacje": ctx.job.infos, "ostrzezenia": ctx.job.warnings}
