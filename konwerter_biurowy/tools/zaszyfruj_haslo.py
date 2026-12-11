"""Szyfruje haslo do SQL Server (DPAPI Windows) do wklejenia w config.toml jako password_dpapi.

    python -m tools.zaszyfruj_haslo              # zakres komputera (domyslnie)
    python -m tools.zaszyfruj_haslo --uzytkownik # tylko konto, ktore uruchamia polecenie

Uruchom NA SERWERZE aplikacji - zaszyfrowanego hasla nie da sie odczytac na innym komputerze.
"""
import getpass
import sys

from app.winsec import dpapi_decrypt, dpapi_encrypt

if __name__ == "__main__":
    machine = "--uzytkownik" not in sys.argv
    pw = getpass.getpass("Haslo SQL (nie bedzie widoczne): ")
    if not pw:
        sys.exit("Puste haslo - przerwano.")
    enc = dpapi_encrypt(pw, machine_scope=machine)
    assert dpapi_decrypt(enc) == pw
    print("\nWklej do config.toml w sekcji [[sql_targets]]:\n")
    print(f'password_dpapi = "{enc}"')
