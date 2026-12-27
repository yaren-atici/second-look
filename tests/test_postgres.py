import os

import pytest

psycopg = pytest.importorskip("psycopg")

from second_look.checks import run_checks
from second_look.database import open_database
from second_look.postgres import Postgres, PostgresError, refuse

ADMIN = os.environ.get("SECOND_LOOK_TEST_PG")
needs_server = pytest.mark.skipif(not ADMIN, reason="set SECOND_LOOK_TEST_PG to an admin address of an empty test server")

BAD = [
    "DELETE FROM orders",
    "SELECT 1; DROP TABLE orders",
    "WITH x AS (DELETE FROM orders RETURNING 1) SELECT * FROM x",
    "SELECT * INTO copy_of FROM orders",
    "SELECT * FROM orders FOR UPDATE",
    "COPY orders TO PROGRAM 'id'",
    "SELECT pg_read_file('/etc/passwd')",
    'SELECT "pg_sleep"(20)',
    "SELECT PG_CATALOG.PG_SLEEP(20)",
    "SELECT set_config('transaction_read_only', 'off', false)",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM pg_catalog.pg_authid",
    "SELECT * FROM (SELECT passwd FROM pg_shadow) x",
    "SELECT * FROM information_schema.tables",
    "DO $$ BEGIN END $$",
    "",
]


@pytest.mark.parametrize("sql", BAD)
def test_dangerous_queries_are_refused(sql):
    assert refuse(sql)


@pytest.mark.parametrize("sql", ["SELECT 1", "WITH x AS (SELECT 1 AS a) SELECT a FROM x", "SELECT 'a;b' AS t UNION SELECT 'c'", "SELECT count(*) FROM orders o"])
def test_normal_queries_are_allowed(sql):
    assert refuse(sql) == ""


@pytest.mark.parametrize("end", ["?password=secret", "?pass%77ord=secret", "?sslmode=prefer&password=secret", "?sslpassword=secret"])
def test_password_at_the_end_of_the_address_is_refused(end):
    with pytest.raises(PostgresError, match="password"):
        Postgres("postgresql://reader@localhost/shop" + end)


@needs_server
def test_address_can_not_turn_writing_on(shop):
    again = Postgres(shop.address + "?options=-c%20default_transaction_read_only%3Doff", schema="second_look_test")
    with again._connect() as con:
        assert con.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"


def test_password_in_the_address_is_refused():
    with pytest.raises(PostgresError, match="password"):
        Postgres("postgresql://reader:secret@localhost/shop")


@pytest.fixture
def shop(monkeypatch):
    with psycopg.connect(ADMIN, autocommit=True) as con:
        con.execute("DROP SCHEMA IF EXISTS second_look_test CASCADE")
        con.execute("CREATE SCHEMA second_look_test")
        con.execute("SET search_path = second_look_test")
        con.execute("""
            CREATE TABLE customers (id int PRIMARY KEY, name text, city text);
            CREATE TABLE orders (id int PRIMARY KEY, customer_id int REFERENCES customers, total numeric, rating int, placed timestamp);
            CREATE TABLE items (id int PRIMARY KEY, order_id int REFERENCES orders, product text);
            COMMENT ON COLUMN orders.total IS 'paid by the customer, in zloty';
            INSERT INTO customers VALUES (1, 'Ada', 'Gdynia'), (2, 'Bo', 'Gdansk'), (3, 'Cy', 'Gdynia');
            INSERT INTO orders VALUES (1, 1, 100, 5, '2024-05-01 09:00'), (2, 1, 50, NULL, '2024-05-02 09:00'), (3, 2, 100, 3, '2024-05-03 09:00');
            INSERT INTO items VALUES (1, 1, 'pen'), (2, 1, 'mug'), (3, 2, 'pen'), (4, 3, 'cap');
            DROP ROLE IF EXISTS second_look_reader;
            CREATE ROLE second_look_reader LOGIN PASSWORD 'only-for-tests';
            GRANT USAGE ON SCHEMA second_look_test TO second_look_reader;
            GRANT SELECT, DELETE ON ALL TABLES IN SCHEMA second_look_test TO second_look_reader""")
        place = con.info
        monkeypatch.setenv("PGPASSWORD", "only-for-tests")
        yield open_database(f"postgresql://second_look_reader@{place.host}:{place.port}/{place.dbname}", seconds=2, schema="second_look_test")
        con.execute("DROP SCHEMA second_look_test CASCADE")
        con.execute("DROP ROLE second_look_reader")


@needs_server
def test_schema_and_comments(shop):
    assert ("orders", "customer_id", "customers", "id") in shop.links
    total = next(c for c in shop.columns if c.name == "total")
    assert total.note.startswith("paid by") and total.source == "comment on orders.total"
    assert "Gdynia" in shop.samples("customers", "city")
    assert "only-for-tests" not in shop.name + shop.address


@needs_server
def test_even_an_account_that_may_delete_cannot(shop):
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        with shop._connect() as con:
            con.execute("DELETE FROM items")
    assert shop.run("SELECT count(*) FROM items").rows == [(4,)]


@needs_server
def test_admin_account_is_refused(shop, monkeypatch):
    monkeypatch.delenv("PGPASSWORD")
    with psycopg.connect(ADMIN) as con:
        i = con.info
        monkeypatch.setenv("PGPASSWORD", i.password)
        with pytest.raises(PostgresError, match="read only"):
            Postgres(f"postgresql://{i.user}@{i.host}:{i.port}/{i.dbname}")


@needs_server
def test_slow_query_is_stopped(shop):
    assert "stopped after" in shop.run("SELECT count(*) FROM generate_series(1, 100000000) a, generate_series(1, 1000) b").error


CASES = [
    ("SELECT count(*) / 2 FROM orders", {"division"}),
    ("SELECT id FROM orders ORDER BY rating DESC LIMIT 1", {"nulls"}),
    ("SELECT id FROM orders ORDER BY rating DESC NULLS LAST LIMIT 1", set()),
    ("SELECT id FROM orders ORDER BY rating LIMIT 1", set()),
    ("SELECT id FROM orders ORDER BY total DESC LIMIT 1", {"tie"}),
    ("SELECT sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id", {"repeats"}),
    ("SELECT count(*) FROM orders WHERE placed > '2024-05-01'", {"dates"}),
    ("SELECT name FROM customers WHERE city = 'gdynia'", {"empty", "unknown"}),
    ("SELECT avg(total) FROM orders", set()),
]


@needs_server
@pytest.mark.parametrize("sql, expected", CASES)
def test_checks_on_postgres(shop, sql, expected):
    result = shop.run(sql)
    assert result.ok, result.error
    assert set(run_checks(shop, sql, result)) == expected
