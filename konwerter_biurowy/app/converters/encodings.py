"""Polskie strony kodowe starych programow (DOS/FoxPro) i automatyczne wykrywanie kodowania.

Obslugiwane: CP852 (Latin-2 DOS), CP1250 (Windows), Mazovia (polski standard DOS), CP1252, CP437, ISO-8859-2.
"""
from __future__ import annotations

import codecs

# --- Mazovia: CP437 z polskimi literami na wybranych pozycjach ---
_MAZOVIA_OVERRIDES = {
    0x86: "ą", 0x8D: "ć", 0x8F: "Ą", 0x90: "Ę", 0x91: "ę", 0x92: "ł", 0x95: "Ć", 0x98: "Ś",
    0x9C: "Ł", 0x9E: "ś", 0xA0: "Ź", 0xA1: "Ż", 0xA2: "ó", 0xA3: "Ó", 0xA4: "ń", 0xA5: "Ń",
    0xA6: "ź", 0xA7: "ż",
}
_decoding = list(bytes(range(256)).decode("cp437"))
for _b, _ch in _MAZOVIA_OVERRIDES.items():
    _decoding[_b] = _ch
_MAZOVIA_DECODING_TABLE = "".join(_decoding)
_MAZOVIA_ENCODING_TABLE = codecs.charmap_build(_MAZOVIA_DECODING_TABLE)


class _MazoviaCodec(codecs.Codec):
    def encode(self, input, errors="strict"):
        return codecs.charmap_encode(input, errors, _MAZOVIA_ENCODING_TABLE)

    def decode(self, input, errors="strict"):
        return codecs.charmap_decode(input, errors, _MAZOVIA_DECODING_TABLE)


class _IncEnc(codecs.IncrementalEncoder):
    def encode(self, input, final=False):
        return codecs.charmap_encode(input, self.errors, _MAZOVIA_ENCODING_TABLE)[0]


class _IncDec(codecs.IncrementalDecoder):
    def decode(self, input, final=False):
        return codecs.charmap_decode(input, self.errors, _MAZOVIA_DECODING_TABLE)[0]


def _search(name: str):
    if name.replace("-", "_") in ("mazovia", "mazowia", "cp620"):
        return codecs.CodecInfo(name="mazovia", encode=_MazoviaCodec().encode, decode=_MazoviaCodec().decode,
                                incrementalencoder=_IncEnc, incrementaldecoder=_IncDec)
    return None


codecs.register(_search)

# Kodowania do wyboru w interfejsie (wartosc -> opis)
ENCODING_CHOICES = {
    "auto": "Automatycznie (zalecane)",
    "cp852": "CP852 - DOS Latin-2 (FoxPro DOS)",
    "cp1250": "CP1250 - Windows (Visual FoxPro)",
    "mazovia": "Mazovia - stary polski standard DOS",
    "cp1252": "CP1252 - Windows zachodnioeuropejskie",
    "cp437": "CP437 - DOS USA",
    "iso8859_2": "ISO-8859-2",
    "utf-8": "UTF-8",
}

# Znacznik strony kodowej w naglowku DBF (bajt 29) -> kodek Pythona
DBF_CODEPAGE_MARKS = {
    0x01: "cp437", 0x02: "cp850", 0x03: "cp1252", 0x64: "cp852", 0x65: "cp866", 0x66: "cp865",
    0x67: "cp861", 0x6A: "cp737", 0x6B: "cp857", 0x7D: "cp1255", 0x7E: "cp1256", 0xC8: "cp1250",
    0xC9: "cp1251", 0xCA: "cp1254", 0xCB: "cp1253", 0x57: "cp1252", 0x58: "cp1252", 0x59: "cp1252",
}

POLISH = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_CANDIDATES = ["cp852", "cp1250", "mazovia", "iso8859_2"]


def score_text(text: str) -> float:
    """Ocena, jak bardzo tekst wyglada na poprawny polski. Wyzej = lepiej."""
    score = 0.0
    for ch in text:
        o = ord(ch)
        if o < 128:
            continue
        if ch in POLISH:
            score += 2
        elif ch in "äöüéáíúëčřšžý€„”–—«»°§©®·•":
            score += 0.3
        elif 0x2500 <= o <= 0x259F or ch in "¤¦¨¬­¯±²³´µ¶¸¹º¼½¾¿×÷ƒ¡¢£¥ªÆæØøÅåßÐðÞþ":
            score -= 3  # ramki DOS i rzadkie symbole = zle kodowanie
        elif 0x80 <= o <= 0x9F:
            score -= 4  # znaki sterujace C1
        else:
            score -= 0.5
    return score


def detect_encoding(samples: list[bytes]) -> tuple[str, dict[str, float]]:
    """Wybiera kodowanie dla probki bajtow (tylko bajty >= 0x80 maja znaczenie)."""
    data = b"\n".join(samples)
    if not any(b >= 0x80 for b in data):
        return "cp1250", {}
    try:
        data.decode("utf-8")
        return "utf-8", {}
    except UnicodeDecodeError:
        pass
    scores = {enc: score_text(data.decode(enc, errors="replace")) for enc in _CANDIDATES}
    best = max(scores, key=lambda k: scores[k])
    return best, scores


def detect_text_file_encoding(raw: bytes) -> str:
    """Dla plikow CSV/TXT: UTF-8 (z BOM lub bez) albo najlepsze polskie kodowanie 8-bitowe."""
    if raw.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    try:
        raw.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as e:
        # obciety ostatni znak wieloznakowy na koncu probki nie przekresla UTF-8
        if e.start >= len(raw) - 3:
            try:
                raw[:e.start].decode("utf-8")
                return "utf-8"
            except UnicodeDecodeError:
                pass
    best, _ = detect_encoding([raw])
    return best if best != "utf-8" else "cp1250"
