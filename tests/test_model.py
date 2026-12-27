import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from second_look.model import ModelError, Ollama


@pytest.fixture
def server():
    seen, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.do_POST()

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"))
            code, body = answers.pop(0)
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    web = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    yield Ollama("small", address=f"http://127.0.0.1:{web.server_port}"), seen, answers
    web.shutdown()
    web.server_close()


def said(text, reason="stop"):
    return 200, {"message": {"content": text}, "done_reason": reason}


def test_thinking_is_off(server):
    model, seen, answers = server
    answers.append(said("SELECT 1"))
    assert model.write_sql("x") == "SELECT 1"
    assert seen[0]["think"] is False


def test_model_that_does_not_know_the_think_option(server):
    model, seen, answers = server
    answers += [(400, {"error": "no thinking"}), said("SELECT 1")]
    assert model.write_sql("x") == "SELECT 1"
    assert "think" not in seen[1]


def test_model_that_ran_out_of_room_gets_more_once(server):
    model, seen, answers = server
    answers += [said("", "length"), said("", "length")]
    assert model.write_sql("x") == ""
    assert len(seen) == 2 and seen[1]["options"]["num_predict"] > seen[0]["options"]["num_predict"]


def test_missing_model(server):
    model, _, answers = server
    answers.append((404, {"error": "not found"}))
    with pytest.raises(ModelError, match="installed"):
        model.write_sql("x")


def test_model_that_thinks_first_gets_more_room(server):
    model, seen, answers = server
    thinker = Ollama("x/flash-sqlite-4b", address=model.address)
    answers += [said("1. look\n```sql\nSELECT 1\n```"), said("notes ```sql\nSELECT 2")]
    assert (thinker.write_sql("x"), thinker.write_sql("y")) == ("SELECT 1", "SELECT 2")
    assert seen[0]["options"]["num_predict"] == 2048 and thinker.steps and not model.steps


def test_usual_model():
    from second_look.model import usual_model
    assert "flash-sqlite" in usual_model("shop.db") and "flash-sqlite" in usual_model(None)
    assert usual_model("postgresql://reader@localhost/shop") == "qwen2.5-coder:7b"


def test_same_prompt_is_written_once(server):
    model, seen, answers = server
    answers += [said("SELECT 1"), said("SELECT 2")]
    assert [model.write_sql(p) for p in ("a", "a", "b", "a")] == ["SELECT 1", "SELECT 1", "SELECT 2", "SELECT 1"]
    assert len(seen) == 2


def test_missing_says_what_to_do(server):
    model, _, answers = server
    answers += [(200, {"models": [{"name": "Small:latest"}]}), (200, {"models": [{"name": "small:7b"}]})]
    assert model.missing() == ""
    assert "ollama pull small" in model.missing()
    assert "not running" in Ollama("small", address="http://127.0.0.1:9").missing()
