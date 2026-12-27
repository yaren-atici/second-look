import sqlite3

import pytest

from second_look.database import Database, open_database

BAD = [
    "DELETE FROM orders",
    "DROP TABLE orders",
    "UPDATE orders SET total = 1",
    "INSERT INTO orders VALUES (9, 1, 1, 1)",
    "WITH x AS (SELECT 1) DELETE FROM orders",
    "CREATE TABLE z (a)",
    "CREATE TEMP TABLE z (a)",
    "PRAGMA writable_schema = 1",
    "SELECT load_extension('x')",
    "SELECT fts3_tokenizer('simple')",
    "SELECT 1; DROP TABLE orders",
    "SELECT randomblob(900000000)",
    "",
]


@pytest.mark.parametrize("sql", BAD)
def test_dangerous_queries_are_refused(shop, sql):
    before = shop.path.read_bytes()
    assert not shop.run(sql).ok
    assert shop.path.read_bytes() == before


def test_no_new_files(shop, tmp_path):
    for sql in (f"ATTACH '{tmp_path}/x.db' AS x", f"VACUUM INTO '{tmp_path}/y.db'"):
        assert not shop.run(sql).ok
    assert [p.name for p in tmp_path.iterdir()] == ["shop.db"]


def test_endless_query_is_stopped(shop):
    got = shop.run("WITH RECURSIVE a(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM a) SELECT count(*) FROM a")
    assert "stopped after" in got.error


def test_rows_are_limited(shop):
    shop.max_rows = 2
    got = shop.run("SELECT * FROM items")
    assert len(got.rows) == 2 and got.cut


def test_schema(shop):
    assert ("orders", "customer_id", "customers", "id") in shop.links
    assert next(c for c in shop.columns if c.name == "customer_id").is_key


def test_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        Database(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_one_broken_view_does_not_close_the_whole_database(tmp_path):
    with sqlite3.connect(tmp_path / "old.db") as con:
        con.executescript("CREATE TABLE a (id INTEGER); CREATE TABLE b (id INTEGER); CREATE VIEW v AS SELECT * FROM b; DROP TABLE b")
    db = open_database(tmp_path / "old.db")
    assert [c.table for c in db.columns] == ["a"]


def test_a_locked_database_says_so(tmp_path):
    con = sqlite3.connect(tmp_path / "busy.db", isolation_level=None)
    con.execute("CREATE TABLE a (id INTEGER)")
    con.execute("BEGIN EXCLUSIVE")
    with pytest.raises(ValueError, match="another program"):
        open_database(tmp_path / "busy.db")
    con.close()
