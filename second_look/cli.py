import argparse
import sqlite3
import sys
import threading
from pathlib import Path

from .database import open_database
from .memory import Memory
from .model import ModelError, Ollama, usual_model
from .notes import read_notes
from .review import different_answers, first_look, look, review
from .search import Finder


def show(result, limit=5):
    if not result.ok:
        return f"  {result.error}"
    lines = ["  " + " | ".join(result.names)]
    lines += ["  " + " | ".join("" if v is None else str(v)[:60] for v in row) for row in result.rows[:limit]]
    if len(result.rows) > limit:
        lines.append(f"  ... {len(result.rows)}{'+' if result.cut else ''} rows")
    return "\n".join(lines)


def clean(text):
    return "".join(c if c.isprintable() or c == "\n" else " " for c in text)


def main(argv=None):
    p = argparse.ArgumentParser(prog="second-look", description="A second opinion for SQL that a model wrote.")
    p.add_argument("database", help="SQLite, CSV or Excel file, or postgresql://user@host/name")
    p.add_argument("question")
    p.add_argument("--sql", required=True, help="the query to look at, or - to read it from stdin")
    p.add_argument("--notes", help="folder with dbt yml files or a markdown glossary")
    p.add_argument("--model", action="append", help="local model, repeat it up to 3 times to be more careful")
    p.add_argument("--embed", default="", help="local embedding model for search by meaning")
    p.add_argument("--memory", default=str(Path.home() / ".second-look" / "memory.db"))
    p.add_argument("--quick", action="store_true", help="only the data checks and one look at the query, a few seconds")
    p.add_argument("--full", action="store_true", help="always write a second query, also when the first look already found a problem")
    p.add_argument("--no-ask", action="store_true", help="print the review and do not ask anything")
    a = p.parse_args(argv)
    sql = sys.stdin.read() if a.sql == "-" else a.sql
    memory = None
    try:
        names = list(dict.fromkeys(a.model or [usual_model(a.database)]))[:3]
        models = [Ollama(name, a.embed) for name in names]
        threading.Thread(target=models[0].warm, daemon=True).start()
        db = open_database(a.database)
        finder = Finder(db, read_notes(a.notes), models[0].embed if a.embed else None)
        memory = Memory(a.memory)
        r = first_look(a.question, sql, db, finder, models) if a.quick else (review if a.full else look)(a.question, sql, db, finder, models, memory)
        odds = f" In tests, {r.odds} of 100 first answers in this situation were right." if r.odds else ""
        print(clean(f"\n{r.verdict.upper()}: {r.reason}{odds}\n\n1. The query you gave:\n{show(r.result)}"))
        for doubt in r.doubts:
            print(clean(f"\n? {doubt}"))
        if r.missing_checks:
            print(f"\n! {r.missing_checks}")
        others = different_answers(r.opinions)
        for n, o in enumerate(others, 2):
            print(clean(f"\n{n}. {o.model} answered:\n{show(o.result)}\n\n{o.sql}\n\n" + "\n".join(o.why)))
        if r.verdict == "ask" and r.likely is not None:
            print(f"\nMost likely right: {r.likely + 1}")
        for note in r.findings.values():
            print(clean(f"\n! {note}"))
        if r.sources:
            print(clean("\nBased on:\n" + "\n".join(f"  - {s}" for s in r.sources[:12])))
        if r.verdict == "ask" and not r.opinions and not a.quick:
            print("\nAdd --full to see how another model answers.")
        if others and r.verdict == "ask" and not a.no_ask and a.sql != "-" and sys.stdin.isatty():
            queries = [sql] + [o.sql for o in others]
            pick = input(f"\nWhich one did you mean? 1 = yours, or the number above, Enter = neither: ").strip()
            if pick.isdigit() and 1 <= int(pick) <= len(queries):
                chosen = queries.pop(int(pick) - 1)
                memory.save(db.name, a.question, chosen, "\n".join(queries))
                print("Saved, it will be used for similar questions.")
        return 0 if r.verdict in ("agree", "fine") else 1
    except (OSError, ModelError, RuntimeError, ValueError, sqlite3.Error) as e:
        print(e, file=sys.stderr)
        return 2
    except (LookupError, TypeError, ArithmeticError, AttributeError) as e:
        print(f"something went wrong with this question ({type(e).__name__}), try to write it another way", file=sys.stderr)
        return 2
    finally:
        if memory:
            memory.close()


if __name__ == "__main__":
    sys.exit(main())
