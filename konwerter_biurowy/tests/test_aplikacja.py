"""Testy end-to-end: python -m pytest -q   (najpierw: python -m tools.generuj_pliki_testowe)"""
from __future__ import annotations

import io
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTDATA = ROOT / "pliki_testowe"
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("konwerter")
    cfgfile = tmp / "config.toml"
    cfgfile.write_text(f"""
[server]
host = "127.0.0.1"
workers = 2
[auth]
mode = "none"
[files]
work_dir = "{(tmp / 'praca').as_posix()}"
retention_minutes = 60
[audit]
log_dir = "{(tmp / 'logi').as_posix()}"
""", encoding="utf-8")
    os.environ["KONWERTER_CONFIG"] = str(cfgfile)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, headers={"Origin": "http://testserver"}) as c:
        yield c


def login(client, name: str):
    """Tryb bez logowania: nowa przegladarka = wyczyszczone ciasteczka = nowa, osobna sesja."""
    client.cookies.clear()
    page = client.get("/narzedzie/konwerter").text
    csrf = page.split('name="csrf" content="')[1].split('"')[0]
    return csrf


def run_job(client, csrf, tool, files, **opts):
    payload = [("pliki", (Path(f).name, open(f, "rb").read())) for f in files]
    data = {"narzedzie": tool, **{k: str(v) for k, v in opts.items()}}
    r = client.post("/api/zadania", data=data, files=payload, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    for _ in range(600):
        j = client.get(f"/api/zadania/{job_id}").json()
        if j["status"] not in ("oczekuje", "przetwarzanie"):
            return job_id, j
        time.sleep(0.2)
    raise AssertionError("timeout")


def download(client, job_id, nr=0) -> bytes:
    r = client.get(f"/api/zadania/{job_id}/pobierz/{nr}")
    assert r.status_code == 200
    return r.content


D = TESTDATA / "dbf"


def test_dbf_do_excela_z_memo_i_kodowaniem(client):
    from openpyxl import load_workbook
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [D / "pracownicy_foxpro_cp852.dbf", D / "pracownicy_foxpro_cp852.fpt"],
                     format="xlsx", encoding="auto", memo_mode="split")
    assert j["status"] == "gotowe", j
    assert any("cp852" in i for i in j["informacje"])
    assert any("DATA_ZATR" in w for w in j["ostrzezenia"])           # bledna data zgloszona
    assert any("podzielono" in w for w in j["ostrzezenia"])          # dlugie memo podzielone
    wb = load_workbook(io.BytesIO(download(client, jid)))
    ws = wb.active
    header = [c.value for c in ws[1]]
    assert "UWAGI_1" in header and "UWAGI_2" in header
    assert ws.max_row == 59  # 58 rekordow (2 usuniete pominiete) + naglowek
    text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
    assert "ą" in text and "Ł" in text


def test_dbf_bez_strony_kodowej_i_mazovia(client):
    csrf = login(client, "anna")
    for name in ("kontrahenci_bez_strony_kodowej", "klienci_mazovia"):
        jid, j = run_job(client, csrf, "konwerter", [D / f"{name}.dbf", D / f"{name}.fpt"], format="csv")
        assert j["status"] == "gotowe", j
        data = download(client, jid).decode("utf-8-sig")
        assert "Łódź" in data or "Zielona Góra" in data


def test_dbf_brak_fpt_daje_czytelny_blad(client):
    csrf = login(client, "anna")
    _, j = run_job(client, csrf, "konwerter", [D / "klienci_mazovia.dbf"], format="xlsx")
    assert j["status"] == "blad" and ".fpt" in j["blad"]


def test_dbf_zip_i_visual_foxpro_do_sql(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [D / "pracownicy_w_zipie.zip", D / "faktury_visual_foxpro_cp1250.dbf",
                                           D / "faktury_visual_foxpro_cp1250.fpt"], format="sql_script",
                     table_mode="per_file", if_exists="fail", schema="dbo")
    assert j["status"] == "gotowe", j
    sql = download(client, jid).decode("utf-8-sig")
    assert "CREATE TABLE [dbo].[pracownicy]" in sql
    assert "CREATE TABLE [dbo].[faktury_visual_foxpro_cp1250]" in sql
    assert "NVARCHAR(MAX)" in sql and "BEGIN TRANSACTION" in sql and "COMMIT" in sql
    assert "N'Usługa" in sql or "Usługa" in sql


def test_duzy_dbf_100k(client):
    csrf = login(client, "anna")
    t0 = time.time()
    jid, j = run_job(client, csrf, "konwerter", [D / "rejestr_duzy_100k.dbf", D / "rejestr_duzy_100k.fpt"], format="csv")
    assert j["status"] == "gotowe", j
    lines = download(client, jid).decode("utf-8-sig").count("\n")
    assert lines == 100_001
    print(f"100k wierszy DBF->CSV: {time.time() - t0:.1f} s")


def test_izolacja_uzytkownikow(client):
    csrf = login(client, "anna")
    anna_cookies = dict(client.cookies)
    jid, j = run_job(client, csrf, "pdf_merge", [TESTDATA / "pdf" / "dokument_1_3_strony.pdf",
                                                 TESTDATA / "pdf" / "dokument_2_3_strony.pdf"])
    assert j["status"] == "gotowe"
    csrf_b = login(client, "bartek")
    assert client.get(f"/api/zadania/{jid}").status_code == 404
    assert client.get(f"/api/zadania/{jid}/pobierz/0").status_code == 404
    assert client.post(f"/api/zadania/{jid}/usun", headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert all(z["id"] != jid for z in client.get("/api/zadania").json()["zadania"])
    client.cookies.clear()
    for k, v in anna_cookies.items():
        client.cookies.set(k, v)
    assert client.get(f"/api/zadania/{jid}").status_code == 200


def test_bez_logowania_i_csrf(client):
    client.cookies.clear()
    assert client.get("/api/zadania").json()["zadania"] == []   # nowa sesja nic nie widzi
    login(client, "anna")
    r = client.post("/api/zadania", data={"narzedzie": "pdf_merge"}, files=[("pliki", ("a.pdf", b"x"))],
                    headers={"X-CSRF-Token": "zly"})
    assert r.status_code == 403
    r = client.post("/api/zadania", data={"narzedzie": "pdf_merge"}, files=[("pliki", ("a.pdf", b"x"))],
                    headers={"Origin": "http://zla-strona.example"})
    assert r.status_code == 403


def test_niedozwolony_typ_pliku(client):
    csrf = login(client, "anna")
    r = client.post("/api/zadania", data={"narzedzie": "pdf_merge"},
                    files=[("pliki", ("wirus.exe", b"MZ..."))], headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "nieobs" in r.json()["blad"].lower()


def test_pdf_podzial_i_tabele(client):
    from openpyxl import load_workbook
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "pdf_split", [TESTDATA / "pdf" / "dokument_1_3_strony.pdf"],
                     split_mode="extract", ranges="1, 3")
    assert j["status"] == "gotowe", j
    from pypdf import PdfReader
    assert len(PdfReader(io.BytesIO(download(client, jid))).pages) == 2

    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "pdf" / "zestawienie_naleznosci_tabela.pdf"],
                     strategy="lines", layout="one", convert_numbers="1", format="xlsx")
    assert j["status"] == "gotowe", j
    ws = load_workbook(io.BytesIO(download(client, jid))).active
    assert ws.max_row == 71  # 70 pozycji + naglowek (powtorzone naglowki stron usuniete)
    assert isinstance(ws.cell(2, 6).value, (int, float))  # kwota jako liczba


def test_excel_csv_laczenie_podzial(client):
    from openpyxl import load_workbook
    csrf = login(client, "anna")
    E = TESTDATA / "excel"
    jid, j = run_job(client, csrf, "konwerter", [E / "lista_plac_2_arkusze.xlsx"], format="csv", sheets="all",
                     has_header="1", csv_delimiter=";", csv_encoding="utf-8-sig", decimal_comma="1")
    assert j["status"] == "gotowe" and len(j["wyniki"]) == 3  # 2 CSV + ZIP
    assert "02270803628" in download(client, jid, 0).decode("utf-8-sig")  # PESEL z zerem zachowany

    jid, j = run_job(client, csrf, "konwerter", [E / "kontrahenci_windows1250.csv"], format="xlsx",
                     has_header="1", in_encoding="auto", in_delimiter="auto", detect_types="1")
    assert j["status"] == "gotowe", j
    ws = load_workbook(io.BytesIO(download(client, jid))).active
    assert ws.max_column == 5 and isinstance(ws.cell(2, 4).value, float)

    jid, j = run_job(client, csrf, "polacz_tabele", [E / "dzial_ksiegowosc.xlsx", E / "dzial_sprzedaz.xlsx"],
                     merge_mode="rows", add_source="1", format="xlsx", sheets="first", has_header="1")
    assert j["status"] == "gotowe", j
    ws = load_workbook(io.BytesIO(download(client, jid))).active
    assert ws.max_row == 51 and ws.max_column == 5

    jid, j = run_job(client, csrf, "podziel_tabele", [E / "lista_plac_2_arkusze.xlsx"], split_mode="column",
                     split_column="Dział", has_header="1")
    assert j["status"] == "gotowe", j
    assert len(j["wyniki"]) >= 5


def test_usuwanie_plikow(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "pdf_rotate", [TESTDATA / "pdf" / "dokument_1_3_strony.pdf"], angle="90")
    assert j["status"] == "gotowe"
    from app.main import auth, jobs
    owner = auth.get(client.cookies.get("konwerter_sesja")).user
    job_dir = jobs.get(jid, owner).dir
    assert not (job_dir / "wejscie").exists()        # pliki zrodlowe usuniete od razu
    assert client.post(f"/api/zadania/{jid}/usun", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert not job_dir.exists()
    assert client.get(f"/api/zadania/{jid}").status_code == 404


def test_zip_ze_sciezka_wychodzaca(client, tmp_path):
    csrf = login(client, "anna")
    z = tmp_path / "zly.zip"
    with zipfile.ZipFile(z, "w") as zz:
        zz.writestr("../../../evil.dbf", b"x" * 100)
    _, j = run_job(client, csrf, "konwerter", [z], format="csv")
    assert j["status"] == "blad"
    assert not (ROOT.parent / "evil.dbf").exists()


def test_dowolny_na_dowolny_excel_dbf_json_pdf(client, tmp_path):
    """Excel -> DBF (FoxPro) -> z powrotem do Excela; DBF -> JSON; CSV -> PDF; DBF -> Visual FoxPro z memo."""
    import json
    from openpyxl import load_workbook
    from pypdf import PdfReader
    csrf = login(client, "ewa")
    E = TESTDATA / "excel"
    jid, j = run_job(client, csrf, "konwerter", [E / "lista_plac_2_arkusze.xlsx"], source="auto", sheets="first",
                     has_header="1", format="dbf_fox", dbf_encoding="auto")
    assert j["status"] == "gotowe", j
    assert any("nazwy pól" in w for w in j["ostrzezenia"])  # "Imię" -> IMIE
    dbf = tmp_path / "lista.dbf"
    dbf.write_bytes(download(client, jid, 0))
    jid, j = run_job(client, csrf, "konwerter", [dbf], source="auto", format="xlsx", encoding="auto")
    assert j["status"] == "gotowe", j
    ws = load_workbook(io.BytesIO(download(client, jid))).active
    vals = [c.value for row in ws.iter_rows() for c in row]
    assert "02270803628" in vals                          # PESEL z zerem przetrwal
    assert any(isinstance(v, str) and ("ł" in v or "ś" in v) for v in vals)
    assert ws.max_row == 121

    jid, j = run_job(client, csrf, "konwerter", [D / "faktury_visual_foxpro_cp1250.dbf",
                                                 D / "faktury_visual_foxpro_cp1250.fpt"], format="json")
    assert j["status"] == "gotowe", j
    data = json.loads(download(client, jid).decode("utf-8"))
    assert len(data) == 30 and "Usługa" in data[0]["TRESC"]

    jid, j = run_job(client, csrf, "konwerter", [E / "kontrahenci_windows1250.csv"], format="pdf",
                     has_header="1", in_encoding="auto", in_delimiter="auto")
    assert j["status"] == "gotowe", j
    text = PdfReader(io.BytesIO(download(client, jid))).pages[0].extract_text()
    assert "Kod" in text and "Saldo" in text

    jid, j = run_job(client, csrf, "konwerter", [D / "pracownicy_foxpro_cp852.dbf", D / "pracownicy_foxpro_cp852.fpt"],
                     format="dbf_vfp")
    assert j["status"] == "gotowe", j
    names = [w["nazwa"] for w in j["wyniki"]]
    assert any(n.endswith(".fpt") for n in names) and any(n.endswith(".dbf") for n in names)
    # i z powrotem: dlugie memo musi wrocic w calosci
    d2 = tmp_path / "vfp"
    d2.mkdir()
    (d2 / "p.dbf").write_bytes(download(client, jid, names.index(next(n for n in names if n.endswith(".dbf")))))
    (d2 / "p.fpt").write_bytes(download(client, jid, names.index(next(n for n in names if n.endswith(".fpt")))))
    jid, j = run_job(client, csrf, "konwerter", [d2 / "p.dbf", d2 / "p.fpt"], format="json")
    data = json.loads(download(client, jid).decode("utf-8"))
    assert max(len(r["UWAGI"] or "") for r in data) > 100_000


def test_laczenie_z_duplikatami(client):
    csrf = login(client, "ewa")
    E = TESTDATA / "excel"
    jid, j = run_job(client, csrf, "polacz_tabele", [E / "dzial_ksiegowosc.xlsx", E / "dzial_ksiegowosc.xlsx"],
                     merge_mode="rows", add_source="1", dedupe="1", format="csv", has_header="1")
    assert j["status"] == "gotowe", j
    assert any("duplikaty: 25" in i for i in j["informacje"])


def preview(client, csrf, files, tool="konwerter", **opts):
    payload = [("pliki", (Path(f).name, open(f, "rb").read())) for f in files]
    data = {"narzedzie": tool, **{k: str(v) for k, v in opts.items()}}
    return client.post("/api/podglad", data=data, files=payload, headers={"X-CSRF-Token": csrf})


def test_podglad_wgranego_pliku(client, tmp_path):
    csrf = login(client, "anna")
    # duzy DBF: tylko 100 pierwszych wierszy, ale pelna liczba rekordow i wykryte kodowanie
    r = preview(client, csrf, [D / "rejestr_duzy_100k.dbf", D / "rejestr_duzy_100k.fpt"])
    assert r.status_code == 200, r.text
    t = r.json()["tabele"][0]
    assert len(t["wiersze"]) == 100 and t["razem"] == 100_000
    assert t["kodowanie"] == "cp852" and t["dbf"] is True
    # memo i polskie znaki; zmiana kodowania w podgladzie dziala
    r = preview(client, csrf, [D / "klienci_mazovia.dbf", D / "klienci_mazovia.fpt"])
    assert "Wójcik" in str(r.json()["tabele"][0]["wiersze"])
    r = preview(client, csrf, [D / "klienci_mazovia.dbf", D / "klienci_mazovia.fpt"], encoding="cp1250")
    assert "Wójcik" not in str(r.json()["tabele"][0]["wiersze"])
    assert r.json()["tabele"][0]["kodowanie_zrodlo"] == "wybrane ręcznie"
    # Excel z 2 arkuszami -> 2 tabele; ostrzezenia o blednych datach
    r = preview(client, csrf, [TESTDATA / "excel" / "lista_plac_2_arkusze.xlsx"], has_header="1")
    assert [len(t["wiersze"]) for t in r.json()["tabele"]] == [100, 6]
    r = preview(client, csrf, [D / "pracownicy_foxpro_cp852.dbf", D / "pracownicy_foxpro_cp852.fpt"])
    assert any("DATA_ZATR" in w for w in r.json()["ostrzezenia"])
    # podglad nie tworzy zadania i nie zostawia plikow na serwerze
    assert client.get("/api/zadania").json()["zadania"] == []
    from app.main import cfg
    podglad = cfg.work_dir / "_podglad"
    assert not podglad.exists() or not any(podglad.iterdir())
    # bledy: brak pliku memo, zly typ, narzedzie bez podgladu, brak tokenu CSRF
    assert preview(client, csrf, [D / "klienci_mazovia.dbf"]).status_code == 400
    bad = tmp_path / "x.exe"; bad.write_bytes(b"MZ")
    assert preview(client, csrf, [bad]).status_code == 400
    assert preview(client, csrf, [TESTDATA / "pdf" / "dokument_1_3_strony.pdf"], tool="pdf_merge").status_code == 400
    r = client.post("/api/podglad", data={"narzedzie": "konwerter"},
                    files=[("pliki", ("a.csv", b"a;b\n1;2\n"))])
    assert r.status_code == 403


def test_podglad_izolacja(client):
    """Podglad jednej osoby nie trafia do listy zadan innej (i nie jest zadaniem w ogole)."""
    csrf_a = login(client, "anna")
    assert preview(client, csrf_a, [TESTDATA / "excel" / "kontrahenci_windows1250.csv"]).status_code == 200
    login(client, "bartek")
    assert client.get("/api/zadania").json()["zadania"] == []


def test_masowy_konwerter(client):
    csrf = login(client, "anna")
    files = [D / "pracownicy_foxpro_cp852.dbf", D / "pracownicy_foxpro_cp852.fpt",
             D / "klienci_mazovia.dbf", D / "klienci_mazovia.fpt",
             TESTDATA / "excel" / "kontrahenci_windows1250.csv"]
    # 1) osobny plik dla kazdego -> 3 pliki + ZIP
    jid, j = run_job(client, csrf, "masowy", files, result_mode="separate", format="xlsx", has_header="1")
    assert j["status"] == "gotowe", j
    names = [w["nazwa"] for w in j["wyniki"]]
    assert sorted(names) == ["klienci_mazovia.xlsx", "kontrahenci_windows1250.xlsx",
                             "pracownicy_foxpro_cp852.xlsx", "wszystkie_pliki.zip"]
    # 2) jedna wspolna tabela -> 1 plik CSV z kolumna pliku zrodlowego
    jid, j = run_job(client, csrf, "masowy", files, result_mode="one_table", format="csv", add_source="1",
                     out_name="razem", has_header="1")
    assert j["status"] == "gotowe", j
    assert [w["nazwa"] for w in j["wyniki"]] == ["razem.csv"]
    text = download(client, jid).decode("utf-8-sig")
    import csv
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert rows[0][0] == "Plik źródłowy"
    assert len(rows) == 1 + 58 + 40 + 50      # naglowek + wiersze ze wszystkich 3 plikow
    assert "Wójcik" in text and "Michalska" in text
    # 3) jeden plik, osobne arkusze
    jid, j = run_job(client, csrf, "masowy", files, result_mode="one_file", format="xlsx", out_name="zestaw",
                     has_header="1")
    assert j["status"] == "gotowe", j
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(download(client, jid)), read_only=True)
    assert len(wb.sheetnames) == 3
    # format bez wielu tabel w jednym pliku -> czytelny blad
    jid, j = run_job(client, csrf, "masowy", files, result_mode="one_file", format="csv")
    assert j["status"] == "blad" and "nie mieści kilku tabel" in j["blad"]
    # strona startowa i strona narzedzia z kafelkami
    home = client.get("/").text
    assert "Masowy konwerter" in home and "/narzedzie/masowy" in home
    page = client.get("/narzedzie/masowy").text
    assert 'type="radio" name="result_mode"' in page and 'name="format" value="csv"' in page


# ---------------- OCR (skany) ----------------

SK = TESTDATA / "skany"
TESSERACT = Path(__file__).resolve().parent.parent / "ocr" / "tesseract" / "tesseract.exe"
wymaga_ocr = pytest.mark.skipif(not TESSERACT.exists() or not SK.exists(), reason="brak Tesseracta lub skanów testowych")


def wzor(name: str) -> list[list[str]]:
    import csv
    return list(csv.reader(open(SK / name, encoding="utf-8-sig"), delimiter=";"))


def xlsx_rows(data: bytes):
    import openpyxl
    return [list(r) for r in openpyxl.load_workbook(io.BytesIO(data)).worksheets[0].iter_rows()]


def jako_tekst(v) -> str:
    import datetime as dt
    if isinstance(v, (dt.date, dt.datetime)):
        return v.strftime("%d.%m.%Y")
    if isinstance(v, float):
        return f"{v:.2f}".replace(".", ",")
    return "" if v is None else str(v)


@wymaga_ocr
@pytest.mark.parametrize("plik, wz, strony", [
    ("skan_lista_wyplat.pdf", "skan_lista_wyplat_WZOR.csv", {1, 2}),
    ("skan_tabela_bez_ramek.pdf", "skan_tabela_bez_ramek_WZOR.csv", {1}),
    ("skan_200dpi.jpg", "skan_200dpi_WZOR.csv", {1}),
    ("skan_do_gory_nogami.png", "skan_200dpi_WZOR.csv", {1}),
])
def test_ocr_skan_do_excela(client, plik, wz, strony):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [SK / plik], format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    assert any(w.startswith("OCR:") and "Porównaj" in w for w in j["ostrzezenia"])
    rows = xlsx_rows(download(client, jid))
    truth = wzor(wz)
    assert [c.value for c in rows[0]] == ["Strona"] + truth[0]
    assert len(rows) == len(truth)
    assert {r[0].value for r in rows[1:]} == strony
    # kazda roznica wzgledem oryginalu musi byc oznaczona na zolto
    for cells, good in zip(rows[1:], truth[1:]):
        for c, g in zip(cells[1:], good):
            if jako_tekst(c.value) != g.replace(" ", ""):
                assert c.fill.start_color.rgb == "00FFFF66", (plik, c.value, g)


@wymaga_ocr
def test_ocr_podglad_i_masowy(client):
    csrf = login(client, "anna")
    r = preview(client, csrf, [SK / "skan_lista_wyplat.pdf"], convert_numbers="1")
    assert r.status_code == 200, r.text
    t = r.json()["tabele"][0]
    assert t["kolumny"][1:] == wzor("skan_lista_wyplat_WZOR.csv")[0] and t["razem"] is None and "niepewne" in t
    assert any("tylko pierwszą stronę" in w for w in r.json()["ostrzezenia"])
    # skan + DBF razem, do DBF (kolumny musza miec jeden typ)
    jid, j = run_job(client, csrf, "masowy", [SK / "skan_tabela_bez_ramek.pdf", D / "klienci_mazovia.dbf",
                     D / "klienci_mazovia.fpt"], result_mode="separate", format="dbf_vfp", convert_numbers="1")
    assert j["status"] == "gotowe", j
    # dwa skany w jedna tabele
    jid, j = run_job(client, csrf, "masowy", [SK / "skan_200dpi.jpg", SK / "skan_do_gory_nogami.png"],
                     result_mode="one_table", format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe" and len(xlsx_rows(download(client, jid))) == 51


@wymaga_ocr
def test_ocr_wymuszony_na_zwyklym_pdf(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "pdf" / "zestawienie_naleznosci_tabela.pdf"],
                     format="xlsx", source="skan", convert_numbers="1")
    assert j["status"] == "gotowe", j
    assert len(xlsx_rows(download(client, jid))) == 71
    # zwykly PDF bez wymuszania nie idzie przez OCR
    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "pdf" / "zestawienie_naleznosci_tabela.pdf"], format="xlsx")
    assert not any("OCR" in w for w in j["ostrzezenia"])


def test_ocr_uszkodzony_obraz_i_zly_typ(client, tmp_path):
    from app.main import cfg
    csrf = login(client, "anna")
    bad = tmp_path / "zly.png"; bad.write_bytes(b"\x89PNG\r\n\x1a\nto nie jest obraz")
    if not cfg.ocr_available:
        return
    _, j = run_job(client, csrf, "konwerter", [bad], format="xlsx")
    assert j["status"] == "blad" and "nie można otworzyć obrazu" in j["blad"]
    _, j = run_job(client, csrf, "konwerter", [TESTDATA / "excel" / "dzial_sprzedaz.xlsx"], format="xlsx", source="skan")
    assert j["status"] == "blad" and "nie jest skan" in j["blad"]


def test_ocr_wylaczony(client, monkeypatch):
    from app.main import cfg
    if not SK.exists():
        pytest.skip("brak skanów testowych")
    monkeypatch.setattr(cfg, "ocr_enabled", False)
    csrf = login(client, "anna")
    _, j = run_job(client, csrf, "konwerter", [SK / "skan_tabela_bez_ramek.pdf"], format="xlsx")
    assert j["status"] == "blad" and any("OCR" in w for w in j["ostrzezenia"])


def test_niepewne_wartosci_i_sumy_kontrolne(tmp_path):
    import datetime as dt
    import openpyxl
    from app.converters import ocr, frames
    from app.converters.excel_io import infer_table
    from app.converters.tables import is_uncertain, mark_uncertain, write_csv, write_xlsx
    from app.tools import _strict
    assert ocr.pesel_ok("85032432809") and not ocr.pesel_ok("85032432808") and not ocr.pesel_ok("8503243280")
    assert ocr.nip_ok("526-10-40-828") and not ocr.nip_ok("5261040829")
    rows = [["85032432809", "x"], ["85032432808", "y"], ["8503243 2809", "z"]]
    assert ocr.check_numbers(["PESEL", "Uwagi"], rows) == 1
    assert [is_uncertain(r[0]) for r in rows] == [False, True, False] and rows[2][0] == "85032432809"
    # oznaczenie przechodzi przez DataFrame az do zoltej komorki; liczby zostaja liczbami mimo "???"
    data = [["Kwota", "Data", "Tekst"], [1.5, dt.date(2025, 1, 2), "=1+1"],
            [mark_uncertain(2.5), mark_uncertain(dt.date(2025, 1, 3)), mark_uncertain("=2+2")],
            [mark_uncertain("???"), None, "c"]]
    src = infer_table("t", lambda: iter(data), True, {"mieszane": True})
    out = frames.from_frame(frames.to_frame(src))
    write_xlsx([out], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(tmp_path / "a.xlsx").active
    zolte = {c.coordinate for r in ws.iter_rows() for c in r if c.fill.start_color.rgb == "00FFFF66"}
    assert zolte == {"A3", "B3", "C3", "A4"}
    assert ws["A2"].value == 1.5 and ws["A3"].value == 2.5 and ws["C3"].data_type == "s"
    write_csv(out, tmp_path / "a.csv")
    assert "2,5;2025-01-03;=2+2" in (tmp_path / "a.csv").read_text(encoding="utf-8-sig")
    assert [r[0] for r in _strict(out).rows()] == ["1.5", "2.5", "???"]


@wymaga_ocr
def test_ocr_nieczytelny_skan_nie_gubi_wierszy(client, tmp_path):
    """Bardzo zly skan: zadnego cichego gubienia danych - wszystkie wiersze sa, a uzytkownik dostaje ostrzezenie."""
    import numpy as np
    from PIL import Image, ImageFilter
    from app.converters.ocr import pdf_page_image
    im = pdf_page_image(SK / "skan_lista_wyplat.pdf", 1)
    im = im.resize((im.width // 2, im.height // 2)).rotate(-2, Image.BICUBIC, fillcolor=235).filter(ImageFilter.GaussianBlur(1))
    a = np.asarray(im, float) * 0.75 + 40 + np.random.default_rng(3).normal(0, 18, (im.height, im.width))
    Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).save(tmp_path / "slaby.jpg", quality=35)
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [tmp_path / "slaby.jpg"], format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    assert any("ZBYT SŁABY" in w for w in j["ostrzezenia"])
    assert len(xlsx_rows(download(client, jid))) == 40      # naglowek + 39 wierszy


def test_ocr_zgubiona_linia_tabeli():
    from app.converters.ocr import Word, _split_merged_rows
    def w(t, x, y): return Word(t, 95, x, y - 12, x + 50, y + 12)
    ys = [0, 70, 140, 280, 350]             # miedzy 140 a 280 skaner zgubil linie
    words = [w("a", 20, y) for y in (35, 105, 175, 245, 315)] + [w("b", 220, y) for y in (35, 105, 175, 245, 315)]
    assert _split_merged_rows(words, [0, 200, 400], ys) == [0, 70, 140, 210, 280, 350]


@wymaga_ocr
def test_ocr_dolaczony_do_aplikacji(client):
    """OCR dziala z folderu aplikacji - nic nie trzeba instalowac na serwerze."""
    from app.main import cfg
    assert Path(cfg.ocr_path).resolve() == TESSERACT and cfg.ocr_available


@wymaga_ocr
@pytest.mark.parametrize("rodzaj", ["jfif", "JFIF", "png", "png_przezroczysty", "jpg_z_miniatura"])
def test_ocr_jfif_png(client, tmp_path, rodzaj):
    from PIL import Image
    im = Image.open(SK / "skan_200dpi.jpg").convert("L")
    f = tmp_path / f"skan.{rodzaj[:4].rstrip('_') if rodzaj.lower() == 'jfif' else rodzaj[:3]}"
    if rodzaj.lower() == "jfif":
        im.save(f, "JPEG", quality=90)
    elif rodzaj == "png":
        im.save(f)
    elif rodzaj == "png_przezroczysty":      # czarny tekst, tlo przezroczyste
        black = Image.new("L", im.size, 0)
        Image.merge("LA", (black, im.point(lambda v: 255 if v < 128 else 0))).save(f)
    else:                                    # zdjecie z telefonu (MPO): drugi obraz nie moze stac sie druga strona
        im.save(f, "MPO", save_all=True, append_images=[im])
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [f], format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    rows, truth = xlsx_rows(download(client, jid)), wzor("skan_200dpi_WZOR.csv")
    assert len(rows) == len(truth)
    # co najmniej 99% komorek zgodnych, reszta oznaczona
    bad = [(c.value, g) for r, t in zip(rows[1:], truth[1:]) for c, g in zip(r[1:], t) if jako_tekst(c.value) != g.replace(" ", "")]
    assert len(bad) <= 2, bad


@wymaga_ocr
def test_ocr_zdjecie_pisma(client):
    """Zdjecie pisma z telefonu (na boku, pod katem, wygiete, z cieniem, ciemne tlo): tekst po kolei, nie 'tabela'."""
    from difflib import SequenceMatcher
    f = SK / "zdjecie_pisma.jfif"
    if not f.exists():
        pytest.skip("brak zdjęcia testowego")
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [f], format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    rows = [[c.value for c in r] for r in xlsx_rows(download(client, jid))]
    assert rows[0][-1] == "Tekst"
    got = [str(r[-1]) for r in rows[1:]]
    truth = (SK / "zdjecie_pisma_WZOR.txt").read_text(encoding="utf-8").splitlines()
    assert abs(len(got) - len(truth)) <= 1, got
    # kazda linia oryginalu jest w wyniku, w tej samej kolejnosci
    pos = -1
    for t in truth:
        k, score = max(((i, SequenceMatcher(None, g.lower(), t.lower()).ratio()) for i, g in enumerate(got)), key=lambda x: x[1])
        assert score > 0.93, (t, got[k])
        assert k > pos
        pos = k


# ---------------- Word ----------------

def docx_xml(data: bytes):
    import zipfile
    from xml.etree import ElementTree as ET
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.testzip() is None
    for n in z.namelist():
        ET.fromstring(z.read(n))          # kazda czesc to poprawny XML
    return ET.fromstring(z.read("word/document.xml"))


WNS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_pars(root) -> list[str]:
    return ["".join(t.text or "" for t in p.iter(WNS + "t")) for p in root.iter(WNS + "p")]


def test_word_tabela(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "excel" / "lista_plac_2_arkusze.xlsx"], format="docx", has_header="1")
    assert j["status"] == "gotowe", j
    assert j["wyniki"][0]["nazwa"].endswith(".docx") if "wyniki" in j else True
    root = docx_xml(download(client, jid))
    tables = list(root.iter(WNS + "tbl"))
    assert len(tables) == 2
    import openpyxl
    ws = openpyxl.load_workbook(TESTDATA / "excel" / "lista_plac_2_arkusze.xlsx").worksheets[0]
    assert len(list(tables[0].iter(WNS + "tr"))) == ws.max_row
    # zwykle pliki danych nie dostaja komunikatu o PDF
    assert not any("spoza tabel" in w for w in j.get("informacje", []))


def test_word_znaki_i_niepewne(tmp_path):
    import datetime as dt
    from app.converters.excel_io import infer_table
    from app.converters.tables import mark_uncertain
    from app.converters.word_out import write_docx
    data = [["Nazwa <&>", "Kwota", "Data"], ["zażółć <b>&\x00\x0b\ufffe\ud800 x", 1234.5, dt.date(2025, 3, 10)],
            [mark_uncertain("gęś\ndruga"), mark_uncertain(2.0), None]]
    src = infer_table("t", lambda: iter(data), True, {"mieszane": True})
    write_docx([src], tmp_path / "a.docx")
    root = docx_xml((tmp_path / "a.docx").read_bytes())
    text = docx_pars(root)
    assert "Nazwa <&>" in text and "zażółć <b>& x" in text and "1\u00a0234,50" in text and "10.03.2025" in text
    assert len(list(root.iter(WNS + "highlight"))) == 2


def test_word_pismo_akapity(tmp_path):
    from app.converters.excel_io import infer_table
    from app.converters.tables import mark_uncertain
    from app.converters.word_out import write_docx
    data = [["Strona", "Tekst"], [1, "Notatka"], [1, "• pierwszy punkt, który ma ciąg"], [1, "dalszy w nowej linii;"],
            [1, mark_uncertain("• drugi punkt.")], [2, "10.03.2025"], [2, "małą literą na nowej stronie"]]
    src = infer_table("t", lambda: iter(data), True, {"mieszane": True, "pismo": True})
    write_docx([src], tmp_path / "a.docx")
    root = docx_xml((tmp_path / "a.docx").read_bytes())
    pars = [p for p in docx_pars(root) if p]
    assert pars[:3] == ["Notatka", "• pierwszy punkt, który ma ciąg dalszy w nowej linii;", "• drugi punkt."]
    assert not list(root.iter(WNS + "tbl")) and len(list(root.iter(WNS + "br"))) == 1
    assert len(list(root.iter(WNS + "highlight"))) == 1


def test_word_pdf_z_tekstem_bez_tabel(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "pdf" / "dokument_1_3_strony.pdf"], format="docx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    root = docx_xml(download(client, jid))
    assert "strona 1" in " ".join(docx_pars(root)) and not list(root.iter(WNS + "tbl"))
    assert len(list(root.iter(WNS + "br"))) == 2       # 3 strony
    # PDF z tabela: tabela Worda i informacja
    jid, j = run_job(client, csrf, "konwerter", [TESTDATA / "pdf" / "zestawienie_naleznosci_tabela.pdf"], format="docx")
    assert len(list(docx_xml(download(client, jid)).iter(WNS + "tbl"))) == 1


@wymaga_ocr
def test_word_ze_zdjecia(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [SK / "zdjecie_pisma.jfif"], format="docx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    pars = [p for p in docx_pars(docx_xml(download(client, jid))) if p]
    assert pars[0].startswith("Notatka ze spotkania") and len(pars) >= 22
    # dwa pisma w jednym pliku Word
    jid, j = run_job(client, csrf, "masowy", [SK / "zdjecie_pisma.jfif", SK / "skan_200dpi.jpg"],
                     result_mode="one_file", format="docx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    root = docx_xml(download(client, jid))
    assert len(list(root.iter(WNS + "tbl"))) == 1 and any("Notatka ze spotkania" in p for p in docx_pars(root))


# ---------------- zdjecie tabeli i okno poprawiania ----------------

@wymaga_ocr
def test_ocr_zdjecie_tabeli_pod_katem(client):
    """Tabela sfotografowana telefonem: kartka pod katem, na boku, na ciemnym tle."""
    f = SK / "zdjecie_tabeli.jpg"
    if not f.exists():
        pytest.skip("brak zdjęcia testowego")
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [f], format="xlsx", convert_numbers="1")
    assert j["status"] == "gotowe", j
    rows, truth = xlsx_rows(download(client, jid)), wzor("skan_200dpi_WZOR.csv")
    assert [c.value for c in rows[0]] == ["Strona"] + truth[0]
    bad = [(c.value, g) for r, t in zip(rows[1:], truth[1:]) for c, g in zip(r[1:], t) if jako_tekst(c.value) != g.replace(" ", "")]
    assert len(rows) == len(truth) and len(bad) <= 2, bad


def wait(client, jid):
    import time
    for _ in range(600):
        j = client.get(f"/api/zadania/{jid}").json()
        if j["status"] not in ("oczekuje", "przetwarzanie"):
            return j
        time.sleep(0.1)
    raise AssertionError("zadanie nie skonczylo sie")


@wymaga_ocr
def test_okno_poprawiania(client):
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [SK / "zdjecie_pisma.jfif"], format="docx", convert_numbers="1")
    assert j["status"] == "gotowe" and j["poprawki"] is True and j["poprawiono"] == 0
    d = client.get(f"/api/zadania/{jid}/poprawki").json()
    t = d["tabele"][0]
    assert t["pismo"] and t["kolumny"] == ["Strona", "Tekst"] and len(t["pozycje"]) == len(t["wiersze"])
    page = t["obrazy"]["1"]
    r = client.get(f"/api/zadania/{jid}/strona/{page}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert all(0 <= p[1] < p[2] <= 1 for p in t["pozycje"])
    assert client.get(f"/api/zadania/{jid}/strona/999").status_code == 404
    # poprawka: pierwsza linia
    zmiany = {"zmiany": [{"t": t["id"], "r": 0, "c": 1, "v": "Notatka POPRAWIONA"}], "sprawdzone": True}
    r = client.post(f"/api/zadania/{jid}/poprawki", json=zmiany, headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"})
    assert r.status_code == 200, r.text
    j = wait(client, jid)
    assert j["status"] == "gotowe" and j["poprawiono"] == 1 and any("zmieniono 1 komórkę" in m for m in j["informacje"])
    assert any(w.startswith("OCR:") for w in j["ostrzezenia"])
    root = docx_xml(download(client, jid))
    pars = [p for p in docx_pars(root) if p]
    assert pars[0] == "Notatka POPRAWIONA" and not list(root.iter(WNS + "highlight"))
    # bledne dane
    bad = {"zmiany": [{"t": t["id"], "r": 9999, "c": 1, "v": "x"}]}
    r = client.post(f"/api/zadania/{jid}/poprawki", json=bad, headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"})
    assert r.status_code == 400
    # bez tokenu CSRF - odrzucone
    r = client.post(f"/api/zadania/{jid}/poprawki", json=zmiany, headers={"Origin": "http://testserver"})
    assert r.status_code == 403


@wymaga_ocr
def test_okno_poprawiania_izolacja(client):
    from fastapi.testclient import TestClient
    from app.main import app
    csrf = login(client, "anna")
    jid, j = run_job(client, csrf, "konwerter", [SK / "skan_200dpi.jpg"], format="xlsx", convert_numbers="1")
    assert j["poprawki"]
    t = client.get(f"/api/zadania/{jid}/poprawki").json()["tabele"][0]
    # liczba poprawiona jako tekst z przecinkiem zostaje liczba
    kol = t["kolumny"].index("Kwota")
    zm = {"zmiany": [{"t": t["id"], "r": 0, "c": kol, "v": "1 234,50"}]}
    client.post(f"/api/zadania/{jid}/poprawki", json=zm, headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"})
    wait(client, jid)
    rows = xlsx_rows(download(client, jid))
    assert rows[1][kol].value == 1234.5
    other = TestClient(app)
    login(other, "bartek")
    assert other.get(f"/api/zadania/{jid}/poprawki").status_code == 404
    assert other.get(f"/api/zadania/{jid}/strona/0").status_code == 404
    # zwykly plik (bez OCR) - okna poprawiania nie ma
    jid2, j2 = run_job(client, csrf, "konwerter", [TESTDATA / "excel" / "dzial_sprzedaz.xlsx"], format="xlsx")
    assert j2["poprawki"] is False and client.get(f"/api/zadania/{jid2}/poprawki").status_code == 404
    # usuniecie zadania usuwa tez zdjecia stron
    from app.main import jobs
    d = jobs._jobs[jid].dir
    client.post(f"/api/zadania/{jid}/usun", headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"})
    assert not d.exists()
