import http.client
import json
import os
import sqlite3
import threading
from http.server import ThreadingHTTPServer

import pytest

from second_look import web
from second_look.web import Desk, make_handler


@pytest.fixture
def site(shop, tmp_path, fake):
    desk = Desk(["small"], memory=tmp_path / "memory.db")
    desk.models = [fake(*["SELECT count(*) FROM customers WHERE city = 'Gdynia'"] * 5)]
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(desk))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path, body=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        headers = {"X-Second-Look": desk.token, **{k.replace("_", "-"): v for k, v in headers.items()}}
        con.request(method, path, body if isinstance(body, (bytes, type(None))) else json.dumps(body), headers)
        r = con.getresponse()
        data = r.read()
        con.close()
        return r.status, data

    yield desk, call, shop
    server.shutdown()
    server.server_close()


def test_page_opens(site):
    desk, call, _ = site
    status, page = call("GET", "/")
    assert status == 200 and desk.token.encode() in page
    assert b'translate="no"' in page and b"notranslate" in page


def test_other_sites_cannot_use_it(site):
    _, call, _ = site
    assert call("GET", "/", Host="evil.example")[0] == 403
    assert call("GET", "/state", X_Second_Look="wrong")[0] == 403
    assert call("POST", "/check", {"question": "a", "sql": "SELECT 1"}, X_Second_Look="")[0] == 403
    assert call("POST", "/check", {}, Host="evil.example:80")[0] == 403


def test_pick_check_and_choose(site):
    desk, call, shop = site
    status, data = call("POST", "/open?name=shop.db", shop.path.read_bytes())
    assert status == 200 and "customers" in json.loads(data)["tables"]
    status, data = call("POST", "/check", {"question": "How many customers live in Gdynia?", "sql": "SELECT count(*) FROM customers"})
    r = json.loads(data)
    assert (r["verdict"], r["first"]["rows"], r["others"][0]["result"]["rows"]) == ("ask", [["3"]], [["2"]])
    assert call("POST", "/choose", {"number": 7})[0] == 400
    assert call("POST", "/choose", {"number": 1})[0] == 200
    r = json.loads(call("POST", "/check", {"question": "How many customers live in Gdynia?", "sql": "SELECT 2"})[1])
    assert r["remembered"]


def test_csv_file(site):
    _, call, _ = site
    status, data = call("POST", "/open?name=My%20Sales.csv", "city;total\nGdynia;10\nSopot;20\n".encode())
    assert status == 200 and json.loads(data)["tables"] == {"my_sales": ["city", "total"]}


@pytest.mark.parametrize("path, body", [
    ("/open?name=shop.exe", b"x"),
    ("/open?name=..%2F..%2Fx.db", b"not a database"),
    ("/open?name=empty.csv", b""),
    ("/check", b"{bad"),
    ("/check", b"[]"),
    ("/check", b'{"question": "a"}'),
])
def test_bad_input_is_answered_calmly(site, path, body):
    desk, call, shop = site
    if path == "/check":
        desk.use(shop.path, "shop")
    status, data = call("POST", path, body)
    assert status == 400 and json.loads(data)["error"]


def test_too_large(site):
    assert site[1]("POST", "/check", b"x" * 200_000)[0] == 413


def test_one_at_a_time(site):
    desk, call, _ = site
    with desk.lock:
        assert call("POST", "/check", {"question": "a", "sql": "SELECT 1"})[0] == 429


def test_missing_postgres_package_is_explained(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "second_look.postgres", None)
    with pytest.raises(RuntimeError, match="one more package"):
        Desk(["small"]).use("postgresql://a@localhost/b", "b")


def test_check_waits_for_an_early_start(site, fake):
    import time
    desk, call, shop = site
    desk.use(shop.path, "shop")
    slow = fake("SELECT 3", "SELECT 3")
    write = slow.write_sql
    slow.write_sql = lambda prompt: (time.sleep(2), write(prompt))[1]
    desk.models = [slow]
    early = threading.Thread(target=call, args=("POST", "/prepare", {"question": "How many customers are there?"}))
    early.start()
    time.sleep(0.3)
    status, data = call("POST", "/check", {"question": "How many customers are there?", "sql": "SELECT 3"})
    early.join()
    assert status == 200 and json.loads(data)["verdict"] == "agree"


def test_many_changes_are_counted(site):
    _, call, _ = site
    body = (",".join(f"c{i}" for i in range(40)) + "\n" + ",".join(['"1,234"'] * 40)).encode()
    status, data = call("POST", "/open?name=wide.csv", body)
    assert status == 200 and json.loads(data)["changes"][-1] == "and 10 more columns"


def test_damaged_memory_file_is_explained(site, tmp_path):
    desk, call, shop = site
    desk.use(shop.path, "shop")
    desk.memory_path = tmp_path / "broken.db"
    desk.memory_path.write_text("this is not a database, just some words " * 50)
    status, data = call("POST", "/check", {"question": "How many customers?", "sql": "SELECT count(*) FROM customers"})
    assert status == 500 and "saved answers" in json.loads(data)["error"]


def test_quick_look_comes_without_a_second_query(site):
    desk, call, shop = site
    desk.use(shop.path, "shop")
    status, data = call("POST", "/quick", {"question": "How many customers?", "sql": "SELECT count(*) FROM customers"})
    data = json.loads(data)
    assert status == 200 and data["verdict"] == "unsure" and data["others"] == [] and desk.models[0].prompts == []


def test_warns_when_new_rows_may_be_missing(site, tmp_path):
    desk, call, _ = site
    con = sqlite3.connect(tmp_path / "live.db")
    con.execute("PRAGMA journal_mode = wal")
    con.execute("CREATE TABLE a (id INTEGER)")
    con.commit()
    con.close()
    assert "newest rows" in json.loads(call("POST", "/open?name=live.db", (tmp_path / "live.db").read_bytes())[1])["help"]
    assert "newest rows" not in json.loads(call("POST", "/open?name=a.csv", b"a,b\n1,2\n3,4\n")[1])["help"]


def test_only_old_copies_are_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(web.tempfile, "gettempdir", lambda: str(tmp_path))
    for name in ("second-look-old", "second-look-new", "something-else"):
        (tmp_path / name).mkdir()
    for name in ("second-look-old", "something-else"):
        os.utime(tmp_path / name, (1, 1))
    web.clear_old()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["second-look-new", "something-else"]


BIG = [("/check", {}, 413), ("/check", {"X_Second_Look": "wrong"}, 403), ("/open?name=a.exe", {}, 400), ("/nothing", {}, 413)]


@pytest.mark.parametrize("path, headers, status", BIG)
def test_the_answer_arrives_when_the_body_is_not_wanted(site, path, headers, status):
    for _ in range(5):
        assert site[1]("POST", path, b"x" * 8_000_000, **headers)[0] == status


def test_a_file_can_be_refused_while_busy(site):
    desk, call, _ = site
    with desk.lock:
        assert call("POST", "/open?name=a.csv", b"x" * 8_000_000)[0] == 429
