import re
import sqlite3
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .table_file import csv_to_sqlite

ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


@dataclass
class Column:
    table: str
    name: str
    type: str
    is_key: bool = False
    is_main: bool = False
    note: str = ""
    source: str = ""


@dataclass
class Result:
    rows: list = field(default_factory=list)
    names: list = field(default_factory=list)
    error: str = ""
    cut: bool = False

    @property
    def ok(self):
        return not self.error


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def only_reading(action, first, second, *_):
    if action == sqlite3.SQLITE_PRAGMA and first == "data_version" and second is None:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in ("load_extension", "fts3_tokenizer"):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in ALLOWED else sqlite3.SQLITE_DENY


class Database:
    changes = ()
    dialect, row_id, nulls_first_when = "sqlite", "rowid", "asc"
    rules = ("SQLite has no YEAR() or MONTH(), use strftime('%Y', column). Put names with spaces or signs in backticks. "
             "Dates like 201305 are not full dates, so use substr on them. ")

    def __init__(self, path, seconds=10, max_rows=50000):
        self.path = Path(path).resolve()
        self.name = str(self.path)
        if not self.path.is_file():
            raise FileNotFoundError(f"no database at {path}")
        self.seconds = seconds
        self.max_rows = max_rows
        self.columns, self.links = self._read_schema()

    def mark(self, name):
        return f"`{name}`"

    def _connect(self):
        con = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", errors="replace")
        return con

    def _read_schema(self):
        con = self._connect()
        try:
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.DatabaseError as e:
            con.close()
            raise ValueError("another program is using this database, close it and try again" if "locked" in str(e) else "this file is not a SQLite database") from e
        try:
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
            columns, links = [], []
            for table in tables:
                try:
                    keys = con.execute(f"PRAGMA foreign_key_list({quote(table)})").fetchall()
                    info = con.execute(f"PRAGMA table_info({quote(table)})").fetchall()
                except sqlite3.Error:
                    continue
                linked = {k[3] for k in keys}
                for c in info:
                    columns.append(Column(table, c[1], c[2] or "", bool(c[5]) or c[1] in linked, bool(c[5])))
                links += [(table, k[3], k[2], k[4]) for k in keys]
            first_key = {}
            for c in columns:
                if c.is_main:
                    first_key.setdefault(c.table.lower(), c.name)
            links = [(a, b, c, d or first_key.get(c.lower(), "")) for a, b, c, d in links]
            return columns, links
        finally:
            con.close()

    def run(self, sql):
        con = self._connect()
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000_000)
        end = time.monotonic() + self.seconds
        con.set_progress_handler(lambda: time.monotonic() > end, 10000)
        con.set_authorizer(only_reading)
        try:
            cur = con.execute(sql)
            if cur.description is None:
                return Result(error="not a SELECT query")
            rows = cur.fetchmany(self.max_rows + 1)
            return Result(rows[:self.max_rows], [d[0] for d in cur.description], cut=len(rows) > self.max_rows)
        except (sqlite3.Error, sqlite3.Warning, ValueError, OverflowError, MemoryError) as e:
            text = str(e) or type(e).__name__
            return Result(error=f"stopped after {self.seconds} seconds" if text == "interrupted" else text)
        finally:
            con.close()

    def samples(self, table, column, limit=2000):
        got = self.run(f"SELECT DISTINCT {quote(column)} FROM {quote(table)} WHERE length({quote(column)}) BETWEEN 2 AND 60 LIMIT {int(limit)}")
        return [str(r[0]) for r in got.rows]


def open_database(target, **options):
    if re.match(r"postgres(ql)?://", str(target)):
        try:
            from .postgres import Postgres
        except ImportError as e:
            raise RuntimeError('PostgreSQL needs one more package: pip install "psycopg[binary]"') from e
        return Postgres(target, **options)
    kind = Path(target).suffix.lower()
    if kind in (".csv", ".tsv", ".xlsx", ".xlsm"):
        if not Path(target).is_file():
            raise FileNotFoundError(f"no file at {target}")
        folder = tempfile.TemporaryDirectory(prefix="second-look-")
        copy = Path(folder.name) / "table.db"
        if kind in (".csv", ".tsv"):
            about = csv_to_sqlite(target, copy)
        else:
            try:
                from .excel_file import excel_to_sqlite
            except ImportError as e:
                raise RuntimeError("Excel files need one more package: pip install openpyxl") from e
            try:
                about = excel_to_sqlite(target, copy)
            except (zipfile.BadZipFile, KeyError) as e:
                raise ValueError("this file is not an Excel file") from e
        db = Database(copy, **options)
        for column in db.columns:
            column.note = about.get(f"{column.table}.{column.name}") or column.note
        db.changes = [f"{place}: {what}" for place, what in about.items()]
        db.name, db.folder = str(Path(target).resolve()), folder
        return db
    return Database(target, **options)
