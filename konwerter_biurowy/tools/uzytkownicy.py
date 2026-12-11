"""Konta lokalne (tylko gdy w config.toml auth.mode = "local").

    python -m tools.uzytkownicy dodaj jan.kowalski
    python -m tools.uzytkownicy usun jan.kowalski
    python -m tools.uzytkownicy lista
"""
import getpass
import sys

from app.auth import delete_local_user, load_local_users, save_local_user

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("dodaj", "usun", "lista"):
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "lista":
        for u in sorted(load_local_users()):
            print(u)
        sys.exit(0)
    if len(sys.argv) < 3:
        sys.exit("Podaj login.")
    login = sys.argv[2]
    if cmd == "dodaj":
        p1 = getpass.getpass("Haslo (min. 10 znakow): ")
        p2 = getpass.getpass("Powtorz haslo: ")
        if p1 != p2:
            sys.exit("Hasla sie roznia.")
        save_local_user(login, p1)
        print(f"Zapisano konto {login}.")
    else:
        print("Usunieto." if delete_local_user(login) else "Nie ma takiego konta.")
