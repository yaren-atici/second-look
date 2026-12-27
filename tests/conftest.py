import sqlite3

import pytest

from second_look.database import Database


@pytest.fixture
def shop(tmp_path):
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, city TEXT);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id), total INTEGER, rating INTEGER);
        CREATE TABLE items (id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id), product TEXT);
        INSERT INTO customers VALUES (1, 'Ada', 'Gdynia'), (2, 'Bo', 'Gdansk'), (3, 'Cy', 'Gdynia');
        INSERT INTO orders VALUES (1, 1, 100, 5), (2, 1, 50, NULL), (3, 2, 100, 3);
        INSERT INTO items VALUES (1, 1, 'pen'), (2, 1, 'mug'), (3, 2, 'pen'), (4, 3, 'cap');
    """)
    con.close()
    return Database(path, seconds=2)


class FakeModel:
    def __init__(self, *answers):
        self.name, self.answers, self.prompts = "fake", list(answers), []

    def warm(self):
        pass

    def missing(self):
        return ""

    def write_sql(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0)

    def write(self, prompt):
        return self.write_sql(prompt)


@pytest.fixture
def fake():
    return FakeModel
