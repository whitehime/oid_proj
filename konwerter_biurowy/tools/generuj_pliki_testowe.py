"""Generuje FIKCYJNE pliki testowe do katalogu pliki_testowe/.

    python -m tools.generuj_pliki_testowe

Wszystkie dane (nazwiska, PESEL, kwoty) sa losowe i zmyslone.
"""
from __future__ import annotations

import datetime as dt
import random
import struct
import zipfile
from decimal import Decimal
from pathlib import Path

import app.converters.encodings  # noqa: F401  (rejestruje kodek Mazovia)

OUT = Path(__file__).resolve().parent.parent / "pliki_testowe"
rnd = random.Random(2024)

NAZWISKA = ["Kowalska", "Nowak", "Wiśniewski", "Wójcik", "Kamińska", "Lewandowski", "Zieliński", "Szymańska",
            "Woźniak", "Dąbrowski", "Kozłowska", "Jankowski", "Mazur", "Kwiatkowska", "Krawczyk", "Piotrowski",
            "Grabowska", "Pawłowski", "Michalska", "Królikowski", "Żółkiewska", "Łęcki", "Ślusarczyk", "Źrebiec"]
IMIONA = ["Anna", "Józef", "Łukasz", "Małgorzata", "Żaneta", "Grzegorz", "Agnieszka", "Paweł", "Ewelina",
          "Krzysztof", "Bożena", "Ścibor", "Jędrzej", "Michał", "Urszula", "Zdzisław"]
DZIALY = ["Księgowość", "Kadry i płace", "Sprzedaż", "Logistyka", "Zarząd", "Obsługa klienta"]
MIASTA = ["Łódź", "Kraków", "Gdańsk", "Wrocław", "Poznań", "Białystok", "Częstochowa", "Zielona Góra", "Kielce"]
ZDANIA = ["Pracownik przeszedł szkolenie BHP.", "Zaświadczenie lekarskie ważne do końca roku.",
          "Wniosek o urlop wypoczynkowy złożony w terminie.", "Zmiana stanowiska od następnego miesiąca.",
          "Uwaga: sprawdzić rozliczenie nadgodzin za ostatni kwartał.", "Umowa przedłużona na czas nieokreślony.",
          "Dokumenty źródłowe przekazane do archiwum zakładowego.", "Żądanie korekty deklaracji - pilne!"]


def fake_pesel(born: dt.date) -> str:
    y, m = born.year, born.month + (20 if born.year >= 2000 else 0)
    digits = f"{y % 100:02d}{m:02d}{born.day:02d}{rnd.randint(0, 9999):04d}"
    w = [1, 3, 7, 9, 1, 3, 7, 9, 1, 3]
    c = (10 - sum(int(d) * w[i] for i, d in enumerate(digits)) % 10) % 10
    return digits + str(c)


# ---------------------------------------------------------------- DBF + FPT

class FptWriter:
    def __init__(self, blocksize: int = 64):
        self.bs = blocksize
        self.data = bytearray(512)

    def add(self, payload: bytes, typ: int = 1) -> int:
        if not payload:
            return 0
        while len(self.data) % self.bs:
            self.data.append(0)
        block = len(self.data) // self.bs
        self.data += struct.pack(">II", typ, len(payload)) + payload
        return block

    def save(self, path: Path) -> None:
        while len(self.data) % self.bs:
            self.data.append(0)
        nxt = len(self.data) // self.bs
        self.data[0:4] = struct.pack(">I", nxt)
        self.data[6:8] = struct.pack(">H", self.bs)
        path.write_bytes(bytes(self.data))


def write_dbf(path: Path, fields: list[tuple], rows: list[list], encoding: str, cp_mark: int,
              vfp: bool = False, deleted: set[int] | None = None) -> None:
    """fields: (nazwa, typ, dlugosc, miejsca_dziesietne). Typy: C N D L M (+ I T Y w VFP)."""
    deleted = deleted or set()
    has_memo = any(f[1] == "M" for f in fields)
    fpt = FptWriter() if has_memo else None
    fields = [(n, t, (4 if vfp else 10) if t == "M" else ln, dec) for n, t, ln, dec in fields]
    rec_len = 1 + sum(f[2] for f in fields)
    header_len = 32 + 32 * len(fields) + 1 + (263 if vfp else 0)
    version = 0x30 if vfp else (0xF5 if has_memo else 0x03)
    today = dt.date.today()
    hdr = struct.pack("<BBBBIHH", version, today.year - 1900, today.month, today.day, len(rows), header_len, rec_len)
    hdr += b"\0" * 16 + bytes([0x02 if (vfp and has_memo) else 0, cp_mark]) + b"\0\0"
    out = bytearray(hdr)
    offset = 1
    for name, typ, ln, dec in fields:
        d = name.encode("ascii").ljust(11, b"\0") + typ.encode("ascii") + struct.pack("<I", offset)
        d += bytes([ln, dec, 0]) + b"\0" * 13
        out += d
        offset += ln
    out += b"\r"
    if vfp:
        out += b"\0" * 263
    for i, row in enumerate(rows):
        rec = bytearray(b"*" if i in deleted else b" ")
        for (name, typ, ln, dec), v in zip(fields, row):
            if typ == "C":
                b = ("" if v is None else str(v)).encode(encoding)[:ln].ljust(ln, b" ")
            elif typ == "N":
                b = (b" " * ln) if v is None else (f"{v:>{ln}.{dec}f}" if dec else f"{int(v):>{ln}d}").encode()[:ln]
            elif typ == "D":
                b = v.encode() if isinstance(v, str) else (b" " * 8 if v is None else v.strftime("%Y%m%d").encode())
            elif typ == "L":
                b = b"?" if v is None else (b"T" if v else b"F")
            elif typ == "M":
                blk = fpt.add(v.encode(encoding)) if v else 0
                b = struct.pack("<I", blk) if vfp else (f"{blk:>10d}".encode() if blk else b" " * 10)
            elif typ == "I":
                b = struct.pack("<i", v or 0)
            elif typ == "Y":
                b = struct.pack("<q", int(Decimal(str(v or 0)) * 10000))
            elif typ == "T":
                if v is None:
                    b = b"\0" * 8
                else:
                    jd = v.toordinal() + 1721425
                    ms = ((v.hour * 60 + v.minute) * 60 + v.second) * 1000
                    b = struct.pack("<ii", jd, ms)
            else:
                raise ValueError(typ)
            assert len(b) == ln, (name, len(b), ln)
            rec += b
        out += rec
    out += b"\x1a"
    path.write_bytes(bytes(out))
    if fpt:
        fpt.save(path.with_suffix(".fpt"))


def memo_text(i: int) -> str:
    return " ".join(rnd.choice(ZDANIA) for _ in range(rnd.randint(1, 4))) + f"\r\nNotatka nr {i}: ąćęłńóśźż ĄĆĘŁŃÓŚŹŻ"


def people(n: int) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        born = dt.date(rnd.randint(1955, 2003), rnd.randint(1, 12), rnd.randint(1, 28))
        out.append({"id": i, "nazwisko": rnd.choice(NAZWISKA), "imie": rnd.choice(IMIONA), "pesel": fake_pesel(born),
                    "dzial": rnd.choice(DZIALY), "zatr": dt.date(rnd.randint(1995, 2024), rnd.randint(1, 12), rnd.randint(1, 28)),
                    "pensja": round(rnd.uniform(4300, 18500), 2), "aktywny": rnd.random() > 0.15,
                    "miasto": rnd.choice(MIASTA)})
    return out


def gen_dbf() -> None:
    fields = [("ID", "N", 6, 0), ("NAZWISKO", "C", 30, 0), ("IMIE", "C", 20, 0), ("PESEL", "C", 11, 0),
              ("DZIAL", "C", 20, 0), ("DATA_ZATR", "D", 8, 0), ("PENSJA", "N", 10, 2), ("AKTYWNY", "L", 1, 0),
              ("UWAGI", "M", 10, 0)]
    ppl = people(60)
    rows = [[p["id"], p["nazwisko"], p["imie"], p["pesel"], p["dzial"], p["zatr"], p["pensja"], p["aktywny"],
             memo_text(p["id"]) if p["id"] % 3 else None] for p in ppl]
    # bardzo dlugie memo (wiecej niz miesci komorka Excela - 32 767 znakow)
    rows[4][8] = "Historia zmian kadrowych. " + " ".join(ZDANIA * 700)
    rows[7][5] = "20231345"  # celowo bledna data - aplikacja ma to zglosic, a nie sie wywrocic
    write_dbf(OUT / "dbf" / "pracownicy_foxpro_cp852.dbf", fields, rows, "cp852", 0x64, deleted={10, 11})

    # Brak znacznika strony kodowej (0x00) - typowy przypadek "trzeba najpierw otworzyc w FoxPro"
    kfields = [("KOD", "C", 8, 0), ("NAZWA", "C", 50, 0), ("MIASTO", "C", 25, 0), ("NIP", "C", 13, 0),
               ("LIMIT", "N", 12, 2), ("OPIS", "M", 10, 0)]
    krows = []
    for i in range(1, 41):
        krows.append([f"K{i:05d}", f"{rnd.choice(['PHU', 'Spółdzielnia', 'Zakład', 'Przedsiębiorstwo'])} "
                      f"{rnd.choice(NAZWISKA)} sp. z o.o.", rnd.choice(MIASTA),
                      f"{rnd.randint(100, 999)}-{rnd.randint(100, 999)}-{rnd.randint(10, 99)}-{rnd.randint(10, 99)}",
                      round(rnd.uniform(1000, 250000), 2), "Współpraca od lat. Płatność przelewem, termin 14 dni."
                      if i % 2 else None])
    write_dbf(OUT / "dbf" / "kontrahenci_bez_strony_kodowej.dbf", kfields, krows, "cp852", 0x00)
    write_dbf(OUT / "dbf" / "klienci_mazovia.dbf", kfields, krows, "mazovia", 0x00)

    # Visual FoxPro: CP1250, typy I, Y, T, memo binarne-indeksowe
    vfields = [("NR", "I", 4, 0), ("NUMER_FV", "C", 20, 0), ("KONTRAHENT", "C", 60, 0), ("KWOTA", "Y", 8, 0),
               ("WYSTAWIONO", "T", 8, 0), ("ZAPLACONO", "L", 1, 0), ("TRESC", "M", 4, 0)]
    vrows = []
    for i in range(1, 31):
        vrows.append([i, f"FV/{i:04d}/2024", krows[i % len(krows)][1], round(rnd.uniform(50, 99999), 2),
                      dt.datetime(2024, rnd.randint(1, 12), rnd.randint(1, 28), rnd.randint(7, 17), rnd.randint(0, 59)),
                      rnd.random() > 0.3, "Pozycje faktury:\r\n1. Usługa księgowa – 1 szt.\r\n2. Doradztwo podatkowe"])
    write_dbf(OUT / "dbf" / "faktury_visual_foxpro_cp1250.dbf", vfields, vrows, "cp1250", 0xC8, vfp=True)

    # duzy plik: 100 000 rekordow
    big = []
    ppl = people(2000)
    for i in range(100_000):
        p = ppl[i % 2000]
        big.append([i + 1, p["nazwisko"], p["imie"], p["pesel"], p["dzial"], p["zatr"],
                    round(rnd.uniform(4300, 18500), 2), p["aktywny"], rnd.choice(ZDANIA) if i % 4 == 0 else None])
    write_dbf(OUT / "dbf" / "rejestr_duzy_100k.dbf", fields, big, "cp852", 0x64)

    with zipfile.ZipFile(OUT / "dbf" / "pracownicy_w_zipie.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "dbf" / "pracownicy_foxpro_cp852.dbf", "pracownicy.dbf")
        z.write(OUT / "dbf" / "pracownicy_foxpro_cp852.fpt", "pracownicy.fpt")


# ---------------------------------------------------------------- Excel / CSV

def gen_excel() -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    ppl = people(120)
    wb = Workbook()
    ws = wb.active
    ws.title = "Lista płac"
    hdr = ["Lp.", "Nazwisko", "Imię", "PESEL", "Dział", "Data zatrudnienia", "Wynagrodzenie brutto", "Aktywny"]
    ws.append(hdr)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F5FBF")
    for p in ppl:
        ws.append([p["id"], p["nazwisko"], p["imie"], p["pesel"], p["dzial"], p["zatr"], p["pensja"],
                   "tak" if p["aktywny"] else "nie"])
    ws["D3"].value = "02270803628"  # PESEL z zerem na poczatku - ma zostac tekstem
    ws2 = wb.create_sheet("Działy")
    ws2.append(["Dział", "Kierownik", "Budżet 2025"])
    for d in DZIALY:
        ws2.append([d, f"{rnd.choice(IMIONA)} {rnd.choice(NAZWISKA)}", rnd.randint(50, 900) * 1000])
    (OUT / "excel").mkdir(parents=True, exist_ok=True)
    wb.save(OUT / "excel" / "lista_plac_2_arkusze.xlsx")

    # dwa pliki do laczenia - kolumny w innej kolejnosci
    for name, dzial, order in [("dzial_ksiegowosc.xlsx", "Księgowość", ["Nazwisko", "Imię", "Miasto", "Kwota"]),
                               ("dzial_sprzedaz.xlsx", "Sprzedaż", ["Imię", "Nazwisko", "Kwota", "Miasto"])]:
        wb = Workbook()
        ws = wb.active
        ws.title = dzial
        ws.append(order)
        for p in people(25):
            rec = {"Nazwisko": p["nazwisko"], "Imię": p["imie"], "Miasto": p["miasto"], "Kwota": p["pensja"]}
            ws.append([rec[k] for k in order])
        wb.save(OUT / "excel" / name)

    # CSV w Windows-1250 ze srednikiem i polskim formatem liczb
    lines = ["Kod;Nazwa;Miasto;Saldo;Data ostatniej wpłaty"]
    for i in range(1, 51):
        saldo = f"{rnd.uniform(-5000, 90000):,.2f}".replace(",", " ").replace(".", ",")
        lines.append(f"K{i:04d};\"{rnd.choice(['PHU', 'Zakład'])} {rnd.choice(NAZWISKA)}; oddział {rnd.choice(MIASTA)}\";"
                     f"{rnd.choice(MIASTA)};{saldo};{rnd.randint(1, 28):02d}.{rnd.randint(1, 12):02d}.2024")
    (OUT / "excel" / "kontrahenci_windows1250.csv").write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1250"))


# ---------------------------------------------------------------- PDF

def gen_pdf() -> None:
    from fpdf import FPDF
    font = Path("C:/Windows/Fonts/arial.ttf")
    fontb = Path("C:/Windows/Fonts/arialbd.ttf")
    (OUT / "pdf").mkdir(parents=True, exist_ok=True)

    def new_pdf():
        pdf = FPDF()
        pdf.add_font("Arial", "", str(font))
        pdf.add_font("Arial", "B", str(fontb))
        pdf.set_font("Arial", size=10)
        return pdf

    pdf = new_pdf()
    pdf.add_page()
    pdf.set_font("Arial", "B", 14)
    pdf.cell(0, 10, "Zestawienie należności – stan na 31.12.2024 (dane fikcyjne)", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Arial", size=9)
    rows = [["Lp.", "Kontrahent", "Miasto", "NIP", "Kwota [zł]", "Termin"]]
    for i in range(1, 71):
        kw = f"{rnd.uniform(100, 250000):,.2f}".replace(",", " ").replace(".", ",")
        rows.append([str(i), f"{rnd.choice(['PHU', 'Zakład', 'Spółka'])} {rnd.choice(NAZWISKA)}", rnd.choice(MIASTA),
                     f"{rnd.randint(100, 999)}{rnd.randint(1000000, 9999999)}", kw,
                     f"{rnd.randint(1, 28):02d}.{rnd.randint(1, 12):02d}.2025"])
    with pdf.table(col_widths=(10, 55, 30, 28, 28, 22), text_align=("RIGHT", "LEFT", "LEFT", "LEFT", "RIGHT", "CENTER"),
                   repeat_headings=1) as t:
        for r in rows:
            row = t.row()
            for v in r:
                row.cell(v)
    pdf.output(str(OUT / "pdf" / "zestawienie_naleznosci_tabela.pdf"))

    for k in (1, 2):
        pdf = new_pdf()
        for page in range(1, 4):
            pdf.add_page()
            pdf.set_font("Arial", "B", 16)
            pdf.cell(0, 12, f"Dokument {k} – strona {page}", new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Arial", size=11)
            pdf.multi_cell(0, 6, " ".join(ZDANIA * 3))
        pdf.output(str(OUT / "pdf" / f"dokument_{k}_3_strony.pdf"))


# ---------- skany (obrazy stron, bez warstwy tekstowej) - do testow OCR ----------

def fake_nip(r: random.Random) -> str:
    while True:
        d = [r.randint(1, 9)] + [r.randint(0, 9) for _ in range(8)]
        k = sum(a * b for a, b in zip(d, (6, 5, 7, 2, 3, 4, 5, 6, 7))) % 11
        if k < 10:
            return "".join(map(str, d + [k]))


SKAN_HEADER = ["Lp.", "Nazwisko", "Imię", "PESEL", "NIP", "Kwota", "Data"]


def scan_rows(n: int, seed: int) -> list[list[str]]:
    """Tresc skanu (dane fikcyjne; PESEL i NIP z poprawna suma kontrolna)."""
    r = random.Random(seed)
    out = []
    for i in range(1, n + 1):
        born = dt.date(r.randint(1955, 2004), r.randint(1, 12), r.randint(1, 28))
        out.append([str(i), r.choice(NAZWISKA), r.choice(IMIONA), fake_pesel(born), fake_nip(r),
                    f"{r.uniform(100, 99999):,.2f}".replace(",", " ").replace(".", ","),
                    f"{r.randint(1, 28):02d}.{r.randint(1, 12):02d}.2025"])
    return out


def gen_scans() -> None:
    import csv
    import io

    import numpy as np
    import pypdfium2
    from fpdf import FPDF
    from PIL import Image, ImageFilter

    out = OUT / "skany"
    out.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(7)

    def page_images(rows, borders: bool, dpi: int):
        pdf = FPDF()
        pdf.add_font("Arial", "", "C:/Windows/Fonts/arial.ttf")
        pdf.add_font("Arial", "B", "C:/Windows/Fonts/arialbd.ttf")
        pdf.add_page()
        pdf.set_font("Arial", "B", 13)
        pdf.cell(0, 10, "Lista wypłat – rok 2025 (dane fikcyjne)", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Arial", size=9)
        with pdf.table(col_widths=(9, 33, 26, 30, 28, 26, 24), repeat_headings=1,
                       borders_layout="ALL" if borders else "NONE") as t:
            for rr in [SKAN_HEADER] + rows:
                row = t.row()
                for v in rr:
                    row.cell(v)
        doc = pypdfium2.PdfDocument(bytes(pdf.output()))
        return [doc[i].render(scale=dpi / 72, grayscale=True).to_pil().convert("L") for i in range(len(doc))]

    def degrade(img, angle: float, sigma: float, quality: int):
        """Jak ze skanera: lekko krzywo, rozmycie, szum, szary papier, kompresja JPEG."""
        img = img.rotate(angle, Image.BICUBIC, fillcolor=255).filter(ImageFilter.GaussianBlur(0.7))
        a = np.asarray(img, dtype=np.float32) * 0.9 + 12
        a = np.clip(a + noise.normal(0, sigma, a.shape), 0, 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "JPEG", quality=quality)
        return Image.open(io.BytesIO(buf.getvalue()))

    def wzor(name, rows):
        with open(out / name, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows([SKAN_HEADER] + rows)

    rows = scan_rows(60, 1)
    imgs = [degrade(im, ang, 9, 70) for im, ang in zip(page_images(rows, True, 300), (0.8, -0.6, 0.4))]
    imgs[0].save(out / "skan_lista_wyplat.pdf", "PDF", resolution=300, save_all=True, append_images=imgs[1:])
    wzor("skan_lista_wyplat_WZOR.csv", rows)

    rows = scan_rows(30, 2)
    degrade(page_images(rows, False, 300)[0], -0.5, 9, 70).save(out / "skan_tabela_bez_ramek.pdf", "PDF", resolution=300)
    wzor("skan_tabela_bez_ramek_WZOR.csv", rows)

    rows = scan_rows(25, 3)
    degrade(page_images(rows, True, 200)[0], 1.2, 12, 60).save(out / "skan_200dpi.jpg", quality=60, dpi=(200, 200))
    wzor("skan_200dpi_WZOR.csv", rows)
    degrade(page_images(rows, True, 300)[0], 0.3, 9, 70).rotate(180).save(out / "skan_do_gory_nogami.png")


PISMO = [
    "Notatka ze spotkania (dane fikcyjne)", "",
    "3 marca 2025 r.:",
    "• omówienie harmonogramu remontu świetlicy na parterze budynku;",
    "• przekazanie kluczy do magazynu pracownikowi działu technicznego;",
    "• sprawdzenie stanu gaśnic oraz oznakowania dróg ewakuacyjnych;",
    "• zgłoszenie usterki oświetlenia w korytarzu na pierwszym piętrze.",
    "5 marca 2025 r.:",
    "• zamówienie farb, pędzli i folii ochronnej u stałego dostawcy;",
    "• uzgodnienie terminu dostawy z kierownikiem magazynu;",
    "• przygotowanie ogłoszenia o czasowym zamknięciu świetlicy;",
    "• wywieszenie ogłoszenia na tablicy przy wejściu głównym.",
    "Działania podjęte przed rozpoczęciem prac",
    "• zabezpieczenie mebli oraz sprzętu komputerowego przed zakurzeniem;",
    "• przeniesienie książek i gier planszowych do sali numer dwanaście;",
    "• odłączenie zasilania w pomieszczeniach objętych remontem;",
    "• wykonanie dokumentacji fotograficznej ścian i podłóg.",
    "10 marca 2025 r.:",
    "• rozpoczęcie malowania ścian w kolorze jasnożółtym;",
    "• wymiana zużytych listew przypodłogowych i gniazdek;",
    "• kontrola postępu robót przez inspektora nadzoru;",
    "• sporządzenie protokołu częściowego odbioru wykonanych prac.",
    "14 marca 2025 r.:",
    "• końcowe sprzątanie pomieszczeń po zakończeniu remontu;",
    "• podpisanie protokołu odbioru bez żadnych zastrzeżeń.",
]


def gen_zdjecie() -> None:
    """Zdjecie pisma zrobione telefonem: kartka lezy na boku, jest pod katem, wygieta, z cieniem, na ciemnym tle."""
    import numpy as np
    import pypdfium2
    from fpdf import FPDF
    from PIL import Image, ImageFilter

    out = OUT / "skany"
    out.mkdir(parents=True, exist_ok=True)
    pdf = FPDF()
    pdf.add_font("TimesPL", "", "C:/Windows/Fonts/times.ttf")
    pdf.add_page()
    pdf.set_font("TimesPL", size=13)
    for ln in PISMO:
        pdf.cell(0, 9.2, ("      " if ln.startswith("•") else "") + ln, new_x="LMARGIN", new_y="NEXT")
    doc = pypdfium2.PdfDocument(bytes(pdf.output()))
    page = np.asarray(doc[0].render(scale=200 / 72, grayscale=True).to_pil().convert("L"), dtype=np.float32)
    ph, pw = page.shape
    H, W = int(ph * 1.12), int(pw * 1.15)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    u = (xx - 0.07 * W) / (0.86 * W)                              # 0..1 w poprzek kartki
    v = (yy - 0.05 * H) / (0.9 * H)
    v = v + (u - 0.5) * (0.07 * v - 0.03) + 0.018 * np.sin(3 * u)  # zbieznosc i wygiecie linii
    sx, sy = u * pw, v * ph
    ok = (sx >= 0) & (sx < pw - 1) & (sy >= 0) & (sy < ph - 1)
    paper = page[np.clip(sy, 0, ph - 1).astype(int), np.clip(sx, 0, pw - 1).astype(int)]
    light = 0.78 - 0.25 * (xx / W) * (1 - yy / H)                 # cien w rogu
    rng2 = np.random.default_rng(11)
    img = np.where(ok, (paper * 0.75 + 55) * light, 45 + 12 * np.sin(xx / 9) * np.sin(yy / 13))
    img = np.clip(img + rng2.normal(0, 5, img.shape), 0, 255).astype(np.uint8)
    im = Image.fromarray(img).filter(ImageFilter.GaussianBlur(0.7)).rotate(-90, expand=True)
    im.resize((2000, int(2000 * im.height / im.width)), Image.LANCZOS).save(out / "zdjecie_pisma.jfif", "JPEG", quality=80)
    (out / "zdjecie_pisma_WZOR.txt").write_text("\n".join(x for x in PISMO if x), encoding="utf-8")


def gen_zdjecie_tabeli() -> None:
    """Zdjecie tabeli telefonem: kartka pod katem (perspektywa), na boku, z cieniem, na ciemnym tle."""
    import numpy as np
    from PIL import Image, ImageFilter

    out = OUT / "skany"
    page = Image.open(out / "skan_do_gory_nogami.png").rotate(180).convert("L")
    p = np.asarray(page, dtype=np.float32)
    ph, pw = p.shape
    H, W = int(ph * 1.15), int(pw * 1.2)
    corners = [(0.10 * W, 0.06 * H), (0.92 * W, 0.07 * H), (0.93 * W, 0.97 * H), (0.12 * W, 0.95 * H)]
    a, b = [], []
    for (x, y), (u, v) in zip(corners, [(0, 0), (pw, 0), (pw, ph), (0, ph)]):
        a += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        b += [u, v]
    h = np.linalg.solve(np.array(a), np.array(b))
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    d = h[6] * xx + h[7] * yy + 1
    u, v = (h[0] * xx + h[1] * yy + h[2]) / d, (h[3] * xx + h[4] * yy + h[5]) / d
    ok = (u >= 0) & (u < pw - 1) & (v >= 0) & (v < ph - 1)
    paper = p[np.clip(v, 0, ph - 1).astype(int), np.clip(u, 0, pw - 1).astype(int)]
    img = np.where(ok, (paper * 0.75 + 55) * (0.8 - 0.25 * (xx / W) * (1 - yy / H)), 40 + 10 * np.sin(xx / 7))
    img = np.clip(img + np.random.default_rng(3).normal(0, 5, img.shape), 0, 255).astype(np.uint8)
    im = Image.fromarray(img).filter(ImageFilter.GaussianBlur(0.8)).rotate(90, expand=True)
    im.resize((2400, round(2400 * im.height / im.width)), Image.LANCZOS).save(out / "zdjecie_tabeli.jpg", quality=85)


if __name__ == "__main__":
    (OUT / "dbf").mkdir(parents=True, exist_ok=True)
    gen_dbf()
    gen_excel()
    gen_pdf()
    gen_scans()
    gen_zdjecie()
    gen_zdjecie_tabeli()
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            print(f"{p.relative_to(OUT)}  ({p.stat().st_size // 1024} KB)")
