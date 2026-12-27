import datetime
import getpass
import logging
import os
import sys
import uuid
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

import psycopg
import sqlglot
from sqlglot import exp

from .database import Column, Result, quote

logging.getLogger("sqlglot").setLevel(logging.ERROR)
RISKY = ("pg_", "lo_", "dblink", "set_config", "query_to_xml", "table_to_xml", "schema_to_xml", "database_to_xml", "cursor_to_xml",
         "http", "nextval", "setval", "txid_", "copy", "inet_server", "current_setting")
WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Copy, exp.Set, exp.Into, exp.Lock, exp.TruncateTable)
READ_ONLY_HELP = ("this account can change the database, use a read only one:\n"
                  "  CREATE ROLE reader LOGIN PASSWORD '...';\n  GRANT SELECT ON ALL TABLES IN SCHEMA public TO reader;")


class PostgresError(RuntimeError):
    pass


def refuse(sql):
    try:
        trees = [t for t in sqlglot.parse(sql, dialect="postgres") if t is not None]
    except (sqlglot.errors.SqlglotError, RecursionError):
        return "the query could not be read"
    if len(trees) != 1 or not isinstance(trees[0], (exp.Select, exp.SetOperation, exp.Subquery)):
        return "only one SELECT query is allowed"
    for node in trees[0].walk():
        if isinstance(node, WRITES):
            return "only reading is allowed"
        if isinstance(node, exp.Table) and (node.name.lower().startswith("pg_") or node.db.lower() in ("pg_catalog", "information_schema")):
            return "system tables are not allowed"
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name.startswith(RISKY):
                return f"{name} is not allowed"
    return ""


def plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.time, datetime.timedelta, uuid.UUID)):
        return str(value)
    if isinstance(value, (list, dict, tuple)):
        return repr(value)
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).hex()
    return value


class Postgres:
    dialect, row_id, nulls_first_when = "postgres", "ctid", "desc"
    rules = ("This is PostgreSQL. Put names with capital letters, spaces or signs in double quotes. "
             "Round needs numeric, so write round(x::numeric, 2). ")

    def __init__(self, address, seconds=10, max_rows=50000, schema="public"):
        parts = urlsplit(address)
        if parts.password or any("password" in key.lower() for key, _ in parse_qsl(parts.query, keep_blank_values=True)):
            raise PostgresError("do not write the password in the address, set PGPASSWORD or type it when asked")
        self.address, self.seconds, self.max_rows, self.schema = address, seconds, max_rows, schema
        self.name = f"postgres {parts.hostname or 'localhost'}{parts.path}"
        self.password = os.environ.get("PGPASSWORD")
        try:
            con = self._connect()
        except PostgresError:
            if self.password or not sys.stdin.isatty():
                raise
            self.password = getpass.getpass("Database password: ")
            con = self._connect()
        with con:
            if con.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
                raise PostgresError(READ_ONLY_HELP)
            self.columns, self.links = self._read_schema(con)

    def mark(self, name):
        return quote(name)

    def _connect(self):
        try:
            con = psycopg.connect(self.address, password=self.password, connect_timeout=10, autocommit=True,
                                  options=f"-c default_transaction_read_only=on -c statement_timeout={self.seconds * 1000} -c search_path={self.schema}")
        except psycopg.Error as e:
            raise PostgresError(f"could not connect: {str(e).strip().splitlines()[-1]}") from None
        return con

    def _read_schema(self, con):
        keys = con.execute("""
            SELECT c.contype, a.relname, x.attname, b.relname, y.attname
            FROM pg_constraint c
            JOIN pg_class a ON a.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = a.relnamespace
            CROSS JOIN LATERAL unnest(c.conkey, coalesce(c.confkey, c.conkey)) AS k(here, there)
            JOIN pg_attribute x ON x.attrelid = a.oid AND x.attnum = k.here
            LEFT JOIN pg_class b ON b.oid = c.confrelid
            LEFT JOIN pg_attribute y ON y.attrelid = b.oid AND y.attnum = k.there
            WHERE c.contype IN ('p', 'f') AND n.nspname = %s""", (self.schema,)).fetchall()
        main = {(t, c) for kind, t, c, _, _ in keys if kind == "p"}
        links = [(t, c, other, there) for kind, t, c, other, there in keys if kind == "f"]
        linked = {(t, c) for t, c, _, _ in links}
        rows = con.execute("""
            SELECT table_name, column_name, data_type,
                   coalesce(col_description(format('%%I.%%I', table_schema, table_name)::regclass, ordinal_position), '')
            FROM information_schema.columns WHERE table_schema = %s ORDER BY table_name, ordinal_position""", (self.schema,)).fetchall()
        columns = [Column(t, c, kind, (t, c) in main or (t, c) in linked, (t, c) in main, note, f"comment on {t}.{c}" if note else "")
                   for t, c, kind, note in rows]
        if not columns:
            raise PostgresError(f"no tables that this account can read in schema {self.schema}")
        return columns, links

    def run(self, sql):
        problem = refuse(sql)
        if problem:
            return Result(error=problem)
        try:
            with self._connect() as con, con.transaction(), con.cursor(name="second_look") as cur:
                cur.itersize = 5000
                cur.execute(sql.strip().rstrip(";"))
                rows = cur.fetchmany(self.max_rows + 1)
                names = [d.name for d in cur.description]
            return Result([tuple(plain(v) for v in r) for r in rows[:self.max_rows]], names, cut=len(rows) > self.max_rows)
        except psycopg.errors.QueryCanceled:
            return Result(error=f"stopped after {self.seconds} seconds")
        except (psycopg.Error, PostgresError, ValueError, OverflowError) as e:
            return Result(error=str(e).strip().splitlines()[0])

    def samples(self, table, column, limit=2000):
        c = quote(column)
        got = self.run(f"SELECT DISTINCT {c} FROM (SELECT {c}::text AS {c} FROM {quote(table)} LIMIT 100000) s "
                       f"WHERE length({c}) BETWEEN 2 AND 60 LIMIT {int(limit)}")
        return [str(r[0]) for r in got.rows]
