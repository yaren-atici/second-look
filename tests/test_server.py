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


def test_a_model_that_repeats_values_does_not_leak_them(ask, monkeypatch):
    monkeypatch.setenv("SECOND_LOOK_MODELS", "flash-sqlite-4b")
    monkeypatch.setattr(Ollama, "write_new", lambda self, prompt: "- The returned city Gdynia is not what the question asks for here\nNo")
    answer = ask("Which place sold most?", "SELECT city FROM orders ORDER BY total DESC LIMIT 1")
    assert answer["verdict"] == "ask" and answer["warnings"]
    assert "gdynia" not in str(answer).lower()


def test_names_with_quotes_stay_in_the_query():
    names = {"full name", "big table"}
    assert server.hide_values('SELECT "Full Name" FROM "Big Table" WHERE x = \'Ann\'', "", names) == 'SELECT "Full Name" FROM "Big Table" WHERE x = \'hidden\''


def test_rows_can_be_shared_when_the_user_wants_it(ask, monkeypatch):
    monkeypatch.setenv("SECOND_LOOK_SHOW_ROWS", "1")
    answer = ask("What is the highest total?", "SELECT MAX(total), x'00ff' FROM orders")
    assert answer["rows"][0][0] == 7308 and isinstance(answer["rows"][0][1], str)


def test_the_file_is_opened_once_and_again_after_a_change(ask, monkeypatch):
    times, real = [], server.open_database
    monkeypatch.setattr(server, "open_database", lambda target: times.append(target) or real(target))
    server.opened.clear()
    for _ in range(3):
        ask("What is the highest total?", "SELECT MAX(total) FROM orders")
    assert len(times) == 1
    with sqlite3.connect(times[0]) as con:
        con.executemany("INSERT INTO orders VALUES (?, 'Sopot', 9999)", [(n,) for n in range(500)])
    ask("What is the highest total?", "SELECT MAX(total) FROM orders")
    assert len(times) == 2
