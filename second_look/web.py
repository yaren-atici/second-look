import argparse
import json
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .database import open_database
from .memory import Memory
from .model import ModelError, Ollama, usual_model
from .notes import read_notes
from .review import different_answers, first_look, other_queries, review
from .search import Finder

MAX_FILE, MAX_TEXT = 500_000_000, 100_000
SQLITE = {".db", ".sqlite", ".sqlite3"}
KINDS = SQLITE | {".csv", ".tsv", ".xlsx", ".xlsm"}
NOT_ALL = "If another program is using this database now, close it and pick the file again. Its newest rows may be missing here."
PAGE = Path(__file__).with_name("page.html")


def rows_for_page(result):
    return {"names": result.names, "rows": [["" if v is None else str(v)[:200] for v in r] for r in result.rows[:8]],
            "total": len(result.rows), "more": result.cut, "error": result.error}


class Desk:
    def __init__(self, models, embed="", notes=None, memory=None):
        self.models = [Ollama(name, embed) for name in models]
        self.embed, self.notes, self.memory_path = embed, notes, memory
        self.token, self.lock, self.early = secrets.token_urlsafe(24), threading.Lock(), False
        self.folder = tempfile.TemporaryDirectory(prefix="second-look-")
        self.db = self.finder = None
        self.title, self.last, self.warning = "", ("", []), ""

    def use(self, target, title):
        db = open_database(target)
        self.finder = Finder(db, read_notes(self.notes), self.models[0].embed if self.embed else None)
        self.db, self.title, self.last = db, title, ("", [])

    def take(self, name, stream, size):
        kind = Path(name).suffix.lower()
        if kind not in KINDS:
            raise ValueError("pick a SQLite, CSV or Excel file")
        box = Path(self.folder.name) / secrets.token_hex(6)
        box.mkdir()
        place = box / ((re.sub(r"\W+", "_", Path(name).stem)[:60].strip("_") or "file") + kind)
        with open(place, "wb") as out:
            while size > 0:
                part = stream.read(min(size, 1 << 20))
                if not part:
                    raise ValueError("the file did not arrive completely")
                out.write(part)
                size -= len(part)
        self.use(place, Path(name).name)
        with open(place, "rb") as f:
            self.warning = NOT_ALL if kind in SQLITE and f.read(20)[18:] == b"\2\2" else ""
        self.db.name = f"picked file {Path(name).name}"

    def state(self):
        tables = {}
        for c in self.db.columns if self.db else []:
            tables.setdefault(c.table, []).append(c.name)
        changes = list(getattr(self.db, "changes", ()))
        if len(changes) > 30:
            changes = changes[:30] + [f"and {len(changes) - 30} more columns"]
        return {"title": self.title, "changes": changes, "tables": tables, "models": [m.name for m in self.models],
                "help": next(filter(None, (m.missing() for m in self.models)), "") or self.warning}

    def check(self, question, sql, quick=False):
        if quick:
            return self.for_page(question, sql, first_look(question, sql, self.db, self.finder, self.models))
        memory = Memory(self.memory_path)
        try:
            r = review(question, sql, self.db, self.finder, self.models, memory)
        finally:
            memory.close()
        return self.for_page(question, sql, r)

    def for_page(self, question, sql, r):
        others = different_answers(r.opinions)
        self.last = (question, [sql] + [o.sql for o in others])
        return {"verdict": r.verdict, "reason": r.reason, "odds": r.odds, "first": rows_for_page(r.result), "notes": list(r.findings.values()),
                "others": [{"model": o.model, "sql": o.sql, "result": rows_for_page(o.result), "why": o.why, "judged": o.judged} for o in others],
                "likely": r.likely, "judged": r.judged, "doubts": r.doubts, "missing": r.missing_checks, "asked": len(r.opinions), "sources": r.sources[:12], "remembered": [q for q, _, _ in r.remembered]}

    def prepare(self, question):
        memory = Memory(self.memory_path)
        try:
            other_queries(question, self.db, self.finder, self.models, memory.similar(self.db.name, question))
        finally:
            memory.close()
        return {"ready": True}

    def choose(self, number):
        question, queries = self.last
        if not isinstance(number, int) or not 0 <= number < len(queries):
            raise ValueError("there is nothing to choose")
        memory = Memory(self.memory_path)
        try:
            memory.save(self.db.name, question, queries[number], "\n".join(q for i, q in enumerate(queries) if i != number))
        finally:
            memory.close()
        return {"saved": True}


def clear_old(days=3):
    for old in Path(tempfile.gettempdir()).glob("second-look-*"):
        try:
            if old.is_dir() and not old.is_symlink() and time.time() - old.stat().st_mtime > days * 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue


def make_handler(desk):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, code, body, kind="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            for name, value in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                                ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def local(self):
            port = self.server.server_port
            if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return True
            self.answer(403, {"error": "this page only works on this computer"})
            return False

        def allowed(self):
            if not self.local():
                return False
            if secrets.compare_digest(self.headers.get("X-Second-Look", "").encode(), desk.token.encode()):
                return True
            self.answer(403, {"error": "open the page again from the terminal link"})
            return False

        def do_GET(self):
            if self.path == "/state":
                if self.allowed():
                    self.answer(200, desk.state())
            elif self.path == "/":
                if self.local():
                    self.answer(200, PAGE.read_text(encoding="utf-8").replace("__TOKEN__", desk.token), "text/html")
            elif self.local():
                self.answer(404, {"error": "no such page"})

        def read(self, size):
            part = self.rfile.read(min(size, self.left))
            self.left -= len(part)
            return part

        def skip_rest(self):
            self.left = min(self.left, MAX_FILE)
            try:
                self.connection.settimeout(5)
                while self.left > 0 and self.read(1 << 20):
                    pass
            except OSError:
                self.close_connection = True

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            self.left = max(size, 0)
            self.work(size)
            self.skip_rest()

        def work(self, size):
            if not self.allowed():
                return
            where = urlsplit(self.path)
            if size < 0 or size > (MAX_FILE if where.path == "/open" else MAX_TEXT):
                self.close_connection = True
                self.answer(413, {"error": "that is too large"})
                return
            free = desk.lock.acquire(timeout=0 if where.path == "/prepare" else 1)
            if not free and where.path != "/prepare" and desk.early:
                free = desk.lock.acquire(timeout=300)
            if not free:
                self.close_connection = True
                self.answer(429, {"error": "still working on the last one"})
                return
            desk.early = where.path == "/prepare"
            try:
                if where.path == "/open":
                    desk.take(parse_qs(where.query).get("name", [""])[0], self, size)
                    self.answer(200, desk.state())
                    return
                body = json.loads(self.read(size) or b"{}")
                if desk.db is None:
                    raise ValueError("pick a file first")
                if where.path in ("/check", "/quick"):
                    question, sql = str(body.get("question", "")).strip(), str(body.get("sql", "")).strip()
                    if not question or not sql:
                        raise ValueError("write the question and the query")
                    self.answer(200, desk.check(question[:2000], sql[:20000], where.path == "/quick"))
                elif where.path == "/prepare":
                    self.answer(200, desk.prepare(str(body.get("question", "")).strip()[:2000]))
                elif where.path == "/choose":
                    self.answer(200, desk.choose(body.get("number")))
                else:
                    self.answer(404, {"error": "no such page"})
            except (ValueError, OSError, ModelError, RuntimeError, AttributeError) as e:
                self.close_connection = True
                self.answer(400, {"error": str(e)[:300]})
            except sqlite3.Error as e:
                self.close_connection = True
                self.answer(500, {"error": f"the saved answers could not be read: {e}"[:300]})
            except (LookupError, TypeError, ArithmeticError) as e:
                self.close_connection = True
                self.answer(500, {"error": f"something went wrong with this question ({type(e).__name__}), try to write it another way"})
            finally:
                desk.early = False
                desk.lock.release()

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(prog="second-look-web", description="Second Look in your browser, only on this computer.")
    p.add_argument("database", nargs="?", help="SQLite, CSV or Excel file, or postgresql://user@host/name")
    p.add_argument("--notes", help="folder with dbt yml files or a markdown glossary")
    p.add_argument("--model", action="append", help="local model, repeat it up to 3 times to be more careful")
    p.add_argument("--embed", default="", help="local embedding model for search by meaning")
    p.add_argument("--memory", default=str(Path.home() / ".second-look" / "memory.db"))
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)
    clear_old()
    try:
        desk = Desk(list(dict.fromkeys(a.model or [usual_model(a.database)]))[:3], a.embed, a.notes, a.memory)
        if a.database:
            desk.use(a.database, a.database.split("?")[0].rsplit("/", 1)[-1] if "://" in a.database else Path(a.database).name)
        server = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(desk))
    except (OSError, ModelError, RuntimeError, ValueError, OverflowError, sqlite3.Error) as e:
        print(e, file=sys.stderr)
        return 2
    threading.Thread(target=desk.models[0].warm, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Second Look is open at {address}\nCtrl+C closes it")
    if not a.no_browser:
        threading.Timer(1, webbrowser.open, [address]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
