# Konwerter biurowy

Aplikacja WWW do konwersji plików biurowych. Działa **wyłącznie na serwerze firmy**: nie korzysta z internetu, chmury, zewnętrznych API ani CDN, a pliki nie opuszczają serwera.

## Funkcje

**Konwerter plików (dowolny format → dowolny)** – główne narzędzie. Wybierasz „Z formatu” (lub zostawiasz „Automatycznie”) i „Na format”. Wszystkie dane przechodzą przez wspólną tabelę (pandas DataFrame), więc każdy format wejściowy można zapisać w każdym formacie wyjściowym.

| Wejście | Wyjście |
|---|---|
| DBF / FoxPro z polami memo (`.dbf` + `.fpt`/`.dbt`, także w ZIP) | Excel (`.xlsx`) |
| Excel (`.xlsx`, `.xlsm`, `.xls`; `.ods` z LibreOffice) | Word (`.docx`): pisma i tabele |
| | CSV (średnik/przecinek, UTF-8 / Windows-1250 / CP852) |
| CSV / TXT (kodowanie i separator wykrywane automatycznie) | DBF – FoxPro 2.x (DOS) lub Visual FoxPro, z polami memo |
| Tabele z PDF | JSON |
| **Skany i zdjęcia** (PDF-skan, JPG, JFIF, PNG, TIFF, BMP), odczyt przez OCR | |
| JSON | PDF (tabela do wydruku) |
| | Skrypt SQL Server lub import bezpośrednio do bazy |

- **Polskie znaki w DBF** są wykrywane automatycznie (CP852, Mazovia, CP1250), bez otwierania w FoxPro.
- **Memo dłuższe niż 32 767 znaków** (limit komórki Excela) jest dzielone na kolejne kolumny. W DBF teksty dłuższe niż 254 znaki trafiają do pól memo.
- **PESEL i inne numery z zerem na początku** zawsze zostają tekstem.

- **Skany (OCR)** odczytuje program Tesseract na tym samym serwerze, bez internetu. Opis jest w sekcji „Skany (OCR)”.
- **Podgląd przed konwersją.** Po wgraniu pliku przycisk „Podgląd danych” pokazuje pierwsze 100 wierszy, liczbę wszystkich wierszy i wykryte kodowanie. Gdy widać „krzaczki”, można zmienić kodowanie od razu w podglądzie, a wybrane kodowanie zostanie użyte przy konwersji. Pliki wysłane do podglądu są natychmiast usuwane z serwera.
- **Gdzie jest pobrany plik?** Przeglądarka zapisuje go w folderze *Pobrane* (Downloads). `Ctrl+J` otwiera listę pobranych plików z opcją „Pokaż w folderze”. Ze względów bezpieczeństwa strona WWW nie może sama otworzyć folderu ani poznać ścieżki na dysku. Gdy aplikacja działa przez HTTPS, w Chrome i Edge pojawia się też przycisk „Zapisz w wybranym folderze…”.

**Masowy konwerter** – wiele plików naraz (także ZIP z wieloma plikami). Do wyboru:
- *Osobny plik dla każdego*, np. 10 × DBF → 10 × Excel, do pobrania jednym ZIP-em.
- *Jedna wspólna tabela*: wiersze ze wszystkich plików razem, kolumny dopasowane po nagłówkach, opcjonalnie kolumna z nazwą pliku źródłowego i usuwanie duplikatów.
- *Jeden plik, osobne arkusze*: każdy plik na osobnym arkuszu Excela (albo w jednym PDF / skrypcie SQL).

Strona startowa („Co chcesz zrobić?”) prowadzi do wszystkich narzędzi. Na stronie narzędzia wystarczą trzy kroki: wybierz pliki, kliknij kafelek z formatem, naciśnij duży przycisk na dole ekranu. Ustawienia odczytu (kodowanie, separator CSV itp.) są schowane w „⚙ Ustawienia odczytu plików”, bo zwykle wykrywają się same.

**Tabele:** *Połącz tabele* (wiele plików w jedną tabelę, kolumny dopasowane po nagłówkach, opcjonalnie usuwanie duplikatów) i *Podziel tabelę* (według wartości kolumny albo arkuszy).

**PDF:** łączenie, dzielenie i wyciąganie stron, obracanie. Z LibreOffice dochodzi Word/Excel → PDF.

## Skany (OCR)

Wystarczy wgrać skan tak jak każdy inny plik. Aplikacja sama rozpoznaje, że PDF jest skanem. Jeśli zwykły odczyt PDF daje złe dane, w ustawieniach odczytu wybierz „Z formatu” → „Skan / zdjęcie (OCR)”.

- **Wynik zawsze trzeba porównać z oryginałem, zwłaszcza kwoty i numery.** OCR może się pomylić także w komórkach, których nie oznaczył.
- **Pisma** (tekst bez tabeli, także zdjęcie z telefonu) najlepiej zapisać do Worda. Układ graficzny, pogrubienia i pieczątki nie są przenoszone, tylko tekst. Z dokumentu, w którym są tabele, przenoszone są same tabele.
- **Sprawdź i popraw odczyt.** Po konwersji skanu pojawia się przycisk „✎ Sprawdź i popraw odczyt”. Otwiera okno, w którym po lewej jest zdjęcie strony (wyprostowane), a po prawej odczytane dane. Kliknięcie komórki zaznacza na zdjęciu ramką to miejsce. Przyciski „Poprzednia/Następna niepewna” przeskakują po żółtych komórkach. Po zapisaniu poprawek pliki wynikowe powstają od nowa (w tym samym formacie). Zdjęcia stron są usuwane razem z zadaniem, tak jak pliki wynikowe. Okna nie ma dla importu do SQL Servera (dane są już w bazie) ani dla bardzo dużych zadań (ponad 300 000 komórek).
- **Żółte komórki** (w podglądzie, w Excelu i w Wordzie) to miejsca, w których OCR nie był pewny. W Wordzie i w oknie poprawiania podświetlone są tylko niepewne słowa. Słowo jest niepewne, gdy OCR ocenił je nisko albo gdy nie ma go w słowniku języka polskiego, a OCR nie był go w pełni pewny (tak wychwytywane są literówki typu „rozpoczęcle”). Data typu 31.13.2025 też jest oznaczana. `???` oznacza, że w komórce coś jest wydrukowane, ale nie dało się tego odczytać. W CSV, JSON, DBF, PDF i SQL żółtych oznaczeń nie ma, dlatego skany najlepiej najpierw zapisać do Excela (tabele) lub Worda (pisma) i sprawdzić.
- **PESEL i NIP** są sprawdzane sumą kontrolną. Numer z błędną sumą jest oznaczany na żółto.
- **Zdjęcia z telefonu:** aplikacja sama odcina tło (biurko), prostuje kartkę zrobioną pod kątem i obraca stronę leżącą bokiem. Najlepiej robić zdjęcie z góry, przy dobrym świetle, tak aby cała kartka była widoczna.
- **Najlepsze skany:** 300 dpi, prosto położona kartka, tabela z ramkami. Tekst pisany ręcznie praktycznie się nie odczyta. Gdy skan jest zbyt słaby, pojawia się ostrzeżenie, żeby zeskanować dokument ponownie.
- **Czas:** ok. 5 s na stronę, a ok. 15 s, gdy strona leży bokiem lub do góry nogami. Limit stron w pliku ustawia `max_pages` w sekcji `[ocr]`.
- **Podgląd** skanu pokazuje tylko pierwszą stronę. Konwersja obejmuje wszystkie.

## Tryb pracy: bez logowania (domyślnie)

- **Każda przeglądarka dostaje własną, losową sesję.** Pliki są przypisane do tej sesji i w osobnym katalogu, więc **nie mieszają się**, nawet gdy wiele osób pracuje jednocześnie. Inna przeglądarka nie zobaczy cudzych plików, nawet znając adres.
- **„Zakończ i usuń moje pliki”** w prawym górnym rogu kasuje wszystkie pliki z serwera i zaczyna nową sesję. Warto z tego korzystać na komputerach używanych przez kilka osób.
- **Ograniczenia tego trybu:** aplikacja jest dostępna dla każdego w sieci wewnętrznej, a w dzienniku zapisywany jest tylko adres IP.
- **Logowanie można włączyć w każdej chwili** w `config.toml` (`[auth] mode = "windows"`). Używa wtedy loginu i hasła Windows/AD.

## Bezpieczeństwo w skrócie

- **Izolacja użytkowników.** Każde zadanie ma osobny katalog o losowej nazwie (256 bitów) i jest przypisane do zalogowanego konta. Inny użytkownik dostaje błąd 404 i nie wie nawet, że zadanie istnieje. Zostało to sprawdzone w testach automatycznych.
- **Automatyczne usuwanie.** Pliki źródłowe są kasowane zaraz po przetworzeniu, a wyniki po `retention_minutes` (domyślnie 60 min) albo po kliknięciu „Usuń pliki teraz”. Restart aplikacji czyści cały katalog roboczy.
- **Logowanie.** Domyślnie loginem i hasłem Windows/AD, sprawdzanymi przez system Windows serwera. Nie wymaga to żadnych zmian w AD, kont technicznych ani dostępu do danych AD. Hasło nie jest nigdzie zapisywane, a po 5 nieudanych próbach logowanie jest blokowane na 10 min.
- **Ochrona przeglądarki.** Ochrona CSRF (sprawdzanie Origin + token), nagłówki CSP, ochrona przed osadzaniem w ramkach (frame-ancestors), brak cache dla wyników.
- **Wysyłane pliki.** Akceptowane są tylko dozwolone rozszerzenia, obowiązuje limit rozmiaru i liczby plików. Archiwa ZIP mają zabezpieczenia przed „bombami ZIP” i ścieżkami `../`. Pliki XLSX są parsowane z `defusedxml`.
- **SQL Server.** Cały import odbywa się w jednej transakcji: jeśli cokolwiek się nie uda, nic nie zostaje zapisane. Istniejące tabele nie są nadpisywane, a usuwanie tabel w ogóle nie istnieje. Hasło do bazy jest szyfrowane mechanizmem Windows (DPAPI), a użytkownicy go nie widzą.
- **Dziennik zdarzeń** (`logi/dziennik.jsonl`). Zapisuje, kto, kiedy, jakim narzędziem i z jakim wynikiem przetwarzał pliki, **bez treści danych**. Nazwy plików trafiają do dziennika tylko po włączeniu `log_filenames`.

## Instalacja na serwerze Windows (dla działu IT)

1. Zainstaluj **Python 3.12 lub nowszy** (64-bit) z python.org dla wszystkich użytkowników. Do importu do SQL Servera potrzebny jest też **ODBC Driver 17 lub 18 for SQL Server**.
2. Skopiuj katalog aplikacji, np. do `C:\Aplikacje\konwerter`.
3. Utwórz środowisko i zainstaluj biblioteki:
   ```powershell
   cd C:\Aplikacje\konwerter
   py -m venv .venv
   .\.venv\Scripts\python -m pip install -r requirements.txt
   ```
4. Skopiuj `config.example.toml` jako `config.toml` i ustaw:
   - `[server] host = "0.0.0.0"` oraz **certyfikat HTTPS** (`ssl_certfile`, `ssl_keyfile`) z wewnętrznego CA. Bez HTTPS hasła szłyby przez sieć otwartym tekstem.
   - `[auth] mode = "none"` (bez logowania, domyślnie) albo `"windows"` (logowanie kontem AD). Przy `"windows"` opcjonalnie `allowed_group = "FIRMA\\Konwerter-Uzytkownicy"` oraz `admins = ["FIRMA\\login"]` (administratorzy mają dostęp do podglądu dziennika).
5. Uruchom aplikację jako **usługę Windows** na osobnym koncie, np. `FIRMA\svc_konwerter`, przez NSSM albo Harmonogram zadań. Polecenie startowe:
   ```
   C:\Aplikacje\konwerter\.venv\Scripts\python.exe C:\Aplikacje\konwerter\start.py
   ```
   Aplikacja działa w jednym procesie, bo sesje i zadania są trzymane w pamięci. Przy około 200 użytkownikach, z których kilku pracuje jednocześnie, to wystarcza: równoległość ustawia `workers` w `config.toml`.
6. Uprawnienia NTFS: katalog aplikacji, a zwłaszcza `config.toml`, `dane_robocze` i `logi`, ma być dostępny tylko dla konta usługi i administratorów.
7. W zaporze otwórz port aplikacji (domyślnie 8000, można ustawić 443) **tylko dla sieci wewnętrznej**.

### SQL Server (opcjonalnie)

**Wariant zalecany (bez hasła):** administrator SQL nadaje uprawnienia kontu usługi aplikacji:
```sql
CREATE LOGIN [FIRMA\svc_konwerter] FROM WINDOWS;
USE Archiwum;
CREATE USER [FIRMA\svc_konwerter] FOR LOGIN [FIRMA\svc_konwerter];
CREATE SCHEMA import AUTHORIZATION dbo;
GRANT CREATE TABLE TO [FIRMA\svc_konwerter];
GRANT ALTER, INSERT, SELECT ON SCHEMA::import TO [FIRMA\svc_konwerter];
```
Te uprawnienia działają tylko w schemacie `import`, więc reszta bazy jest dla aplikacji niedostępna. Sama aplikacja nigdy nie usuwa ani nie nadpisuje tabel.

Następnie w `config.toml` dodaj sekcję `[[sql_targets]]` (wzór jest w `config.example.toml`) z `trusted = true`. Baz może być kilka, a każdą można ograniczyć do wybranej grupy AD (`allowed_group`).

**Wariant z loginem SQL:** uruchom `python -m tools.zaszyfruj_haslo` na serwerze i wklej wynik jako `password_dpapi`.

### OCR – odczyt skanów

**Nic nie trzeba instalować.** Tesseract 5.4.0.20240606 (64-bit, wydanie UB Mannheim, licencja Apache 2.0) jest dołączony w `ocr/tesseract`, a polski plik językowy w `ocr/tessdata`. Słownik do wykrywania literówek (`ocr/tessdata/pol_slowa.txt.gz`, ok. 385 tys. słów) to lista słów wyciągnięta z tego samego pliku językowego (`combine_tessdata -u` i `dawg2wordlist`), więc nie pochodzi z żadnego dodatkowego źródła. Kopiuje się razem z katalogiem aplikacji, bez wpisów w systemie i bez uprawnień administratora. Sumy kontrolne plików są w `ocr/tesseract/SHA256SUMS.txt`.

- Jeżeli na serwerze działa AppLocker, WDAC lub podobna blokada programów, trzeba dopuścić `ocr\tesseract\tesseract.exe` (tak samo jak `python.exe`).
- Aktualizacja: podmień pliki w `ocr/tesseract` albo wskaż inną wersję w `config.toml`, w sekcji `[ocr]`, jako `path`.
- Wyłączenie: `[ocr] enabled = false`. Reszta aplikacji działa normalnie.
- **Zalecane: zablokuj Tesseractowi ruch wychodzący** (PowerShell jako administrator):
  ```powershell
  New-NetFirewallRule -DisplayName "Konwerter - Tesseract bez sieci" -Direction Outbound -Program "C:\Aplikacje\konwerter\ocr\tesseract\tesseract.exe" -Action Block
  ```
  Dla samej aplikacji (`python.exe`) warto zablokować ruch do internetu na zaporze sieciowej. Jeżeli włączony jest import do SQL Servera, zostaw dostęp do tego jednego serwera.

**Jak to działa.** Aplikacja uruchamia `tesseract.exe` jako osobny proces i podaje mu obraz strony bezpośrednio z pamięci (stdin), a wynik odbiera przez stdout. Katalog tymczasowy procesu to katalog danego zadania, usuwany po przetworzeniu. Liczba procesów OCR naraz jest ograniczona (liczba rdzeni − 1), więc długi skan jednej osoby nie blokuje serwera innym, ale przy wielu skanach naraz trzeba dłużej czekać.

**Uwaga dla audytu.** Niektóre wydania Tesseracta zawierają bibliotekę sieciową libcurl (potrafią otworzyć obraz spod adresu URL). Testowana wersja 5.4.0.20240606 jej nie ma; inną można sprawdzić poleceniem `tesseract --version`. Biblioteka Tesseracta ma też nieużywany tu kod gniazd sieciowych dla podglądu diagnostycznego (ScrollView). Konwerter i tak nie przekazuje Tesseractowi żadnych adresów, a powyższa reguła zapory jest dodatkowym zabezpieczeniem.

### LibreOffice (opcjonalnie)
Zainstaluj LibreOffice na serwerze i ustaw `[libreoffice] path = "C:\\Program Files\\LibreOffice\\program\\soffice.exe"`. Pojawi się wtedy narzędzie Word/Excel → PDF i obsługa plików `.ods`.

## Uruchomienie testowe (na własnym komputerze)

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m tools.generuj_pliki_testowe
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python start.py
```
Następnie otwórz <http://127.0.0.1:8000>. Bez pliku `config.toml` aplikacja działa bez logowania i jest dostępna tylko z tego komputera.

Pliki testowe w katalogu `pliki_testowe/` zawierają wyłącznie **zmyślone dane**:

| Plik | Co sprawdza |
|---|---|
| `dbf/pracownicy_foxpro_cp852` | FoxPro 2.x z memo, jedno memo ma ponad 200 000 znaków, jest błędna data i 2 rekordy usunięte |
| `dbf/kontrahenci_bez_strony_kodowej` | brak znacznika kodowania, czyli przypadek „trzeba najpierw otworzyć w FoxPro” |
| `dbf/klienci_mazovia` | kodowanie Mazovia bez znacznika |
| `dbf/faktury_visual_foxpro_cp1250` | Visual FoxPro z typami Integer, Currency, DateTime i memo |
| `dbf/rejestr_duzy_100k` | 100 000 rekordów (konwersja do CSV trwa ok. 4 s) |
| `dbf/pracownicy_w_zipie.zip` | DBF + FPT w jednym archiwum |
| `excel/lista_plac_2_arkusze.xlsx` | 2 arkusze, PESEL z zerem na początku |
| `excel/dzial_*.xlsx` | do łączenia (kolumny w innej kolejności) |
| `excel/kontrahenci_windows1250.csv` | Windows-1250, średnik, kwoty w formacie `1 234,56` |
| `pdf/zestawienie_naleznosci_tabela.pdf` | tabela na 2 stronach → Excel |
| `pdf/dokument_1/2_3_strony.pdf` | do łączenia i dzielenia |
| `skany/*.pdf, *.jpg, *.png` | odczyt skanów (OCR); pliki `*_WZOR.csv` zawierają poprawne dane do porównania |

## Dodawanie nowych narzędzi
Nowe narzędzie to funkcja `handle_...` i wpis w `build_tools()` w `app/tools.py`. Formularz, kolejka zadań, izolacja i usuwanie plików działają automatycznie.

Dane tabelaryczne płyną tak: `load_frames()` (dowolny plik → `pandas.DataFrame`) → ewentualne przekształcenia na DataFrame → `emit_tables()` (DataFrame → wybrany format). Nowy format wejściowy wymaga więc tylko funkcji czytającej, a nowy format wyjściowy tylko funkcji zapisującej. Łatwo też dodać przekształcenia, np. wybór i zmianę nazw kolumn, filtrowanie wierszy czy sortowanie.
