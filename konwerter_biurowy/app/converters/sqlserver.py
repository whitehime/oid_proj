"""Eksport tabel do SQL Server: skrypt .sql albo bezposredni import (pyodbc, jedna transakcja)."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ..config import SqlTarget
from ..jobs import UserError
from .tables import Column, TableSource

_IDENT_RE = re.compile(r"^[^\W\d]\w{0,127}$", re.UNICODE)
INSERT_BATCH = 2000


def validate_identifier(name: str, what: str = "Nazwa tabeli") -> str:
    name = (name or "").strip()
    if not _IDENT_RE.match(name):
        raise UserError(f"{what} '{name}' jest niepoprawna. Dozwolone: litery, cyfry i _, "
                        "zaczynając od litery (maks. 128 znaków).")
    return name


def table_name_from_file(stem: str) -> str:
    name = re.sub(r"\W+", "_", stem, flags=re.UNICODE).strip("_") or "import"
    if not re.match(r"^[^\W\d]", name):
        name = "T_" + name
    return name[:128]


def q(ident: str) -> str:
    return "[" + ident.replace("]", "]]") + "]"


def unique_column_names(columns: list[Column]) -> list[str]:
    used: set[str] = set()
    out = []
    for i, c in enumerate(columns, start=1):
        base = (str(c.name).strip() or f"KOLUMNA_{i}")[:120]
        name, n = base, 1
        while name.lower() in used:
            n += 1
            name = f"{base}_{n}"
        used.add(name.lower())
        out.append(name)
    return out


def sql_type(c: Column) -> str:
    if c.kind == "text":
        if c.long or c.length <= 0 or c.length > 4000:
            return "NVARCHAR(MAX)"
        return f"NVARCHAR({c.length})"
    if c.kind == "int":
        return "BIGINT" if c.length == -1 else "INT"
    if c.kind == "decimal":
        p = min(38, max(1, c.precision))
        s = min(c.scale, p)
        return f"DECIMAL({p},{s})"
    return {"float": "FLOAT", "date": "DATE", "datetime": "DATETIME2(3)", "bool": "BIT",
            "binary": "VARBINARY(MAX)"}.get(c.kind, "NVARCHAR(MAX)")


def create_table_sql(full_name: str, columns: list[Column], names: list[str]) -> str:
    cols = ",\n".join(f"    {q(n)} {sql_type(c)} NULL" for n, c in zip(names, columns))
    return f"CREATE TABLE {full_name} (\n{cols}\n);"


def _literal(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, Decimal)):
        return format(v, "f") if isinstance(v, Decimal) else str(v)
    if isinstance(v, float):
        return "NULL" if v != v else repr(v)
    if isinstance(v, dt.datetime):
        return "'" + v.strftime("%Y-%m-%dT%H:%M:%S.") + f"{v.microsecond // 1000:03d}'"
    if isinstance(v, dt.date):
        return "'" + v.isoformat() + "'"
    if isinstance(v, (bytes, bytearray)):
        return "0x" + bytes(v).hex()
    return "N'" + str(v).replace("\x00", "").replace("'", "''") + "'"


def _prepare_value(c: Column, v: Any) -> Any:
    if v is None:
        return None
    if c.kind == "text" and not isinstance(v, str):
        return str(v)
    if isinstance(v, str):
        v = v.replace("\x00", "")
        if c.kind == "text" and not c.long and 0 < c.length < len(v):
            return v  # SQL zglosi blad - nie obcinamy po cichu
    if c.kind == "int" and isinstance(v, float) and v.is_integer():
        return int(v)
    if c.kind == "decimal" and isinstance(v, float):
        return Decimal(repr(v))
    return v


def write_sql_script(sources: list[tuple[TableSource, str]], path: Path, schema: str, if_exists: str,
                     progress: Callable[[int], None] | None = None) -> None:
    """Skrypt .sql: CREATE TABLE + INSERT w jednej transakcji (wszystko albo nic)."""
    schema = validate_identifier(schema, "Schemat")
    done = 0
    with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write("-- Wygenerowane przez Konwerter biurowy\n")
        f.write("SET XACT_ABORT ON;\nSET NOCOUNT ON;\nBEGIN TRANSACTION;\n\n")
        created: set[str] = set()
        for src, table in sources:
            table = validate_identifier(table)
            full = f"{q(schema)}.{q(table)}"
            names = unique_column_names(src.columns)
            if table.lower() not in created:
                created.add(table.lower())
                if if_exists == "append":
                    f.write(f"IF OBJECT_ID(N'{full}', N'U') IS NULL\n{create_table_sql(full, src.columns, names)}\n\n")
                else:
                    f.write(f"IF OBJECT_ID(N'{full}', N'U') IS NOT NULL\n"
                            f"    THROW 50000, N'Tabela {full} już istnieje - przerwano bez zmian.', 1;\n")
                    f.write(create_table_sql(full, src.columns, names) + "\n\n")
            col_list = ", ".join(q(n) for n in names)
            batch: list[str] = []

            def flush():
                if batch:
                    f.write(f"INSERT INTO {full} ({col_list}) VALUES\n" + ",\n".join(batch) + ";\n")
                    batch.clear()

            for row in src.rows():
                vals = [_literal(_prepare_value(c, v)) for c, v in zip(src.columns, row)]
                batch.append("(" + ", ".join(vals) + ")")
                if len(batch) >= 1000:   # limit SQL Server dla jednego INSERT ... VALUES
                    flush()
                done += 1
                if progress and done % 5000 == 0:
                    progress(done)
            flush()
            f.write("\n")
        f.write("COMMIT TRANSACTION;\n")


def connection_string(t: SqlTarget) -> str:
    def esc(v: str) -> str:
        return "{" + v.replace("}", "}}") + "}"
    parts = [f"DRIVER={esc(t.driver)}", f"SERVER={esc(t.server)}", f"DATABASE={esc(t.database)}",
             f"Encrypt={t.encrypt}", f"TrustServerCertificate={t.trust_server_certificate}",
             "APP=Konwerter biurowy"]
    if t.trusted:
        parts.append("Trusted_Connection=yes")
    else:
        from ..winsec import dpapi_decrypt
        parts += [f"UID={esc(t.username)}", f"PWD={esc(dpapi_decrypt(t.password_dpapi))}"]
    return ";".join(parts)


def _friendly_db_error(e: Exception) -> str:
    msg = str(e)
    low = msg.lower()
    if "login failed" in low or "18456" in low:
        return "Serwer SQL odrzucił logowanie aplikacji. Skontaktuj się z administratorem."
    if "permission" in low or "229" in low or "262" in low:
        return "Brak uprawnień w bazie (np. do tworzenia tabel). Skontaktuj się z administratorem."
    if "08001" in low or "timeout" in low or "network" in low:
        return "Nie można połączyć się z serwerem SQL. Sprawdź, czy serwer działa."
    return "Błąd bazy danych: " + msg[:400]


class SqlImporter:
    """Bezposredni import - wszystkie tabele zadania w JEDNEJ transakcji."""

    def __init__(self, target: SqlTarget):
        self.target = target
        self.schema = validate_identifier(target.schema, "Schemat")
        self.conn = None

    def __enter__(self):
        try:
            import pyodbc
        except ImportError as e:
            raise UserError("Brak biblioteki pyodbc na serwerze.") from e
        try:
            self.conn = pyodbc.connect(connection_string(self.target), autocommit=False, timeout=15)
        except pyodbc.Error as e:
            raise UserError(_friendly_db_error(e)) from None
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.conn is None:
            return False
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()
        return False

    def import_table(self, src: TableSource, table: str, if_exists: str,
                     progress: Callable[[int], None] | None = None, check_cancel: Callable[[], None] | None = None
                     ) -> int:
        import pyodbc
        table = validate_identifier(table)
        full = f"{q(self.schema)}.{q(table)}"
        names = unique_column_names(src.columns)
        cur = self.conn.cursor()
        try:
            cur.execute("SELECT OBJECT_ID(?, N'U')", full)
            exists = cur.fetchone()[0] is not None
            if exists and if_exists != "append":
                raise UserError(f"Tabela {self.schema}.{table} już istnieje. Wybierz inną nazwę albo tryb "
                                "'dopisz do istniejącej'. Nic nie zostało zmienione.")
            if exists:
                cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=? AND TABLE_NAME=?",
                            self.schema, table)
                existing = {r[0].lower() for r in cur.fetchall()}
                missing = [n for n in names if n.lower() not in existing]
                if missing:
                    raise UserError(f"Tabela {self.schema}.{table} nie ma kolumn: {', '.join(missing[:10])}. "
                                    "Struktura pliku nie pasuje - nic nie zostało zmienione.")
            else:
                cur.execute(create_table_sql(full, src.columns, names))
            sql = f"INSERT INTO {full} ({', '.join(q(n) for n in names)}) VALUES ({', '.join('?' * len(names))})"
            cur.fast_executemany = True
            sizes = []
            for c in src.columns:
                if c.kind == "text" and (c.long or c.length <= 0 or c.length > 4000):
                    sizes.append((pyodbc.SQL_WLONGVARCHAR, 0, 0))
                elif c.kind == "binary":
                    sizes.append((pyodbc.SQL_LONGVARBINARY, 0, 0))
                else:
                    sizes.append(None)
            total = 0
            batch: list[list[Any]] = []
            for row in src.rows():
                batch.append([_prepare_value(c, v) for c, v in zip(src.columns, row)])
                if len(batch) >= INSERT_BATCH:
                    if check_cancel:
                        check_cancel()
                    if any(sizes):
                        cur.setinputsizes(sizes)
                    cur.executemany(sql, batch)
                    total += len(batch)
                    batch.clear()
                    if progress:
                        progress(total)
            if batch:
                if any(sizes):
                    cur.setinputsizes(sizes)
                cur.executemany(sql, batch)
                total += len(batch)
            return total
        except pyodbc.Error as e:
            raise UserError(_friendly_db_error(e) + " Wszystkie zmiany wycofano.") from None
        finally:
            cur.close()
