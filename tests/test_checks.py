import sqlite3

import pytest

from second_look.checks import run_checks
from second_look.database import Database

CASES = [
    ("SELECT * FROM customers WHERE city = 'gdynia'", {"empty", "unknown"}),
    ("SELECT max(total) FROM orders WHERE id > 99", {"empty"}),
    ("SELECT count(*) FROM orders WHERE id > 99", {"empty"}),
    ("SELECT count(*) / 2 FROM orders", {"division"}),
    ("SELECT count(*) / 2.0 FROM orders", set()),
    ("SELECT id FROM orders ORDER BY total DESC LIMIT 1", {"tie"}),
    ("SELECT total, id FROM orders ORDER BY total DESC LIMIT 1", {"tie"}),
    ("SELECT id FROM orders ORDER BY total LIMIT 1", set()),
    ("SELECT id FROM orders ORDER BY rating LIMIT 1", {"nulls"}),
    ("SELECT id FROM orders WHERE rating IS NOT NULL ORDER BY rating LIMIT 1", set()),
    ("SELECT sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id", {"repeats"}),
    ("SELECT sum(total) FROM orders JOIN items ON items.order_id = orders.id", {"repeats"}),
    ("SELECT count(DISTINCT o.id) FROM orders o JOIN items i ON i.order_id = o.id", set()),
    ("SELECT sum(o.total) FROM orders o JOIN customers c ON c.id = o.customer_id", set()),
    ("SELECT name FROM customers", set()),
    ("SELECT count(c.id) FROM customers c JOIN orders o ON o.customer_id = c.id", {"repeats"}),
    ("SELECT sum(CASE WHEN c.city = 'Gdynia' THEN 1 ELSE 0 END) FROM orders o JOIN customers c ON c.id = o.customer_id", set()),
    ("SELECT count(CASE WHEN i.product = 'pen' THEN o.id END) FROM orders o JOIN items i ON i.order_id = o.id", set()),
    ("SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id HAVING count(c.id) > 1", set()),
    ("SELECT c.name, count(c.id) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id", set()),
    ("SELECT c.city, count(c.id) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.city", {"repeats"}),
    ("SELECT o.id, sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id GROUP BY o.id", {"repeats"}),
    ("SELECT o.id, avg(o.total) FROM orders o JOIN items i ON i.order_id = o.id GROUP BY 1", set()),
    ("SELECT o.id AS n, sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id GROUP BY n", {"repeats"}),
    ("SELECT avg(o.rating) FROM orders o JOIN items i ON i.order_id = o.id WHERE o.id = 1", set()),
    ("SELECT id FROM orders WHERE total > 99 AND id = 1 OR id = 2", {"and_or"}),
    ("SELECT id FROM orders WHERE total > 99 AND (id = 1 OR id = 2)", set()),
    ("SELECT id FROM orders WHERE total > 0 AND id = 1 OR id = 2", set()),
]


@pytest.mark.parametrize("sql, expected", CASES)
def test_checks(shop, sql, expected):
    assert set(run_checks(shop, sql, shop.run(sql))) == expected


def test_broken_query_has_no_findings(shop):
    assert run_checks(shop, "SELECT nope FROM orders", shop.run("SELECT nope FROM orders")) == {}


def test_repeats_shows_both_numbers(shop):
    sql = "SELECT sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id"
    note = run_checks(shop, sql, shop.run(sql))["repeats"]
    assert "350" in note and "250" in note


COUNTED = [
    ("How many customers placed an order?", "SELECT count(*) FROM orders", True),
    ("How many customers placed an order?", "SELECT count(DISTINCT customer_id) FROM orders", False),
    ("How many customers ordered?", "SELECT count(*) FROM customers c JOIN orders o ON o.customer_id = c.id", True),
    ("How many orders did the customers place?", "SELECT count(*) FROM customers c JOIN orders o ON o.customer_id = c.id", False),
    ("How many of the customers placed an order?", "SELECT count(*) FROM orders", True),
    ("How many percent of customers paid over 60?", "SELECT count(CASE WHEN total > 60 THEN 1 END) * 100.0 / count(*) FROM orders", True),
    ("How many customers are there?", "SELECT count(*) FROM customers", False),
    ("What percentage of all customers paid over 60?", "SELECT sum(CASE WHEN total > 60 THEN 1 ELSE 0 END) * 100.0 / sum(CASE WHEN total > 0 THEN 1 ELSE 0 END) FROM orders", True),
    ("What is the ratio of big to small orders?", "SELECT sum(CASE WHEN total > 60 THEN 1 ELSE 0 END) * 1.0 / count(*) FROM orders", False),
    ("Count the orders customer 1 placed, the number of customer 1 orders", "SELECT count(*) FROM orders WHERE customer_id = 1", False),
]


@pytest.mark.parametrize("question, sql, warns", COUNTED)
def test_counts_what_was_asked(shop, question, sql, warns):
    assert ("counted" in run_checks(shop, sql, shop.run(sql), question)) == warns


def test_same_row_in_a_top_list(shop):
    sql = "SELECT total FROM orders ORDER BY total DESC, id LIMIT 2"
    assert "same_row" in run_checks(shop, sql, shop.run(sql))


def test_date_that_also_has_a_time(tmp_path):
    path = tmp_path / "visits.db"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE visits (seen TEXT); INSERT INTO visits VALUES ('2024-05-01 09:30:00'), ('2024-05-02 08:00:00');")
    con.close()
    db = Database(path)
    late = "SELECT count(*) FROM visits WHERE seen > '2024-05-01'"
    assert "dates" in run_checks(db, late, db.run(late))
    clear = "SELECT count(*) FROM visits WHERE date(seen) > '2024-05-01'"
    assert "dates" not in run_checks(db, clear, db.run(clear))



def test_code_from_the_question_is_used(shop):
    wrong, right = "SELECT * FROM items WHERE product = 'AB13'", "SELECT * FROM items WHERE product = 'ab12'"
    assert "mentioned" in run_checks(shop, wrong, shop.run(wrong), "Who ordered item AB12?")
    assert "mentioned" not in run_checks(shop, right, shop.run(right), "Who ordered item AB12?")
    assert "mentioned" not in run_checks(shop, right, shop.run(right), "Who ordered item AB12 on the 2024th day?")


def test_join_that_only_drops_rows(shop):
    extra = "SELECT count(DISTINCT c.id) FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.city = 'Gdynia'"
    assert "extra_join" in run_checks(shop, extra, shop.run(extra), "How many customers live in Gdynia?")
    used = "SELECT count(DISTINCT c.id) FROM customers c JOIN orders o ON o.customer_id = c.id WHERE o.total > 60"
    assert "extra_join" not in run_checks(shop, used, shop.run(used), "How many customers paid over 60?")
    assert "extra_join" not in run_checks(shop, extra, shop.run(extra), "How many customers in Gdynia have orders?")
    bridge = "SELECT count(DISTINCT c.id) FROM customers c JOIN orders o ON o.customer_id = c.id JOIN items i ON i.order_id = o.id WHERE i.product = 'pen'"
    assert "extra_join" not in run_checks(shop, bridge, shop.run(bridge), "How many customers bought a pen?")


def test_unknown_value_says_how_it_is_written(shop):
    sql = "SELECT count(CASE WHEN city = 'gdynia' THEN 1 END), count(*) FROM customers"
    assert run_checks(shop, sql, shop.run(sql))["unknown"] == "city is never 'gdynia' in the data. It is written 'Gdynia'."


@pytest.mark.parametrize("question, expected", [
    ("How many orders came from Gdynia?", False),
    ("Among the orders from Gdynia, how many of them are there?", False),
    ("How many customers ordered something?", True),
    ("In the orders, how many contain customers?", True),
    ("", True),
])
def test_repeats_listens_to_the_question(shop, question, expected):
    sql = "SELECT count(c.id) FROM customers c JOIN orders o ON o.customer_id = c.id"
    assert ("repeats" in run_checks(shop, sql, shop.run(sql), question)) == expected


@pytest.fixture
def visits(tmp_path):
    con = sqlite3.connect(tmp_path / "visits.db")
    con.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, day TEXT, cost INTEGER, paid INTEGER)")
    con.executemany("INSERT INTO visits VALUES (?, ?, ?, ?)", [(1, "2021-04-01", 10, 1), (2, "2024-03-05", 2100, 0), (3, "2024-06-07", 30, 1)])
    con.commit()
    con.close()
    return Database(tmp_path / "visits.db")


@pytest.mark.parametrize("question, where, expected", [
    ("How many visits in 2024?", "day LIKE '2021%'", True),
    ("Visits of 2024's spring", "day > '2021-03-01'", True),
    ("How many visits in 2024?", "day LIKE '2024%'", False),
    ("How many visits after 2023?", "day >= '2024-01-01'", False),
    ("How many visits above 2,024?", "cost > 2020", False),
    ("How many visits in 2024?", "cost > 1", False),
])
def test_other_year(visits, question, where, expected):
    sql = f"SELECT count(*) FROM visits WHERE {where}"
    result = visits.run(sql)
    assert result.ok and ("years" in run_checks(visits, sql, result, question)) == expected


@pytest.mark.parametrize("where, expected", [
    ("cost", True), ("id = 1 AND NOT (cost)", True), ("cost > 1", False), ("length(day)", False), ("paid", False),
])
def test_condition_without_a_comparison(visits, where, expected):
    sql = f"SELECT count(*) FROM visits WHERE {where}"
    result = visits.run(sql)
    assert result.ok and ("no_comparison" in run_checks(visits, sql, result)) == expected


@pytest.mark.parametrize("sql, expected", [
    ("SELECT (SELECT count(*) FROM visits) > 5", set()),
    ("SELECT EXISTS (SELECT 1 FROM visits WHERE cost > 9000)", set()),
    ("SELECT count(*) FROM visits WHERE cost > 9000", {"empty"}),
])
def test_no_is_an_answer(visits, sql, expected):
    assert set(run_checks(visits, sql, visits.run(sql))) == expected


@pytest.mark.parametrize("question, sql, expected", [
    ("How many visits in 2024 over 200,000?", "SELECT count(*) > 0 FROM visits WHERE cost > 200000", set()),
    ("How many visits in 2024?", "SELECT count(*) > 0 FROM visits WHERE replace(day, '-', '') > 202105", {"years"}),
    ("Visits for the 4x400m relay", "SELECT id FROM visits WHERE day <> '4x400 m relay'", {"unknown"}),
    ("Visits in section3", "SELECT id FROM visits WHERE day <> 'section 3'", {"unknown"}),
    ("Visits at 10mhz", "SELECT id FROM visits WHERE cost >= 10", set()),
    ("Visits at 10mhz", "SELECT id FROM visits WHERE cost <> 100", {"mentioned"}),
])
def test_numbers_and_codes_in_the_question(visits, question, sql, expected):
    result = visits.run(sql)
    assert result.ok and set(run_checks(visits, sql, result, question)) == expected


@pytest.fixture
def laps(tmp_path):
    con = sqlite3.connect(tmp_path / "laps.db")
    con.execute("CREATE TABLE laps (id INTEGER PRIMARY KEY, driver TEXT, speed TEXT, year TEXT)")
    con.executemany("INSERT INTO laps VALUES (?, ?, ?, ?)", [(1, "Ada", "99.5", "2019"), (2, "Bo", "227.1", "2020"), (3, "Cy", "205", "2021"), (4, "Di", None, "2021")])
    con.commit()
    con.close()
    return Database(tmp_path / "laps.db")


@pytest.mark.parametrize("sql, expected", [
    ("SELECT max(speed) FROM laps", {"text_numbers"}),
    ("SELECT driver FROM laps ORDER BY speed DESC LIMIT 1", {"text_numbers"}),
    ("SELECT count(*) FROM laps WHERE speed > 100", {"text_numbers"}),
    ("SELECT driver FROM laps WHERE speed = (SELECT max(speed) FROM laps)", {"text_numbers"}),
    ("SELECT max(CAST(speed AS REAL)) FROM laps", set()),
    ("SELECT count(*) FROM laps WHERE speed <= '99.5'", {"text_numbers"}),
    ("SELECT max(year) FROM laps", set()),
    ("SELECT max(driver) FROM laps", set()),
])
def test_numbers_saved_as_text(laps, sql, expected):
    assert set(run_checks(laps, sql, laps.run(sql))) == expected


@pytest.mark.parametrize("question, sql, expected", [
    ("Which drivers are there?", "SELECT driver FROM laps LIMIT 3", {"own_limit"}),
    ("Give me three drivers", "SELECT driver FROM laps LIMIT 3", set()),
    ("The 3 fastest drivers", "SELECT driver FROM laps LIMIT 3", set()),
    ("Which driver was the last?", "SELECT driver FROM laps ORDER BY id DESC LIMIT 1", set()),
    ("How many drivers have a lap?", "SELECT count(id) FROM laps GROUP BY driver", {"one_number"}),
    ("How many laps does each driver have?", "SELECT count(id) FROM laps GROUP BY driver", set()),
])
def test_rows_nobody_asked_for(laps, question, sql, expected):
    assert set(run_checks(laps, sql, laps.run(sql), question)) == expected


@pytest.fixture
def orders_by_day(tmp_path):
    con = sqlite3.connect(tmp_path / "days.db")
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, day TEXT, status TEXT)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(1, "31/12/2022", "Cancelled"), (2, "05/03/2024", "sent"), (3, "17/01/2023", "sent")])
    con.commit()
    con.close()
    return Database(tmp_path / "days.db")


@pytest.mark.parametrize("sql, expected", [
    ("SELECT max(day) FROM orders", {"text_dates"}),
    ("SELECT id FROM orders ORDER BY day DESC LIMIT 1", {"text_dates"}),
    ("SELECT id FROM orders ORDER BY day", set()),
    ("SELECT count(*) FROM orders WHERE day > '05/01/2023'", {"text_dates"}),
    ("SELECT count(*) FROM orders WHERE day = '05/03/2024'", set()),
    ("SELECT count(*) FROM orders WHERE status <> 'cancelled'", {"unknown"}),
    ("SELECT count(*) FROM orders WHERE status <> 'Cancelled'", set()),
    ("SELECT count(*) FROM orders WHERE status IN ('sent', 'waiting')", {"unknown"}),
    ("SELECT count(*) FROM orders WHERE status IN ('sent', 'cancelled', 'Cancelled')", set()),
    ("SELECT count(*) FROM orders WHERE status IN ('sent', 'Cancelled')", set()),
])
def test_dates_and_words_in_text(orders_by_day, sql, expected):
    result = orders_by_day.run(sql)
    assert result.ok and set(run_checks(orders_by_day, sql, result)) == expected


def test_limit_in_another_language(laps):
    sql = "SELECT driver FROM laps LIMIT 3"
    assert run_checks(laps, sql, laps.run(sql), "En hızlı üç pilot kim?") == {}


@pytest.fixture
def codes(tmp_path):
    con = sqlite3.connect(tmp_path / "codes.db")
    con.executescript("""
        CREATE TABLE codes (code TEXT PRIMARY KEY, score INTEGER) WITHOUT ROWID;
        CREATE TABLE uses (id INTEGER PRIMARY KEY, code TEXT REFERENCES codes(code));
        CREATE VIRTUAL TABLE pages USING fts5(body);
        INSERT INTO codes VALUES ('a', 5), ('b', 5);
        INSERT INTO uses VALUES (1, 'a'), (2, 'a'), (3, 'b');
        INSERT INTO pages VALUES ('hello world');
    """)
    con.close()
    return Database(tmp_path / "codes.db")


@pytest.mark.parametrize("sql, expected", [
    ("SELECT sum(c.score) FROM codes c JOIN uses u ON u.code = c.code", {"repeats"}),
    ("SELECT sum(score) FROM codes", set()),
    ('SELECT "scor" FROM codes', {"no_such_column"}),
    ('SELECT "score" FROM codes', set()),
    ('SELECT count(*) FROM codes ORDER BY "scor"', {"no_such_column"}),
    ("SELECT count(*) FROM codes WHERE code = \"a\"", set()),
    ('WITH t(n) AS (SELECT score FROM codes) SELECT "n" FROM t', set()),
    ('SELECT score AS "my score" FROM codes ORDER BY "my score"', set()),
    ("SELECT body FROM pages WHERE pages MATCH 'hello'", set()),
])
def test_less_usual_tables(codes, sql, expected):
    result = codes.run(sql)
    assert result.ok and set(run_checks(codes, sql, result)) == expected


@pytest.fixture
def trains(tmp_path):
    con = sqlite3.connect(tmp_path / "trains.db")
    con.execute("CREATE TABLE trains (id INTEGER PRIMARY KEY, speed TEXT, titles INTEGER, years TEXT)")
    con.executemany("INSERT INTO trains VALUES (?, ?, ?, ?)", [(1, "96.6 km/h", 5, "1961-1987"), (2, "185.07 km/h", 3, "1990-2001"), (3, "1,200 km/h", 2, "2001-2003")])
    con.commit()
    con.close()
    return Database(tmp_path / "trains.db")


@pytest.mark.parametrize("sql, expected", [
    ("SELECT max(speed) FROM trains", {"text_dates"}),
    ("SELECT max(years) FROM trains", set()),
    ("SELECT sum(titles) FROM trains ORDER BY id LIMIT 2", {"late_limit"}),
    ("SELECT sum(titles) FROM (SELECT titles FROM trains ORDER BY id LIMIT 2)", set()),
    ("SELECT max(titles) FROM trains ORDER BY titles DESC LIMIT 1", set()),
    ("SELECT count(*) FROM trains LIMIT 1", set()),
    ("SELECT years, sum(titles) FROM trains GROUP BY years ORDER BY 2 LIMIT 1", set()),
    ("SELECT max('titles') FROM trains", {"no_such_column"}),
])
def test_units_and_limits(trains, sql, expected):
    result = trains.run(sql)
    assert result.ok and set(run_checks(trains, sql, result)) == expected


def test_year_column_without_quotes(tmp_path):
    con = sqlite3.connect(tmp_path / "wide.db")
    con.execute('CREATE TABLE wide (city TEXT, "2010" INTEGER)')
    con.executemany("INSERT INTO wide VALUES (?, ?)", [("a", 5), ("b", 7)])
    con.commit()
    con.close()
    db = Database(tmp_path / "wide.db")
    for sql, expected in [("SELECT sum(2010) FROM wide", {"no_such_column"}), ('SELECT sum("2010") FROM wide', set()), ("SELECT city FROM wide WHERE 2010 > 1", set())]:
        assert set(run_checks(db, sql, db.run(sql))) == expected


def messy(tmp_path):
    path = tmp_path / "songs.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE songs (title TEXT, singer TEXT, released TEXT)")
    con.executemany("INSERT INTO songs VALUES (?, ?, ?)", [('"One Thing"', "Finger Eleven", "August 31"), ('"Pacifier"', "Shihad", "May 2"), ('"Summertime"', "Kenny Chesney", "June 4")])
    con.commit()
    con.close()
    return Database(path)


UNKNOWN = [
    ("SELECT singer FROM songs WHERE title = 'one thing'", "It is written '\"One Thing\"'"),
    ("SELECT title FROM songs WHERE title = 'Shihad'", "That value is in singer"),
    ("SELECT singer FROM songs WHERE title = 'Hello'", "Some values there are"),
    ("SELECT title FROM songs WHERE singer = 'Kenny Chesnéy'", "The closest is 'Kenny Chesney'"),
]


@pytest.mark.parametrize("sql, says", UNKNOWN)
def test_unknown_value_says_where_it_is(tmp_path, sql, says):
    db = messy(tmp_path)
    assert says in run_checks(db, sql, db.run(sql))["unknown"]


NOT_DATES = [
    ("SELECT count(*) FROM songs WHERE strftime('%Y', released) = '2008'", True),
    ("SELECT count(*) FROM songs WHERE strftime('%Y', '2008-01-01') = '2008' AND released = 'May 2'", False),
    ("SELECT count(*) FROM songs WHERE released = 'May 2'", False),
]


@pytest.mark.parametrize("sql, warns", NOT_DATES)
def test_date_functions_on_other_text(tmp_path, sql, warns):
    db = messy(tmp_path)
    assert ("not_a_date" in run_checks(db, sql, db.run(sql))) == warns


def test_turkish_words_match_the_table(tmp_path):
    path = tmp_path / "okul.db"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE müşteri (no INTEGER PRIMARY KEY, isim TEXT); CREATE TABLE siparişler (müşteri_no INTEGER REFERENCES müşteri(no));"
                      "INSERT INTO müşteri VALUES (1, 'Ada'), (2, 'Ece'); INSERT INTO siparişler VALUES (1);")
    con.close()
    db = Database(path)
    sql = "SELECT DISTINCT m.isim FROM müşteri m JOIN siparişler s ON s.müşteri_no = m.no"
    assert "extra_join" not in run_checks(db, sql, db.run(sql), "Siparişi olan müşterilerin isimleri neler?")
    assert "extra_join" in run_checks(db, sql, db.run(sql), "Bütün müşterilerin isimleri neler?")


ITSELF = [
    ("SELECT name FROM customers WHERE city = (SELECT city FROM customers WHERE name = '{0}')", True),
    ("SELECT name FROM customers WHERE city = (SELECT city FROM customers WHERE name = '{0}') AND name != '{0}'", False),
    ("SELECT name FROM customers c WHERE c.city = (SELECT city FROM customers WHERE name = '{0}')", True),
]


@pytest.mark.parametrize("sql, warns", ITSELF)
def test_the_named_row_is_in_its_own_answer(shop, sql, warns):
    sql = sql.format(shop.run("SELECT name FROM customers").rows[0][0])
    assert ("itself" in run_checks(shop, sql, shop.run(sql))) == warns


def test_a_word_in_case_is_a_label(tmp_path):
    db = messy(tmp_path)
    sql = "SELECT CASE WHEN count(*) > 2 THEN 'title' ELSE 'singer' END FROM songs"
    assert "no_such_column" not in run_checks(db, sql, db.run(sql))


MONTHLY = [
    ("How much was sold in August 2012?", "SELECT count(*) FROM songs WHERE released LIKE '2012-01%'", True),
    ("How much was sold in August 2012?", "SELECT count(*) FROM songs WHERE released LIKE '2012-08%'", False),
    ("How much was sold in August 2012?", "SELECT count(*) FROM songs WHERE released >= '2012-08-01' AND released < '2012-09-01'", False),
    ("How much was sold in 2012?", "SELECT count(*) FROM songs WHERE released LIKE '2012-01%'", False),
]


@pytest.mark.parametrize("question, sql, warns", MONTHLY)
def test_another_month_than_the_question(tmp_path, question, sql, warns):
    db = messy(tmp_path)
    assert ("months" in run_checks(db, sql, db.run(sql), question)) == warns


@pytest.mark.parametrize("path", ["/home/me/shop2024.db", "C:\\data\\shop2024.db", "picked file shop2024.db"])
def test_the_name_of_the_file_is_not_a_missing_code(shop, path):
    shop.name = path
    sql = "SELECT count(*) FROM customers"
    assert "mentioned" not in run_checks(shop, sql, shop.run(sql), "How many customers are in shop2024?")
