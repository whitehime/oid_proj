"""OCR skanow - calkowicie lokalny (program Tesseract uruchamiany na tym serwerze).

Nic nie jest wysylane na zewnatrz: obraz strony trafia do Tesseracta przez stdin, a wynik wraca przez stdout.
Na wszelki wypadek katalog TEMP procesu wskazuje na katalog zadania (kasowany zaraz po przetworzeniu).

Przebieg dla strony: obraz -> wyprostowanie -> wykrycie linii tabeli -> OCR -> slowa rozlozone do komorek.
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from ..jobs import UserError
from .tables import is_uncertain, mark_uncertain, with_prefix

IMAGE_EXT = [".png", ".jpg", ".jpeg", ".jfif", ".tif", ".tiff", ".bmp"]
DPI = 300
PAGE_WIDTH = 2480            # szerokosc A4 przy 300 dpi
MAX_PIXELS = 40_000_000      # ochrona przed "bombami" graficznymi
UNREAD = "???"               # w komorce jest druk, ale OCR nic nie odczytal
LOW_CONF = 75                # ponizej tej pewnosci (0-100) komorka jest oznaczana jako niepewna
# Ile procesow Tesseracta naraz na calym serwerze - zeby OCR jednej osoby nie zatkal aplikacji innym.
_SLOTS = threading.BoundedSemaphore(max(2, (os.cpu_count() or 2) - 1))
_PDFIUM_LOCK = threading.Lock()   # pdfium nie jest bezpieczny wielowatkowo
Image.MAX_IMAGE_PIXELS = 120_000_000


@dataclass
class Word:
    text: str
    conf: float
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> int:
        return self.y1 - self.y0


# ---------------- Tesseract ----------------

class OcrEngine:
    def __init__(self, exe: Path, tessdata: Path, tmp_dir: Path, lang: str = "pol", timeout: int = 180):
        self.exe, self.tessdata, self.tmp_dir, self.lang, self.timeout = exe, tessdata, tmp_dir, lang, timeout
        _load_dictionary(tessdata / "pol_slowa.txt.gz")

    def _run(self, img: Image.Image, args: list[str]) -> str:
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=1)
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "PATH")}
        env |= {"TEMP": str(self.tmp_dir), "TMP": str(self.tmp_dir), "OMP_THREAD_LIMIT": "1"}
        cmd = [str(self.exe), "stdin", "stdout", "--tessdata-dir", str(self.tessdata), "--dpi", str(DPI), *args]
        try:
            with _SLOTS:
                r = subprocess.run(cmd, input=buf.getvalue(), capture_output=True, timeout=self.timeout, env=env,
                                   cwd=str(self.tmp_dir), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise UserError("Odczyt strony przez OCR trwał zbyt długo i został przerwany.") from None
        except OSError:
            raise UserError("Nie można uruchomić programu OCR (Tesseract) na serwerze.") from None
        if r.returncode != 0:
            err = r.stderr.decode("utf-8", errors="replace").lower()
            if "too small" in err or "empty page" in err:
                return ""              # pusty / bardzo maly fragment - nic do odczytania
            raise UserError("Program OCR (Tesseract) zgłosił błąd przy odczycie strony.")
        return r.stdout.decode("utf-8", errors="replace")

    def words(self, img: Image.Image, psm: int = 6, dx: int = 0, dy: int = 0) -> list[Word]:
        tsv = self._run(img, ["-l", self.lang, "--psm", str(psm), "-c", "tessedit_create_tsv=1"])
        out = []
        for line in tsv.splitlines()[1:]:
            c = line.split("\t", 11)
            if len(c) < 12 or c[0] != "5" or not c[11].strip():
                continue
            x, y, w, h = (int(v) for v in c[6:10])
            out.append(Word(c[11].strip(), float(c[10]), x + dx, y + dy, x + w + dx, y + h + dy))
        return out

    def orientation(self, img: Image.Image) -> int:
        """O ile stopni (zgodnie z zegarem) obrocic strone, zeby tekst byl poziomo. 0 gdy nie wiadomo."""
        try:
            txt = self._run(img, ["-l", "osd", "--psm", "0"])
        except UserError:
            return 0     # za malo tekstu, zeby rozpoznac kierunek
        rot = re.search(r"Rotate:\s*(\d+)", txt)
        conf = re.search(r"Orientation confidence:\s*([\d.]+)", txt)
        return int(rot.group(1)) if rot and conf and float(conf.group(1)) >= 2 else 0


# ---------------- wczytywanie obrazow ----------------

def pdf_page_image(path: Path, page_no: int) -> Image.Image:
    import pypdfium2 as pdfium
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            page = doc[page_no - 1]
            w, h = page.get_size()
            scale = min(DPI / 72, (MAX_PIXELS / max(1.0, w * h)) ** 0.5)
            return page.render(scale=scale, grayscale=True).to_pil().convert("L")
        finally:
            doc.close()


def _frames(im: Image.Image) -> int:
    # tylko TIFF ma prawdziwe strony; zdjecia JPG z telefonu miewaja w srodku dodatkowe miniatury
    return getattr(im, "n_frames", 1) if im.format == "TIFF" else 1


def image_pages(path: Path, name: str) -> Iterator[Image.Image]:
    """Strony pliku graficznego (TIFF moze miec wiele stron)."""
    try:
        im = Image.open(path, formats=["PNG", "JPEG", "TIFF", "BMP"])
        for i in range(_frames(im)):
            im.seek(i)
            g = ImageOps.exif_transpose(im)
            if g.has_transparency_data:       # przezroczyste tlo PNG (np. zrzut ekranu) = biala kartka, nie czarna
                g = g.convert("RGBA")
                g = Image.alpha_composite(Image.new("RGBA", g.size, "white"), g)
            g = g.convert("L")
            if g.width * g.height > MAX_PIXELS:
                k = (MAX_PIXELS / (g.width * g.height)) ** 0.5
                g = g.resize((int(g.width * k), int(g.height * k)), Image.LANCZOS)
            yield g
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise UserError(f"{name}: nie można otworzyć obrazu (uszkodzony lub nieobsługiwany).") from None


def image_page_count(path: Path, name: str) -> int:
    try:
        with Image.open(path, formats=["PNG", "JPEG", "TIFF", "BMP"]) as im:
            return _frames(im)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise UserError(f"{name}: nie można otworzyć obrazu (uszkodzony lub nieobsługiwany).") from None


# ---------------- przygotowanie obrazu ----------------

def _normalize(img: Image.Image) -> Image.Image:
    """Wyrownanie tla (cienie, szare papiery) i skali do ok. 300 dpi."""
    short = min(img.size)
    if short < PAGE_WIDTH * 0.8:
        k = min(3.0, PAGE_WIDTH / short)
        img = img.resize((int(img.width * k), int(img.height * k)), Image.LANCZOS)
    small = img.resize((max(1, img.width // 16), max(1, img.height // 16)), Image.BOX)
    bg = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3)).resize(img.size, Image.BILINEAR)
    a = np.asarray(img, dtype=np.float32) / np.maximum(np.asarray(bg, dtype=np.float32), 40) * 255
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def _ink(gray: np.ndarray) -> np.ndarray:
    """Maska 'atramentu' (prog Otsu)."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    w = np.cumsum(hist)
    m = np.cumsum(hist * np.arange(256))
    wb, wf = w, w[-1] - w
    with np.errstate(divide="ignore", invalid="ignore"):
        between = wb * wf * (m / wb - (m[-1] - m) / wf) ** 2
    t = int(np.nanargmax(between)) if np.isfinite(between).any() else 128
    return gray <= min(t, 200)


def _deskew_angle(gray: Image.Image) -> float:
    ink = _ink(np.asarray(gray))
    k = max(1, gray.width // 800)
    h, w = (ink.shape[0] // k) * k, (ink.shape[1] // k) * k
    small = ink[:h, :w].reshape(h // k, k, w // k, k).any(axis=(1, 3))
    im = Image.fromarray((small * 255).astype(np.uint8))

    def score(a: float) -> float:
        p = np.asarray(im.rotate(a, Image.NEAREST), dtype=np.float32).sum(axis=1)
        return float(((p[1:] - p[:-1]) ** 2).sum())

    best = max(np.arange(-5, 5.01, 0.5), key=score)
    return float(max(np.arange(best - 0.4, best + 0.41, 0.1), key=score))


def _straighten(img: Image.Image) -> Image.Image:
    a = _deskew_angle(img)
    if abs(a) >= 0.1:
        img = img.rotate(a, Image.BICUBIC, fillcolor=255)
    return img


def _background(img: Image.Image) -> tuple[np.ndarray, int, float]:
    """Maska tla zdjecia (ciemne obszary polaczone z krawedzia zdjecia) w malej skali."""
    k = max(1, min(img.size) // 150)
    small = img.resize((max(1, img.width // k), max(1, img.height // k)), Image.BOX).filter(ImageFilter.MaxFilter(5))
    a = np.asarray(small, dtype=np.float32)
    dark = a < 0.5 * float(np.percentile(a, 75))
    seen = np.zeros_like(dark)
    seen[0], seen[-1], seen[:, 0], seen[:, -1] = dark[0], dark[-1], dark[:, 0], dark[:, -1]
    while True:
        grown = _spread(_spread(seen, 1, 0), 1, 1) & dark
        if grown.sum() == seen.sum():
            break
        seen = grown
    return seen, k, float(np.percentile(a, 75))


def _page_corners(bg: np.ndarray) -> np.ndarray | None:
    """Rogi kartki (lg, pg, pd, ld) w malej skali - tylko gdy cala kartka jest na zdjeciu i ma ksztalt czworokata."""
    paper = ~bg
    ys, xs = np.nonzero(paper)
    if len(xs) < 0.15 * bg.size or len(xs) > 0.97 * bg.size:
        return None
    pts = np.stack([xs, ys], axis=1).astype(np.float64)
    s, d = pts[:, 0] + pts[:, 1], pts[:, 0] - pts[:, 1]
    quad = np.array([pts[s.argmin()], pts[d.argmax()], pts[s.argmax()], pts[d.argmin()]])
    h, w = bg.shape
    if (quad[:, 0] <= 1).any() or (quad[:, 1] <= 1).any() or (quad[:, 0] >= w - 2).any() or (quad[:, 1] >= h - 2).any():
        return None             # kartka uciekla poza kadr - rogow nie widac
    x, y = quad[:, 0], quad[:, 1]
    area = 0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))
    if not 0.9 <= area / len(xs) <= 1.1:
        return None             # nie czworokat (np. dwie kartki, zagiety rog)
    return quad


def _perspective(img: Image.Image, quad: np.ndarray) -> Image.Image:
    """Czworokat kartki -> prostokat (jak aplikacja do skanowania w telefonie)."""
    tl, tr, br, bl = quad
    w = int((np.linalg.norm(tr - tl) + np.linalg.norm(br - bl)) / 2)
    h = int((np.linalg.norm(bl - tl) + np.linalg.norm(br - tr)) / 2)
    a, b = [], []
    for (u, v), (x, y) in zip([(0, 0), (w, 0), (w, h), (0, h)], quad):
        a += [[u, v, 1, 0, 0, 0, -x * u, -x * v], [0, 0, 0, u, v, 1, -y * u, -y * v]]
        b += [x, y]
    coef = np.linalg.solve(np.array(a, dtype=np.float64), np.array(b, dtype=np.float64))
    return img.transform((w, h), Image.PERSPECTIVE, tuple(coef), Image.BICUBIC, fillcolor=255)


def _flatten_photo(img: Image.Image) -> Image.Image:
    """Zdjecie kartki: cala kartka w kadrze -> wyprostowanie perspektywy; inaczej tlo (biurko) -> biel."""
    bg, k, paper = _background(img)
    if not 0.01 < bg.mean() < 0.6:
        return img              # skan albo zdjecie bez tla
    quad = _page_corners(bg)
    if quad is not None:
        # rogi w pelnej skali; kartke lekko przycinamy, zeby nie zostala ciemna krawedz
        flat = _perspective(img, quad * k + k / 2)
        # brzeg kartki (cien, krawedz) wybielamy - na marginesie dokumentu nie ma tresci
        m = max(6, int(0.03 * min(flat.size)))
        a = np.array(flat)
        paper_tone = int(np.percentile(a[m:-m, m:-m], 75))       # kolor papieru, nie biel - inaczej
        a[:m], a[-m:], a[:, :m], a[:, -m:] = paper_tone, paper_tone, paper_tone, paper_tone  # powstaje ciemny pas
        return Image.fromarray(a)
    mask = Image.fromarray((_spread(_spread(bg, 1, 0), 1, 1) * 255).astype(np.uint8)).resize(img.size, Image.NEAREST)
    return Image.composite(Image.new("L", img.size, int(paper)), img, mask)


def _dewarp(img: Image.Image) -> Image.Image:
    """Prostuje wygiete / zbiezne linie tekstu (zdjecie kartki z reki).

    Kartka jest dzielona na pionowe paski; przesuniecie profilu tekstu miedzy sasiednimi paskami daje lokalne
    nachylenie linii. Gladki model nachylenia wyznacza krzywe, wzdluz ktorych biegna linie tekstu.
    """
    k = max(1, img.width // 1200)
    gray = np.array(img)
    ink = _ink(gray)
    h, w = (ink.shape[0] // k) * k, (ink.shape[1] // k) * k
    small = ink[:h, :w].reshape(h // k, k, w // k, k).mean(axis=(1, 3)).astype(np.float32)
    sh, sw = small.shape
    step, win, lim = 30, 180, 5
    n = sw // step
    if n < 6 or sh < 2 * win:
        return img
    prof = np.stack([small[:, i * step:(i + 1) * step].sum(axis=1) for i in range(n)])
    kern = np.ones(3, dtype=np.float32) / 3
    prof = np.stack([np.convolve(p, kern, "same") for p in prof])
    pts = []
    for i in range(n - 1):
        for y in range(lim, sh - win - lim, win // 4):
            a = prof[i, y:y + win] - prof[i, y:y + win].mean()
            if a.std() < 0.4:
                continue
            corr = []
            for d in range(-lim, lim + 1):
                b = prof[i + 1, y + d:y + d + win]
                b = b - b.mean()
                corr.append(float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6)))
            j = int(np.argmax(corr))
            if corr[j] < 0.4 or j in (0, 2 * lim):
                continue
            c0, c1, c2 = corr[j - 1:j + 2]
            sub = 0.5 * (c0 - c2) / (c0 - 2 * c1 + c2 - 1e-9)
            pts.append(((i + 1) * step, y + win / 2, (j - lim + sub) / step, corr[j]))
    if len(pts) < 40:
        return img
    px, py, ps, pw = np.array(pts).T

    def basis(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        u, v = 2 * x / sw - 1, 2 * y / sh - 1
        return np.stack([np.ones_like(u), u, v, u * v, u * u, v * v, u * u * v, u * v * v], axis=-1)

    m, wt = basis(px, py), pw.copy()
    for _ in range(8):
        coef, *_ = np.linalg.lstsq(m * wt[:, None], ps * wt, rcond=None)
        res = np.abs(ps - m @ coef)
        scale = 1.5 * float(np.median(res)) + 1e-3
        wt = pw / (1 + (res / scale) ** 2)
    # krzywe linii tekstu: od srodka kartki w lewo i w prawo
    ys0 = np.arange(0, sh + 8, 8, dtype=np.float64)
    xs = np.arange(0, sw + 4, 4, dtype=np.float64)
    mid = len(xs) // 2
    curve = np.zeros((len(ys0), len(xs)))
    curve[:, mid] = ys0

    def slope(x: float, y: np.ndarray) -> np.ndarray:
        return np.clip(basis(np.full_like(y, np.clip(x, 0, sw)), np.clip(y, 0, sh)) @ coef, -0.15, 0.15)

    for c in range(mid + 1, len(xs)):
        curve[:, c] = curve[:, c - 1] + 4 * slope(xs[c - 1], curve[:, c - 1])
    for c in range(mid - 1, -1, -1):
        curve[:, c] = curve[:, c + 1] - 4 * slope(xs[c + 1], curve[:, c + 1])
    disp = curve - ys0[:, None]
    if np.abs(disp).max() < 3:
        return img
    big = np.asarray(Image.fromarray(disp.astype(np.float32)).resize(img.size, Image.BILINEAR)) * k
    src = np.arange(img.height, dtype=np.float32)[:, None] + big
    y0 = np.floor(src).astype(np.int32)
    f = src - y0
    inside = (y0 >= 0) & (y0 < img.height - 1)
    y0 = np.clip(y0, 0, img.height - 2)
    cols = np.arange(img.width)[None, :]
    out = gray[y0, cols] * (1 - f) + gray[y0 + 1, cols] * f
    return Image.fromarray(np.where(inside, out, 255).astype(np.uint8))


# ---------------- linie tabeli ----------------

def _spread(mask: np.ndarray, r: int, axis: int) -> np.ndarray:
    out = mask.copy()
    for i in range(1, r + 1):
        if axis == 0:
            out[i:] |= mask[:-i]
            out[:-i] |= mask[i:]
        else:
            out[:, i:] |= mask[:, :-i]
            out[:, :-i] |= mask[:, i:]
    return out


def _long_runs(mask: np.ndarray, length: int) -> np.ndarray:
    """Zostawia tylko poziome odcinki co najmniej 'length' pikseli (w kazdym wierszu obrazu)."""
    h, w = mask.shape
    if w <= length:
        return np.zeros_like(mask)
    c = np.zeros((h, w + 1), dtype=np.int32)
    np.cumsum(mask, axis=1, out=c[:, 1:])
    start = (c[:, length:] - c[:, :-length]) == length
    d = np.zeros((h, w + 1), dtype=np.int32)
    d[:, : start.shape[1]] += start
    d[:, length: length + start.shape[1]] -= start[:, : w + 1 - length]
    return np.cumsum(d, axis=1)[:, :w] > 0


def _lines(ink: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    horiz = _long_runs(_spread(ink, 1, 0), 150)
    vert = _long_runs(_spread(ink, 1, 1).T, 110).T
    return horiz, vert


def _groups(flags: np.ndarray, gap: int) -> list[tuple[int, int]]:
    """Ciagi True (z przerwami do 'gap') -> [(poczatek, koniec)]."""
    idx = np.flatnonzero(flags)
    if not len(idx):
        return []
    cut = np.flatnonzero(np.diff(idx) > gap)
    starts = np.concatenate([[idx[0]], idx[cut + 1]])
    ends = np.concatenate([idx[cut], [idx[-1]]])
    return list(zip(starts.tolist(), ends.tolist()))


@dataclass
class Grid:
    xs: list[int]
    ys: list[int]


def _find_grids(horiz: np.ndarray, vert: np.ndarray) -> list[Grid]:
    grids = []
    for y0, y1 in _groups(vert.any(axis=1), 25):
        if y1 - y0 < 50:
            continue
        v = _spread(vert[y0:y1 + 1], 4, 1)
        xs = [(a + b) // 2 for a, b in _groups(v.sum(axis=0) >= 0.4 * (y1 - y0), 14)]
        if len(xs) < 2:
            continue
        ya, yb = max(0, y0 - 12), min(horiz.shape[0], y1 + 13)
        hz = _spread(horiz[ya:yb, xs[0]:xs[-1] + 1], 4, 0)
        ys = [ya + (a + b) // 2 for a, b in _groups(hz.sum(axis=1) >= 0.4 * (xs[-1] - xs[0]), 10)]
        if len(ys) >= 2:
            grids.append(Grid(xs, ys))
    return grids


# ---------------- slowa -> tabela ----------------

# ---------------- slownik ----------------
# Lista polskich slow z pliku jezykowego Tesseracta (ocr/tessdata/pol_slowa.txt.gz), bez internetu.
# Slowo spoza slownika, ktorego OCR nie byl w pelni pewny, to prawdopodobna literowka (np. "rozpoczęcle").

_DICT: frozenset[str] | None = None
_DICT_LOCK = threading.Lock()
SURE_CONF = 93


def _load_dictionary(path: Path) -> None:
    global _DICT
    if _DICT is not None or not path.is_file():
        return
    import gzip
    with _DICT_LOCK:
        if _DICT is None:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                _DICT = frozenset(w.lower() for w in f.read().split())


def _known(token: str) -> bool:
    if _DICT is None:
        return True
    core = re.sub(r"^\W+|\W+$", "", token)
    parts = [p for p in core.split("-") if p]
    if not parts or any(not re.fullmatch(r"[^\W\d_]{3,}", p) for p in parts):
        return True             # liczby, skroty, pojedyncze litery - nie sprawdzamy
    return all(p.lower() in _DICT for p in parts)


_DATE = re.compile(r"(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2}|\d{4})")


def _odd_number(t: str) -> bool:
    """Liczba, ktora nie wyglada na poprawna: data 31.13.2025, rok 20285."""
    m = _DATE.search(t)
    if m and not (1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12):
        return True
    return False


def _weak(w: Word) -> bool:
    if re.search(r"\d", w.text):
        return w.conf < LOW_CONF or _odd_number(w.text)    # np. data 31.13.2025
    return w.conf < LOW_CONF or (w.conf < SURE_CONF and not _known(w.text))


def _cell(words: list[Word]) -> str:
    """Slowa jednej komorki -> tekst (kolejnosc: linie od gory, w linii od lewej).

    Niepewne slowa sa zapamietywane jako fragmenty tekstu - w Wordzie i w oknie poprawiania podswietla sie
    tylko one, a nie cala linia.
    """
    if not words:
        return ""
    ws = [w for ln in _text_lines(words) for w in ln]
    parts: list[tuple[str, bool]] = []
    for k, w in enumerate(ws):
        t = w.text
        if k == 0:
            t = re.sub(r"^[|\[\]_]+", "", t)          # resztki linii tabeli
        if k == len(ws) - 1:
            t = re.sub(r"[|\[\]_]+$", "", t)
        if t:
            parts.append((t, _weak(w)))
    text, weak = "", []
    for t, bad in parts:
        if text:
            text += " "
        if bad:
            weak.append((len(text), len(text) + len(t)))
        text += t
    if not text:
        return ""
    return mark_uncertain(text, weak) if weak else text


class Row(list):
    """Wiersz tabeli z polozeniem na stronie (y od gory do dolu jako ulamek wysokosci) - do okna poprawiania."""

    def __init__(self, items=(), y: tuple[float, float] | None = None):
        super().__init__(items)
        self.y = y


def _text_lines(words: list[Word]) -> list[list[Word]]:
    if not words:
        return []
    med = float(np.median([w.h for w in words])) or 20
    lines: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w.cy):
        if lines and w.cy - np.mean([x.cy for x in lines[-1]]) < 0.6 * med:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(ln, key=lambda w: w.x0) for ln in lines]


def _has_print(ink: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> bool:
    """Czy w prostokacie jest druk (a nie tylko pylek ze skanera)?"""
    box = ink[y0 + 7:y1 - 7, x0 + 8:x1 - 8]
    if box.size == 0:
        return False
    # znak = co najmniej 12 kolejnych wierszy pikseli z atramentem w tym samym pasku
    for a, b in _groups(box.sum(axis=0) >= 3, 3):
        rows = _groups(box[:, a:b + 1].any(axis=1), 2)
        if box[:, a:b + 1].sum() >= 60 and max((q - p for p, q in rows), default=0) >= 12:
            return True
    return False


def _rows_from(words: list[Word], xs: list[int], ys: list[int], ink: np.ndarray) -> list[list[str]]:
    table: list[list[list[Word]]] = [[[] for _ in range(len(xs) - 1)] for _ in range(len(ys) - 1)]
    for w in words:
        c = int(np.searchsorted(xs, w.cx)) - 1
        r = int(np.searchsorted(ys, w.cy)) - 1
        if 0 <= c < len(xs) - 1 and 0 <= r < len(ys) - 1:
            table[r][c].append(w)
    rows = []
    for r, row in enumerate(table):
        cells = [_cell(c) for c in row]
        cells = [c or (mark_uncertain(UNREAD) if _has_print(ink, xs[i], ys[r], xs[i + 1], ys[r + 1]) else "")
                 for i, c in enumerate(cells)]
        if any(cells):        # wiersz nieodczytany w calosci tez zostaje (jako ???) - nic nie znika po cichu
            rows.append(Row(cells, (ys[r] / ink.shape[0], ys[r + 1] / ink.shape[0])))
    return rows


def _split_merged_rows(words: list[Word], xs: list[int], ys: list[int]) -> list[int]:
    """Skaner zgubil linie miedzy wierszami: bardzo wysoki wiersz, a w wiekszosci kolumn kilka linii tekstu."""
    med = float(np.median(np.diff(ys)))
    out = list(ys)
    for a, b in zip(ys, ys[1:]):
        if b - a < 1.7 * med:
            continue
        inside = [w for w in words if a < w.cy < b]
        per_col = [len(_text_lines([w for w in inside if x0 < w.cx < x1])) for x0, x1 in zip(xs, xs[1:])]
        filled = [n for n in per_col if n]
        if len(filled) >= 2 and sum(n >= 2 for n in filled) >= 0.7 * len(filled):
            mids = [float(np.mean([w.cy for w in ln])) for ln in _text_lines(inside)]
            out += [int((p + q) / 2) for p, q in zip(mids, mids[1:])]
    return sorted(out)


def _grid_table(img: Image.Image, g: Grid, engine: OcrEngine) -> tuple[list[list[str]], list[Word]]:
    # kazda kolumna osobno: kolumny nie sklejaja sie, a liczby czytane sa wiersz pod wierszem
    words: list[Word] = []
    top, bottom = g.ys[0], g.ys[-1]

    def column(edge: tuple[int, int]) -> list[Word]:
        x0, x1 = edge
        strip = ImageOps.expand(img.crop((x0 + 2, top, x1 - 1, bottom)), 12, 255)
        return engine.words(strip, 6, x0 + 2 - 12, top - 12)

    edges = [(a, b) for a, b in zip(g.xs, g.xs[1:]) if b - a >= 20]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for ws in pool.map(column, edges):
            words += ws
    ys = g.ys
    n_lines = max((len(_text_lines([w for w in words if a < w.cx < b])) for a, b in zip(g.xs, g.xs[1:])), default=0)
    if len(ys) - 1 <= 3 and n_lines > 2 * (len(ys) - 1) + 1:
        # tabela bez poziomych linii miedzy wierszami - wiersze wyznacza tekst
        lines = _text_lines(words)
        mids = [float(np.mean([w.cy for w in ln])) for ln in lines]
        ys = [top] + [int((a + b) / 2) for a, b in zip(mids, mids[1:])] + [bottom]
    else:
        ys = _split_merged_rows(words, g.xs, ys)
    return _trim_edge_columns(_rows_from(words, g.xs, ys, _ink(np.asarray(img)))), words


def _trim_edge_columns(rows: list[list[str]]) -> list[list[str]]:
    """Skrajne kolumny bez tresci (np. krawedz kartki na zdjeciu wzieta za linie tabeli) - usuwamy."""
    def junk(c: str) -> bool:
        return not c or c == UNREAD or not re.search(r"\w", c)

    def empty(j: int) -> bool:
        return sum(junk(r[j]) for r in rows) >= 0.85 * len(rows)
    while rows and len(rows[0]) > 1 and empty(len(rows[0]) - 1):
        rows = [Row(r[:-1], getattr(r, "y", None)) for r in rows]
    while rows and len(rows[0]) > 1 and empty(0):
        rows = [Row(r[1:], getattr(r, "y", None)) for r in rows]
    return rows


def _plain_table(words: list[Word], width: int, ink: np.ndarray) -> list[list[str]]:
    """Tabela bez linii: granice kolumn to pionowe pasy bez tekstu."""
    lines = _text_lines([w for w in words if w.conf >= 20])
    if not lines:
        return []
    med = float(np.median([w.h for ln in lines for w in ln]))
    cover = np.zeros(width + 1, dtype=np.int32)
    for ln in lines:
        m = np.zeros(width + 1, dtype=bool)
        for w in ln:
            m[max(0, w.x0):max(0, w.x1) + 1] = True
        cover += m
    body = _groups(cover > max(1, 0.06 * len(lines)), int(max(8, 0.7 * med)))
    if len(body) < 2:
        return [[_cell(ln)] for ln in lines]
    xs = [0] + [(a[1] + b[0]) // 2 for a, b in zip(body, body[1:])] + [width + 1]
    def crosses(ln: list[Word]) -> bool:
        ivs = [(w.x0, w.x1) for w in ln]
        for x in xs[1:-1]:
            left = max((b for a, b in ivs if a < x), default=-10**6)
            right = min((a for a, b in ivs if a >= x), default=10**6)
            if right - left < 0.8 * med:
                return True
        return False

    rows = []
    for ln in lines:
        if crosses(ln) and not rows:
            continue          # tytul nad tabela
        cells: list[list[Word]] = [[] for _ in range(len(xs) - 1)]
        for w in ln:
            cells[min(len(cells) - 1, max(0, int(np.searchsorted(xs, w.cx)) - 1))].append(w)
        y0, y1 = min(w.y0 for w in ln), max(w.y1 for w in ln)
        edges = [body[0][0] - 30] + xs[1:-1] + [body[-1][1] + 30]
        rows.append(Row([t or (mark_uncertain(UNREAD) if _has_print(ink, max(0, edges[i]), max(0, y0 - 7), edges[i + 1], y1 + 7)
                               else "")
                         for i, t in enumerate(_cell(c) for c in cells)], (y0 / ink.shape[0], y1 / ink.shape[0])))
    need = max(2, (len(xs) - 1) // 2 + 1)      # tytuly nad tabela i stopki pod nia pomijamy
    while rows and sum(1 for c in rows[0] if c) < need:
        rows.pop(0)
    while rows and sum(1 for c in rows[-1] if c) < min(need, 2):
        rows.pop()
    return rows


def _is_prose(rows: list[list[str]]) -> bool:
    """Zwykle pismo, a nie tabela: rzadko kiedy w jednym wierszu jest tresc w co najmniej dwoch kolumnach."""
    def real(c: str) -> bool:
        return c != UNREAD and len(re.findall(r"\w", c)) >= 1 and not re.fullmatch(r"\W*\w?\W*", c)
    def short(c: str) -> bool:              # pojedyncza cyfra/litera tez jest trescia, o ile OCR jest jej pewny
        return bool(re.fullmatch(r"\w", c)) and not is_uncertain(c)
    n = sum(1 for r in rows if sum(real(c) or short(c) for c in r) >= 2)
    return n < 0.5 * len(rows)


def _prose(words: list[Word], height: int) -> list[list[str]]:
    """Pismo -> linie tekstu. Pomija drobne smieci z tla zdjecia (cien, druga kartka), zostawia tresc."""
    def solid(w: Word) -> bool:             # prawdziwe slowo lub liczba
        return (w.conf >= 60 and bool(re.search(r"[^\W\d_]{3,}|\d", w.text))) or (
            w.conf >= 30 and len(re.findall(r"[^\W\d_]", w.text)) >= 5)

    words = [w for w in words if w.conf >= 20]
    long = [w for w in words if w.conf >= 75 and len(re.findall(r"[^\W\d_]", w.text)) >= 3]
    if not long:
        return [Row([_cell(ln)], (min(w.y0 for w in ln) / height, max(w.y1 for w in ln) / height))
                for ln in _text_lines(words) if _cell(ln)]
    med = float(np.median([w.h for w in long]))
    left = float(np.percentile([w.x0 for w in long], 2)) - 3 * med    # miejsce na wypunktowanie
    out = []
    for ln in _text_lines(words):
        ln = [w for w in ln if w.x1 >= left or (solid(w) and len(re.findall(r"\w", w.text)) >= 3)]
        if not any(solid(w) for w in ln):
            continue
        # pojedyncze znaki odsuniete od konca linii
        while len(ln) > 1 and not solid(ln[-1]) and (
                not re.search(r"\w", ln[-1].text) or (ln[-1].conf < 60 and ln[-1].x0 - ln[-2].x1 > 1.2 * med)):
            ln.pop()
        # wypunktowanie: kropka bywa czytana jako * « + .
        bullet = len(ln) > 1 and bool(re.fullmatch(r"[*«»+•·.,°\-]{1,2}", ln[0].text))
        text = _cell(ln[1:] if bullet else ln)
        if text:
            out.append(Row([with_prefix("• ", text) if bullet else text],
                           (min(w.y0 for w in ln) / height, max(w.y1 for w in ln) / height)))
    return out


def _read_once(img: Image.Image, engine: OcrEngine, borderless: bool
               ) -> tuple[list[list[list[str]]], bool, list[Word], Image.Image]:
    img = _straighten(img)
    gray = np.array(img)
    horiz, vert = _lines(_ink(gray))
    grids = [] if borderless else _find_grids(horiz, vert)
    gray[_spread(_spread(horiz | vert, 2, 0), 2, 1)] = 255      # wymazanie linii - nie myla OCR
    clean = Image.fromarray(gray)
    tables, seen = [], []
    for g in grids:
        if len(g.xs) < 3:
            continue              # jedna "kolumna" to ramka wokol tekstu albo krawedzie kartki na zdjeciu
        t, ws = _grid_table(clean, g, engine)
        if len(g.xs) == 3 and _is_prose(t):
            continue
        seen += ws
        if t:
            tables.append(t)
    if tables:
        return tables, True, seen, img
    clean = _dewarp(clean)
    words = engine.words(clean, 6)
    rows = _plain_table(words, clean.width, _ink(np.asarray(clean)))
    if rows and len(rows[0]) > 1 and not _is_prose(rows):
        return [rows], True, words, clean
    rows = _prose(words, clean.height)
    return ([rows] if rows else []), False, words, clean


def read_page(img: Image.Image, engine: OcrEngine, borderless: bool = False
              ) -> tuple[list[list[list[str]]], bool, Image.Image]:
    """Strona -> (tabele, czy_znaleziono_tabele, strona po wyprostowaniu).

    Bez tabeli: jedna kolumna z kolejnymi liniami tekstu. Wiersze to Row z polozeniem na zwroconej stronie.
    """
    img = _normalize(_flatten_photo(img))

    def read(rot: int) -> tuple[float, tuple[list[list[list[str]]], bool, Image.Image]]:
        turned = img.rotate(-rot, expand=True, fillcolor=255) if rot else img
        tables, found, words, page = _read_once(turned, engine, borderless)
        return (float(np.median([w.conf for w in words])) if words else 0.0), (tables, found, page)

    # kierunek tekstu: najpierw OSD (Tesseract); gdy OSD nie wie (np. tabela), wiersze tekstu daja sie
    # rozpoznac po profilu - tekst lezacy na boku tworzy pasy pionowe zamiast poziomych
    tried: dict[int, tuple[float, tuple]] = {}
    first = engine.orientation(img) if img.width > 1.1 * img.height or _sideways(img) else 0
    order = [first] + [r for r in ((90, 270, 180, 0) if _sideways(img) else (0, 180, 90, 270)) if r != first]
    for rot in order[:3]:
        tried[rot] = read(rot)
        if tried[rot][0] >= 70:
            break
    return max(tried.values(), key=lambda t: t[0])[1]


def _sideways(img: Image.Image) -> bool:
    ink = _ink(np.asarray(img.resize((max(1, img.width // 4), max(1, img.height // 4)), Image.BOX)))

    def stripes(m: np.ndarray) -> float:
        p = m.sum(axis=1).astype(np.float64)
        return float(np.abs(np.diff(p)).mean() / (p.mean() + 1e-6))
    return stripes(ink.T) > 1.3 * stripes(ink)


# ---------------- kontrola numerow ----------------

def pesel_ok(s: str) -> bool:
    d = re.sub(r"\s", "", s)
    if not re.fullmatch(r"\d{11}", d):
        return False
    w = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
    return (10 - sum(int(a) * b for a, b in zip(d, w)) % 10) % 10 == int(d[10])


def nip_ok(s: str) -> bool:
    d = re.sub(r"[\s-]", "", s).removeprefix("PL")
    if not re.fullmatch(r"\d{10}", d):
        return False
    w = (6, 5, 7, 2, 3, 4, 5, 6, 7)
    return sum(int(a) * b for a, b in zip(d, w)) % 11 == int(d[9])


def check_numbers(header: list[str], rows: list[list[str]]) -> int:
    """Oznacza jako niepewne PESEL-e i NIP-y z bledna suma kontrolna. Zwraca ich liczbe."""
    bad = 0
    for i, h in enumerate(header):
        test: Callable[[str], bool] | None = None
        if re.search(r"\bpesel\b", str(h), re.I):
            test = pesel_ok
        elif re.search(r"\bnip\b", str(h), re.I):
            test = nip_ok
        if test is None:
            continue
        for r in rows:
            if i >= len(r) or not r[i]:
                continue
            if test(str(r[i])):
                if re.search(r"\s", r[i]):
                    r[i] = re.sub(r"\s", "", r[i])     # "8901 1936898" - suma kontrolna potwierdza numer
            else:
                r[i] = mark_uncertain(str(r[i]))
                bad += 1
    return bad
