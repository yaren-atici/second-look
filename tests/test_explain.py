import pytest

from second_look.explain import differences
from second_look.review import how_often_right, review
from second_look.search import Finder

ORDERS = "SELECT count(*) FROM orders"


@pytest.mark.parametrize("yours, other, expected", [
    ("SELECT count(o.customer_id) FROM orders o", "SELECT count(DISTINCT customer_id) FROM orders",
     "Your query calculates COUNT(orders.customer_id), the other calculates COUNT(DISTINCT orders.customer_id)."),
    ("SELECT sum(CASE WHEN total > 60 THEN 1 ELSE 0 END) FROM orders", "SELECT count(CASE WHEN total > 60 THEN 1 ELSE 0 END) FROM orders",
     "Your query calculates the number of rows where orders.total > 60, "
     "the other calculates COUNT(CASE WHEN orders.total > 60 THEN 1 ELSE 0 END)."),
    ("SELECT name FROM customers", "SELECT name FROM customers WHERE city = 'Gdynia'", "Only the other query filters on customers.city = 'Gdynia'."),
    (ORDERS + " WHERE total > 60", ORDERS + " WHERE 40 < total", "Your query filters on orders.total > 60, the other filters on orders.total > 40."),
    (ORDERS, ORDERS + " JOIN customers c ON c.id = customer_id", "Only the other query reads from customers."),
    ("SELECT name FROM customers", "SELECT city FROM customers", "Your query shows customers.name, the other shows customers.city."),
    ("SELECT total FROM orders ORDER BY total LIMIT 1", "SELECT total FROM orders ORDER BY total DESC LIMIT 1",
     "Your query sorts by orders.total, the other sorts by orders.total DESC."),
    ("SELECT total FROM orders", "SELECT DISTINCT total FROM orders", "Only the other query removes repeated rows."),
])
def test_differences(shop, yours, other, expected):
    assert differences(yours, other, shop) == [expected]


def test_same_query_written_in_another_way(shop):
    yours = "SELECT c.name FROM customers AS c JOIN orders AS o ON o.customer_id = c.id WHERE o.total = 100"
    other = 'SELECT customers."name" FROM orders JOIN customers ON customers.id = orders.customer_id WHERE total = 100'
    assert differences(yours, other, shop) == []


@pytest.mark.parametrize("sql", ["", "not sql at all (", "DROP TABLE customers", "SELECT 1"])
def test_strange_queries_do_not_break_it(shop, sql):
    assert isinstance(differences(sql, ORDERS, shop), list)


def test_review_explains_and_gives_odds(shop, fake):
    other = ORDERS + " WHERE total = 100"
    r = review("How many orders cost 100?", ORDERS, shop, Finder(shop), [fake(other, other)])
    assert r.opinions[0].why == ["Only the other query filters on orders.total = 100."]
    assert 0 < r.odds < 60


def test_odds_go_up_with_agreement():
    assert how_often_right(3, 3, {}) > how_often_right(1, 1, {}) > how_often_right(3, 1, {}) > how_often_right(3, 0, {})
    assert how_often_right(3, 3, {"tie": "x"}) < how_often_right(3, 3, {})


def test_other_name_for_the_same_sorting_is_not_a_difference(shop):
    yours = "SELECT city, count(*) AS n FROM customers GROUP BY city ORDER BY n DESC LIMIT 1"
    other = "SELECT city, count(*) AS total FROM customers GROUP BY city ORDER BY total DESC LIMIT 1"
    assert differences(yours, other, shop) == []
    assert "sorts by" in differences(yours, other.replace("DESC", "ASC"), shop)[0]


HIDDEN = [
    ("city is never 'gdynia' in the data. It is written 'Gdynia Orlowo'.", "city is never 'gdynia' in the data. It is written 'hidden'."),
    ("The query counts 2270 rows, but they belong to 1 different store.", "The query counts hidden rows, but they belong to hidden different store."),
    ("SELECT total2 FROM t1 WHERE name = 'O''Neil' AND total > 50", "SELECT total2 FROM t1 WHERE name = 'hidden' AND total > 50"),
    ("SUM for \"Ann Lee\" gives -12.50, but 1,234.5 if", "SUM for \"hidden\" gives hidden, but hidden if"),
]


@pytest.mark.parametrize("text, expected", HIDDEN)
def test_values_from_the_data_are_hidden(text, expected):
    from second_look.explain import hide_values
    assert hide_values(text, "Who paid over 50 in Gdynia? SELECT * FROM t WHERE city = 'gdynia'") == expected
