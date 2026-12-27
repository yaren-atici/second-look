import sqlite3

import pytest

from second_look.checks import run_checks
from second_look.database import Database
from second_look.memory import Memory
from second_look.model import ModelError, Ollama, only_sql
from second_look.notes import read_notes
from second_look.review import build_prompt, different_answers, first_look, judge, quote_names, review
from second_look.search import Finder

QUESTION = "How many customers live in Gdynia?"
RIGHT = "SELECT count(*) FROM customers WHERE city = 'Gdynia'"


def test_agree(shop, fake):
    r = review(QUESTION, RIGHT, shop, Finder(shop), [fake("SELECT count(id) FROM customers WHERE city = 'Gdynia'")])
    assert r.verdict == "agree"


def test_different_answer_asks(shop, fake):
    r = review(QUESTION, "SELECT count(*) FROM customers", shop, Finder(shop), [fake(RIGHT)])
    assert r.verdict == "ask" and r.opinions[0].result.rows == [(2,)]


def test_both_empty_is_not_trusted(shop, fake):
    wrong = "SELECT name FROM customers WHERE city = 'gdynia'"
    assert review("Who lives in Gdynia?", wrong, shop, Finder(shop), [fake(wrong, wrong)]).verdict == "ask"


def test_empty_second_answer_gets_one_more_try(shop, fake):
    model = fake("SELECT count(*) FROM customers WHERE city = 'Warsaw'", RIGHT)
    r = review(QUESTION, RIGHT, shop, Finder(shop), [model])
    assert r.verdict == "agree" and "zero" in model.prompts[1]


def test_value_is_written_like_the_data(shop, fake):
    model = fake("SELECT count(*) FROM customers WHERE city = 'gdynia'")
    r = review("How many live in Gdynia?", "SELECT count(*) FROM customers WHERE city = 'Gdynia'", shop, Finder(shop), [model])
    assert r.verdict == "agree" and "'Gdynia'" in r.opinions[0].sql and len(model.prompts) == 1


REPEATED = "SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id"


@pytest.mark.parametrize("first, second, said, verdict", [
    (REPEATED, REPEATED.replace("c.name", "DISTINCT c.name", 1), "Yes", "agree"),
    (REPEATED, REPEATED.replace("c.name", "DISTINCT c.name", 1), "No", "ask"),
    ("SELECT count(*) FROM customers", "SELECT nothing here", "Yes", "fine"),
    ("SELECT count(*) FROM customers", "SELECT nothing here", "No", "unsure"),
])
def test_judge_settles_small_differences(shop, fake, first, second, said, verdict):
    model = fake(*([second, said, "Yes"] if "DISTINCT" in second else [second, second, said]))
    model.steps = True
    assert review("Which customers have orders?", first, shop, Finder(shop), [model]).verdict == verdict


def test_retry_is_dropped_when_it_is_not_better(shop, fake):
    first = "SELECT name FROM customers WHERE city = 'x'"
    r = review(QUESTION, RIGHT, shop, Finder(shop), [fake(first, "SELECT broken")])
    assert r.opinions[0].sql == first


def test_retry_says_where_the_column_is(shop, fake):
    model = fake("SELECT o.city FROM orders o", RIGHT)
    review(QUESTION, RIGHT, shop, Finder(shop), [model])
    assert "customers.`city`" in model.prompts[1]


def test_first_query_broken(shop, fake):
    model = fake()
    assert review(QUESTION, "SELECT x", shop, Finder(shop), [model]).verdict == "broken"
    assert model.prompts == []


def test_second_query_gets_one_fix(shop, fake):
    model = fake("SELECT nope FROM customers", RIGHT)
    assert review(QUESTION, RIGHT, shop, Finder(shop), [model]).verdict == "agree"
    assert len(model.prompts) == 2 and "no such column" in model.prompts[1]


def test_never_more_than_two_calls(shop, fake):
    model = fake("SELECT nope", "SELECT nope", "SELECT 1")
    assert review(QUESTION, RIGHT, shop, Finder(shop), [model]).verdict == "unsure"
    assert len(model.prompts) == 2


def test_second_query_cannot_change_data(shop, fake):
    before = shop.path.read_bytes()
    assert review(QUESTION, RIGHT, shop, Finder(shop), [fake("DROP TABLE customers", "DELETE FROM orders")]).verdict == "unsure"
    assert shop.path.read_bytes() == before


def test_first_answer_is_not_shown_to_the_second_model(shop, fake):
    model = fake(RIGHT)
    review(QUESTION, "SELECT 987654 FROM customers", shop, Finder(shop), [model])
    assert "987654" not in model.prompts[0]


def test_notes_and_values_are_cited(shop, fake, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "schema.yml").write_text("models:\n  - name: customers\n    columns:\n      - name: city\n        description: where the customer lives\n")
    (folder / "words.md").write_text("# Glossary\n\n- Active customer: at least one order.\n")
    model = fake(RIGHT)
    r = review("How many active customers live in Gdynia?", RIGHT, shop, Finder(shop, read_notes(folder)), [model])
    assert "where the customer lives" in model.prompts[0]
    assert "schema.yml: customers.city" in r.sources
    assert "words.md, line 3" in r.sources
    assert "'Gdynia' is a value in customers.city" in r.sources


def test_memory_is_used_for_similar_questions(shop, fake, tmp_path):
    memory = Memory(tmp_path / "m" / "memory.db")
    memory.save(str(shop.path), QUESTION, RIGHT, "SELECT 1")
    model = fake(RIGHT)
    r = review("How many customers live in Gdansk?", RIGHT, shop, Finder(shop), [model], memory)
    assert RIGHT in model.prompts[0] and r.remembered
    assert memory.similar("another.db", QUESTION) == []
    assert memory.similar(str(shop.path), "total of orders") == []
    assert memory.forget(str(shop.path)) == 1
    memory.close()


@pytest.mark.parametrize("address", ["http://example.com", "https://127.0.0.1", "http://127.0.0.1.evil.com", "http://127.0.0.1@evil.com", "file:///x"])
def test_model_must_be_local(address):
    with pytest.raises(ModelError):
        Ollama(address=address)


def test_cloud_models_are_refused():
    with pytest.raises(ModelError):
        Ollama("gpt-oss:120b-cloud")


def test_only_sql():
    assert only_sql("Sure:\n```sql\nSELECT 1\n```\nbye") == "SELECT 1"
    assert only_sql(" SELECT 1 ") == "SELECT 1"
    assert only_sql("<think>```sql\nSELECT 0\n```</think>\n```sql\nSELECT 1\n```\nBetter:\n```sql\nSELECT 2\n```") == "SELECT 2"
    assert only_sql("```\nSELECT 3\n```") == "SELECT 3"


def test_huge_schema_stays_short(tmp_path):
    path = tmp_path / "big.db"
    con = sqlite3.connect(path)
    for i in range(400):
        con.execute(f"CREATE TABLE part_{i} (id INTEGER PRIMARY KEY, first_long_column_name TEXT, second_long_column_name TEXT)")
    con.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, amount REAL)")
    con.close()
    db = Database(path)
    prompt, _ = build_prompt(db, Finder(db), "What is the total amount of all invoices?")
    assert "invoices(" in prompt and len(prompt) < 16000


def test_every_model_has_to_agree(shop, fake):
    r = review(QUESTION, RIGHT, shop, Finder(shop), [fake(RIGHT), fake("SELECT 3")])
    assert r.verdict == "ask" and "1 of 2" in r.reason
    assert [o.same for o in r.opinions] == [True, False]
    assert review(QUESTION, RIGHT, shop, Finder(shop), [fake(RIGHT), fake(RIGHT)]).verdict == "agree"


def test_one_silent_model_is_not_a_full_yes(shop, fake):
    r = review(QUESTION, RIGHT, shop, Finder(shop), [fake(RIGHT), fake("SELECT x", "SELECT x")])
    assert r.verdict == "unsure"


def test_same_answers_are_shown_once(shop, fake):
    r = review(QUESTION, "SELECT 9", shop, Finder(shop), [fake(RIGHT), fake(RIGHT), fake("SELECT 7")])
    assert [o.result.rows for o in different_answers(r.opinions)] == [[(2,)], [(7,)]]


def test_very_long_answers_are_not_compared(shop, fake):
    shop.max_rows = 2
    model = fake()
    assert review("List all items", "SELECT * FROM items", shop, Finder(shop), [model]).verdict == "unsure"
    assert model.prompts == []


def test_table_names_with_spaces_are_quoted(tmp_path):
    path = tmp_path / "odd.db"
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE "order items" (id INTEGER PRIMARY KEY, "sale price" REAL)')
    con.close()
    db = Database(path)
    prompt, _ = build_prompt(db, Finder(db), "total sale price")
    assert "`order items`(`id` INTEGER, `sale price` REAL)" in prompt


def test_three_models_against_the_first_answer(shop, fake):
    r = review(QUESTION, "SELECT 9", shop, Finder(shop), [fake(RIGHT), fake(RIGHT), fake(RIGHT)])
    assert r.verdict == "ask" and "probably wrong" in r.reason
    mixed = review(QUESTION, "SELECT 9", shop, Finder(shop), [fake(RIGHT), fake(RIGHT), fake("SELECT 7")])
    assert "probably wrong" not in mixed.reason


def test_meaning_search_adds_what_words_miss():
    from second_look.search import Search
    texts = ["city", "weight", "colour", "size", "name", "price"]
    vectors = {t: [0, 1] for t in texts} | {"price": [1, 0], "how expensive": [1, 0]}
    found = Search(texts, lambda some: [vectors[t] for t in some]).rank("how expensive")
    assert Search(texts).rank("how expensive").index(5) == 5
    assert found.index(5) == 3 and sorted(found) == list(range(6))


def test_models_that_think_first_get_the_long_prompt(shop, fake):
    short, long = fake(RIGHT), fake(RIGHT, "It fits.\n\nYes")
    long.steps = True
    assert review(QUESTION, RIGHT, shop, Finder(shop), [short, long]).verdict == "agree"
    assert "step by step" in long.prompts[0] and "step by step" not in short.prompts[0]
    assert "CREATE TABLE `customers`" in long.prompts[0] and "'Gdynia'" in long.prompts[0]


def test_question_with_braces_stays_as_it_is(shop):
    from second_look.review import steps_prompt
    assert "what is {tables} and {kind}?" in steps_prompt(shop, Finder(shop), "what is {tables} and {kind}?")


def test_answer_without_a_query_is_asked_again(shop, fake):
    model = fake("1. First I look at the tables and then", RIGHT)
    assert review(QUESTION, RIGHT, shop, Finder(shop), [model]).verdict == "agree"
    assert "stopped before the query" in model.prompts[1]


def test_most_likely_answer(shop, fake):
    wrong, right = "SELECT count(*) FROM customers", "SELECT count(*) FROM customers WHERE city = 'Gdynia'"
    question = "How many customers live in Gdynia?"
    r = review(question, wrong, shop, Finder(shop), [fake(right), fake(right)])
    assert r.verdict == "ask" and r.likely == 1 and r.reason.startswith("Both other models gave the same answer")
    r = review(question, right, shop, Finder(shop), [fake(wrong, wrong), fake(right)])
    assert r.verdict == "ask" and r.likely == 0


def test_answer_with_a_warning_is_less_likely(shop, fake):
    doubled = "SELECT sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id"
    r = review("What is the total of all orders?", doubled, shop, Finder(shop), [fake("SELECT sum(total) FROM orders")])
    assert r.likely == 1


def test_a_draw_has_no_likely_answer(shop, fake):
    other, model = "SELECT count(*) FROM customers", fake("SELECT count(*) FROM customers")
    first = "SELECT count(*) FROM customers WHERE city = 'Gdynia'"
    assert review("What number do we need?", first, shop, Finder(shop), [model]).likely is None
    model = fake(other, "", "")
    model.steps = True
    assert review("What number do we need?", first, shop, Finder(shop), [model]).likely == 1


def test_judge_can_change_the_likely_answer(shop, fake):
    first, other = "SELECT count(*) FROM customers WHERE city = 'Gdynia'", "SELECT count(*) FROM customers"
    model = fake(other, "The filter fits.\n\nYes", "Yes, it runs, but the filter is missing.\n\nNo")
    model.steps = True
    r = review("What number do we need?", first, shop, Finder(shop), [model])
    assert (r.judged, r.opinions[0].judged, r.likely) == ("yes", "no", 0)
    assert "(1 rows)" in model.prompts[1] and first in model.prompts[1]


def test_nothing_is_likely_when_the_judge_says_no(shop, fake):
    model = fake("SELECT count(*) FROM customers", "No", "No")
    model.steps = True
    assert review("What number do we need?", "SELECT 7", shop, Finder(shop), [model]).likely is None


def test_judge_can_doubt_an_answer_everyone_agrees_on(shop, fake):
    model = fake(RIGHT, "The filter is missing.\n\nNo")
    model.steps = True
    r = review(QUESTION, RIGHT, shop, Finder(shop), [model])
    assert r.verdict == "ask" and "closer look" in r.reason and r.odds == 0


def test_judge_skips_an_answer_that_cannot_win(shop, fake):
    doubled = "SELECT sum(o.total) FROM orders o JOIN items i ON i.order_id = o.id"
    model = fake("SELECT sum(total) FROM orders", "Yes")
    model.steps = True
    r = review("What is the total of all orders?", doubled, shop, Finder(shop), [model])
    assert (r.verdict, r.judged, r.likely, len(model.prompts)) == ("ask", "", 1, 2)


def test_judge_sees_every_column_of_the_query(shop):
    class Judge:
        def write(self, prompt):
            self.prompt = prompt
            return "Yes"

    class Nothing:
        def find(self, question):
            return [], {}, []

        def some_values(self, i):
            return []

    sql, model = "SELECT count(*) FROM orders WHERE total > 10", Judge()
    assert judge(shop, Nothing(), "How many big orders?", sql, shop.run(sql), model) == "yes"
    assert "`total`" in model.prompt.split("Question:")[0]


@pytest.mark.parametrize("typed", ["Lodz", "lodz", "łódź", "Łódź"])
def test_value_is_given_like_in_the_data(tmp_path, typed):
    con = sqlite3.connect(tmp_path / "shops.db")
    con.execute("CREATE TABLE shops (id INTEGER PRIMARY KEY, city TEXT)")
    con.executemany("INSERT INTO shops (city) VALUES (?)", [("Łódź",), ("Gdynia",)])
    con.commit()
    con.close()
    db = Database(tmp_path / "shops.db")
    prompt, _ = build_prompt(db, Finder(db), f"How many shops are in {typed}?")
    assert "'Łódź' is a value in shops.city" in prompt


def test_judge_reads_the_notes(shop, fake, tmp_path):
    (tmp_path / "words.md").write_text("- A big order has a total above 10.\n")
    model = fake("Yes")
    finder = Finder(shop, read_notes(tmp_path))
    sql = "SELECT count(*) FROM orders WHERE total > 10"
    judge(shop, finder, "How many big orders?", sql, shop.run(sql), model)
    assert "total above 10" in model.prompts[0]


@pytest.mark.parametrize("sql, said, verdict, calls", [
    ("SELECT count(*) FROM customers", "Yes", "fine", 1),
    ("SELECT count(*) FROM customers", "No", "ask", 1),
    ("SELECT count(*) FROM customers", "hard to say", "unsure", 1),
    ("SELECT count(*) FROM customers WHERE city = 'Nowhere'", "Yes", "ask", 0),
    ("SELEC 1", "Yes", "broken", 0),
])
def test_first_look(shop, fake, sql, said, verdict, calls):
    model = fake(said)
    model.steps = True
    r = first_look("How many customers?", sql, shop, Finder(shop), [model])
    assert r.verdict == verdict and len(model.prompts) == calls and r.opinions == []


def test_first_look_without_a_model_that_can_judge(shop, fake):
    model = fake("Yes")
    r = first_look("How many customers?", "SELECT count(*) FROM customers", shop, Finder(shop), [model])
    assert r.verdict == "unsure" and r.odds == 0 and model.prompts == []


def test_first_look_does_not_change_the_final_answer(shop, fake):
    question, sql = "How many customers?", "SELECT count(*) FROM customers"
    answers = [sql, "Yes"]
    alone, after = fake(*answers), fake("Yes", *answers)
    alone.steps = after.steps = True
    first_look(question, sql, shop, Finder(shop), [after])
    assert review(question, sql, shop, Finder(shop), [alone]).verdict == review(question, sql, shop, Finder(shop), [after]).verdict == "agree"


@pytest.mark.parametrize("sql, expected", [
    ("SELECT Call sign FROM radio", "SELECT `Call sign` FROM radio"),
    ("SELECT r.call sign FROM radio r WHERE Call sign NOT LIKE '%Call sign%'", "SELECT r.`Call sign` FROM radio r WHERE `Call sign` NOT LIKE '%Call sign%'"),
    ("SELECT `Call sign`, # FROM radio", "SELECT `Call sign`, `#` FROM radio"),
    ("SELECT city FROM radio", "SELECT city FROM radio"),
    ("SELECT 7 FROM 7 WHERE city = 7", "SELECT 7 FROM `7` WHERE city = 7"),
])
def test_quote_names(tmp_path, sql, expected):
    con = sqlite3.connect(tmp_path / "radio.db")
    con.execute('CREATE TABLE radio ("Call sign" TEXT, city TEXT, "#" INTEGER)')
    con.execute('CREATE TABLE "7" (city TEXT)')
    con.commit()
    con.close()
    db = Database(tmp_path / "radio.db")
    assert quote_names(db, sql) == expected and db.run(expected).ok


def test_unquoted_name_is_fixed_without_asking_again(tmp_path, fake):
    con = sqlite3.connect(tmp_path / "radio.db")
    con.execute('CREATE TABLE radio (id INTEGER PRIMARY KEY, "Call sign" TEXT)')
    con.execute("INSERT INTO radio VALUES (1, 'WNAX')")
    con.commit()
    con.close()
    db, model = Database(tmp_path / "radio.db"), fake("SELECT Call sign FROM radio")
    r = review("Which stations are there?", "SELECT `Call sign` FROM radio", db, Finder(db), [model])
    assert r.verdict == "agree" and len(model.prompts) == 1


@pytest.mark.parametrize("sql, expected", [
    ("SELECT Men's winner FROM races", "SELECT `Men's winner` FROM races"),
    ("SELECT group, count(*) FROM races GROUP BY group", "SELECT `group`, count(*) FROM races GROUP BY `group`"),
    ("SELECT Size [mm (in)] FROM races WHERE city = 'group'", "SELECT `Size [mm (in)]` FROM races WHERE city = 'group'"),
])
def test_quote_harder_names(tmp_path, sql, expected):
    con = sqlite3.connect(tmp_path / "races.db")
    con.execute("CREATE TABLE races (city TEXT, `Men's winner` TEXT, `group` TEXT, `Size [mm (in)]` TEXT)")
    con.commit()
    con.close()
    db = Database(tmp_path / "races.db")
    assert quote_names(db, sql) == expected and db.run(expected).ok
    r = first_look("Anything?", sql, db, Finder(db), [])
    assert r.verdict == "broken" and expected in r.findings["names"]


def test_no_wrong_help_for_other_mistakes(shop):
    assert first_look("Anything?", "SELEC 1", shop, Finder(shop), []).findings == {}


def test_a_name_with_a_typo_is_repaired(shop):
    from second_look.review import broken, near_names
    wrong = "SELECT custommer_id FROM orderss WHERE custommer_id = 1 OR 'custommer_id' = ''"
    assert near_names(shop, wrong) == "SELECT customer_id FROM orders WHERE customer_id = 1 OR 'custommer_id' = ''"
    assert "close ones" in broken(shop, wrong, shop.run(wrong)).findings["names"]
    far = "SELECT birthday FROM customers"
    assert near_names(shop, far) == far


def test_a_name_without_its_accents_is_repaired(tmp_path):
    from second_look.review import near_names
    con = sqlite3.connect(tmp_path / "t.db")
    con.executescript("CREATE TABLE şehir (nüfus INTEGER, İsim TEXT)")
    con.close()
    db = Database(tmp_path / "t.db")
    assert near_names(db, "SELECT isim FROM Şehir WHERE nufus > 5") == "SELECT İsim FROM şehir WHERE nüfus > 5"


@pytest.mark.parametrize("question, first, second, verdict", [
    ("What percentage of orders is over 60?", "SELECT 100.0 * sum(total > 60) / count(*) FROM orders", "SELECT 1.0 * sum(total > 60) / count(*) FROM orders", "agree"),
    ("What part of orders is over 60?", "SELECT 100.0 * sum(total > 60) / count(*) FROM orders", "SELECT 1.0 * sum(total > 60) / count(*) FROM orders", "ask"),
    ("What percentage of orders is over 60?", "SELECT 1.0 * sum(total > 60) / count(*) FROM orders", "SELECT 100.0 * sum(total > 60) / count(*) FROM orders", "ask"),
])
def test_percent_and_fraction(shop, fake, question, first, second, verdict):
    assert review(question, first, shop, Finder(shop), [fake(second)]).verdict == verdict


def test_other_query_that_finds_nothing(shop, fake):
    empty = "SELECT name FROM customers WHERE id > 99"
    for said, verdict in (("Yes", "fine"), ("No", "ask")):
        model = fake(empty, empty, said, "No")
        model.steps = True
        assert review("Who lives in Gdansk?", "SELECT name FROM customers WHERE city = 'Gdansk'", shop, Finder(shop), [model]).verdict == verdict


def test_the_reason_is_shown(shop, fake):
    from second_look.review import look
    said = "### Checks\n1. **Columns**: The query returns the name.\n2. **Scope**: The query only looks at items, and not at the customers.\n\n### Conclusion\nNo"
    model = fake(said)
    model.steps = True
    r = look("How many customers?", "SELECT count(*) FROM items", shop, Finder(shop), [model])
    assert r.verdict == "ask" and r.doubts == ["Scope: The query only looks at items, and not at the customers."]
    assert len(model.prompts) == 1 and r.opinions == []


def test_a_clean_first_look_goes_on(shop, fake):
    from second_look.review import look
    model = fake("Yes", RIGHT, "Yes")
    model.steps = True
    assert look(QUESTION, RIGHT, shop, Finder(shop), [model]).verdict == "agree"


@pytest.mark.parametrize("said, odds", [("No", 11), ("Yes", 39)])
def test_odds_go_down_when_the_other_answer_is_different(shop, fake, said, odds):
    model = fake(RIGHT, said, "Yes")
    model.steps = True
    assert review(QUESTION, "SELECT count(*) FROM items", shop, Finder(shop), [model]).odds == odds


def test_checks_that_did_not_finish_are_reported(shop, fake, monkeypatch):
    from second_look import checks
    monkeypatch.setitem(checks.CHECKS, "tie", lambda *a: 1 / 0)
    model = fake("- fits\nYes")
    model.steps = True
    r = first_look("How many customers are there?", "SELECT count(*) FROM customers", shop, Finder(shop), [model])
    assert r.unfinished == ["tie"] and r.verdict == "unsure" and not r.odds
    assert r.missing_checks.startswith(f"{len(checks.CHECKS) - 1} of {len(checks.CHECKS)} data checks finished")


def test_a_slow_check_counts_as_not_finished(shop, monkeypatch):
    from second_look import checks
    slow = "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT count(*) FROM r"
    monkeypatch.setattr(checks, "CHECKS", {"slow": lambda db, tree, result: db.run(slow) and None, "empty": checks.check_empty})
    left = []
    checks.run_checks(shop, "SELECT 1", shop.run("SELECT 1"), "", left)
    assert left == ["slow"]


ORDERS = [("DESC", "agree"), ("ASC", "ask")]


@pytest.mark.parametrize("way, verdict", ORDERS)
def test_the_order_matters_when_the_question_asks_for_it(shop, fake, way, verdict):
    mine, other = "SELECT id FROM customers ORDER BY id DESC", f"SELECT id FROM customers ORDER BY id {way}"
    r = review("List the customer ids in descending order", mine, shop, Finder(shop), [fake(other)])
    assert r.verdict == verdict
    r = review("List the customer ids", mine, shop, Finder(shop), [fake(other)])
    assert r.verdict == "agree"


def test_rows_with_the_same_rank_can_come_in_any_order(shop, fake):
    mine = "SELECT name, city FROM customers ORDER BY city DESC, id"
    r = review("List names sorted by city", mine, shop, Finder(shop), [fake("SELECT name, city FROM customers ORDER BY city DESC, id DESC")])
    assert r.verdict == "agree"
    r = review("List names sorted by city", "SELECT name FROM customers ORDER BY city DESC", shop, Finder(shop), [fake(mine)])
    assert r.verdict == "agree"


def test_a_missing_sort_is_noticed(shop):
    sql = "SELECT name FROM customers"
    assert "not_sorted" in run_checks(shop, sql, shop.run(sql), "List the names in alphabetical order")
    assert "not_sorted" not in run_checks(shop, sql, shop.run(sql), "List the names of customers with an order")


NOT_A_SORT = ["How many items are in each order?", "Which products were ordered by Ada?", "What sort of products do we sell?", "List the products in every order",
              "Show the total by order", "What do I need in order to ship the items?"]


@pytest.mark.parametrize("question", NOT_A_SORT)
def test_an_order_from_a_shop_is_not_a_sort(shop, question):
    sql = "SELECT order_id, count(*) FROM items GROUP BY order_id"
    assert "not_sorted" not in run_checks(shop, sql, shop.run(sql), question)


SORTS = ["List the orders in descending order of total", "List the customers sorted by city", "Show the orders from the newest to the oldest", "Show the names and order the results by city"]


@pytest.mark.parametrize("question", SORTS)
def test_a_real_sort_is_still_noticed_in_a_shop(shop, question):
    assert "not_sorted" in run_checks(shop, "SELECT name FROM customers", shop.run("SELECT name FROM customers"), question)
