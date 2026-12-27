import os
import sqlite3
import sys
import time
from pathlib import Path

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as e:
    raise SystemExit('the MCP server needs one more package: pip install "mcp>=2,<3"') from e

from .database import open_database
from .explain import hide_values
from .memory import Memory
from .model import ModelError, Ollama, usual_model
from .notes import read_notes
from .review import different_answers, first_look, look
from .search import Finder

app = MCPServer("second-look")
NEXT = {
    "fine": "This was only the quick look. For an important number, check it again with quick set to false.",
    "agree": "Use the answer, and say that a separate query gave the same result.",
    "ask": "Do not present the answer as final. Read the warnings and the differences. If your query has a mistake, fix it and check it once more. "
           "If the question can mean two things, ask the user which one.",
    "unsure": "Say that the answer could not be confirmed.",
    "broken": "Fix the query and check it again.",
}
KEEP_SECONDS = 600
opened = {}
ALONE = "The checks found nothing wrong, but no second query could confirm it. Say so if the number is important."


def open_once(target, notes, embed, model):
    def stamp(path):
        try:
            return os.stat(path).st_mtime_ns, os.stat(path).st_size
        except OSError:
            return None

    key = (target, notes, embed, stamp(target), stamp(f"{target}-wal"))
    if opened.get("key") != key or time.monotonic() - opened["time"] > KEEP_SECONDS:
        db = open_database(target)
        finder = Finder(db, read_notes(notes), model.embed if embed else None)
        opened.update(key=key, time=time.monotonic(), pair=(db, finder))
    return opened["pair"]


def short(result):
    return [[v if v is None or isinstance(v, (int, float)) else str(v)[:200] for v in row] for row in result.rows[:5]]


@app.tool()
def check_sql(question: str, sql: str, quick: bool = False) -> dict:
    """Get a second opinion on a SQL query before trusting its answer. Read only. quick takes a few seconds, but it misses more mistakes."""
    if len(question) > 2000 or len(sql) > 20000:
        return {"verdict": "error", "reason": "the question or the query is too long"}
    memory = None
    try:
        target = os.environ.get("SECOND_LOOK_DB", "")
        if not target:
            raise ValueError("no database was given, start second-look-mcp with the path of the database file")
        embed = os.environ.get("SECOND_LOOK_EMBED", "")
        names = [n.strip() for n in (os.environ.get("SECOND_LOOK_MODELS") or usual_model(target)).split(",") if n.strip()]
        models = [Ollama(n, embed) for n in names[:3]]
        db, finder = open_once(target, os.environ.get("SECOND_LOOK_NOTES"), embed, models[0])
        memory = Memory(os.environ.get("SECOND_LOOK_MEMORY", Path.home() / ".second-look" / "memory.db"))
        r = first_look(question, sql, db, finder, models) if quick else look(question, sql, db, finder, models, memory)
    except (OSError, ModelError, RuntimeError, ValueError, sqlite3.Error) as e:
        return {"verdict": "error", "reason": str(e)}
    except (LookupError, TypeError, ArithmeticError, AttributeError) as e:
        return {"verdict": "error", "reason": f"something went wrong with this question ({type(e).__name__}), try to write it another way"}
    finally:
        if memory:
            memory.close()
    show = os.environ.get("SECOND_LOOK_SHOW_ROWS") == "1"
    names = {n.lower() for c in db.columns for n in (c.table, c.name)}
    seen = {str(v) for some in (*finder.seen.values(), *finder.examples.values()) for v in some}
    seen |= {str(v) for got in (r.result, *(o.result for o in r.opinions)) for row in got.rows[:20] for v in row}
    safe = str if show else lambda text: hide_values(text, f"{question} {sql}", names, seen)
    safe_sql = str if show else lambda text: hide_values(text, f"{question} {sql}", names)
    others = [{"model": o.model, "same": o.same, "sql": safe_sql(o.sql), "error": safe(o.result.error), "differences": [safe(w) for w in o.why], "judge_says_right": o.judged,
               **({"rows": short(o.result)} if show else {})} for o in r.opinions]
    likely = None if r.likely is None else ([sql] + [o.sql for o in different_answers(r.opinions)])[r.likely]
    answer = {"verdict": r.verdict, "reason": safe(r.reason) if r.verdict == "broken" else r.reason, "next_step": ALONE if r.verdict == "fine" and not quick else NEXT[r.verdict],
              "right_out_of_100_in_tests": r.odds or None, "judge_says_right": r.judged, "most_likely_sql": likely and safe_sql(likely),
              "checks_not_finished": r.missing_checks or None, "warnings": [safe(w) for w in [*r.findings.values(), *r.doubts]], "others": others, "based_on": [safe(str(x)) for x in r.sources[:12]]}
    if show:
        answer["rows"] = short(r.result)
    else:
        answer["left_out"] = "Rows and values from the data are left out, so they stay on this computer."
    return answer


def main():
    if len(sys.argv) > 1:
        os.environ["SECOND_LOOK_DB"] = sys.argv[1]
    app.run()


if __name__ == "__main__":
    main()
