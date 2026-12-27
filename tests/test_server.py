import sqlite3

import pytest

pytest.importorskip("mcp")

from second_look import server
from second_look.model import Ollama


@pytest.fixture
def ask(tmp_path, monkeypatch):
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE orders (id INTEGER, city TEXT, total INTEGER)")
        con.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(i, "Gdynia", 7300 + i) for i in range(9)])
    monkeypatch.setenv("SECOND_LOOK_DB", str(path))
    monkeypatch.setenv("SECOND_LOOK_MODELS", "fake")
    monkeypatch.setenv("SECOND_LOOK_MEMORY", str(tmp_path / "memory.db"))
    monkeypatch.delenv("SECOND_LOOK_SHOW_ROWS", raising=False)
    monkeypatch.setattr(Ollama, "write_new", lambda self, prompt: "SELECT MAX(total) FROM orders")
    return server.check_sql


def test_the_reason_is_a_whole_sentence_and_the_values_stay_hidden(ask):
    answer = ask("What is the highest total?", "SELECT MAX(total) FROM orders")
    assert answer["verdict"] == "agree"
    assert answer["reason"] == "1 other model wrote a separate query and got the same answer."
    assert "7308" not in str(answer) and "rows" not in answer


def test_an_error_does_not_show_a_value(ask):
    answer = ask("What is the highest total?", "SELECT MAX(total) FROM orders WHERE nothing = 1")
    assert answer["verdict"] == "broken" and "7308" not in str(answer)


def test_it_only_reads(ask):
    assert ask("Delete all orders", "DELETE FROM orders")["verdict"] == "broken"
    assert ask("How many orders?", "SELECT COUNT(*) FROM orders")["verdict"] != "broken"
