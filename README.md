# oid_proj

## konwerter_biurowy

Wewnętrzna aplikacja webowa do konwersji plików biurowych: Excel, CSV, JSON, PDF, FoxPro DBF (z polami memo), SQL Server, Word, a także skany i zdjęcia (OCR).

- Wszystko działa na serwerze firmy, bez usług w chmurze. OCR (Tesseract) jest dołączony w `konwerter_biurowy/ocr` i nie potrzebuje internetu.
- Pliki każdej osoby są w osobnym, losowym katalogu zadania i są usuwane po przetworzeniu i po upływie czasu przechowywania.
- Po odczycie skanu można porównać wynik ze zdjęciem strony i poprawić błędy przed pobraniem pliku.

Instalacja, konfiguracja i opis bezpieczeństwa: [konwerter_biurowy/INSTRUKCJA.md](konwerter_biurowy/INSTRUKCJA.md).

Pliki testowe (wyłącznie fikcyjne dane) tworzy polecenie `python -m tools.generuj_pliki_testowe`, uruchomione w katalogu `konwerter_biurowy`.
