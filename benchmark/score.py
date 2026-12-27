import argparse
import json
from collections import Counter
from pathlib import Path

from second_look.checks import CHECKS
from second_look.database import open_database
from second_look.model import Ollama
from second_look.review import review
from second_look.search import Finder

ANSWERS = Path(__file__).parent / "answers" / "nl2sql_bugs.json"


class Saved:
    name, steps = "saved answers", True

    def __init__(self, answer):
        self.answer, self.queries, self.judged = answer, [answer["sql"], answer.get("retry", "")], False

    def write(self, prompt):
        first, self.judged = not self.judged, True
        return self.answer["judge"] if first else ""

    def write_sql(self, prompt):
        return self.queries.pop(0) if self.queries else ""


def main():
    p = argparse.ArgumentParser(description="Repeat the test with 300 queries from NL2SQL-BUGs.")
    p.add_argument("bugs", help="NL2SQL-Bugs-with-evidence.json")
    p.add_argument("databases", help="the dev_databases folder of BIRD")
    p.add_argument("--live", help="ask this Ollama model again and not the saved answers, takes about an hour")
    p.add_argument("--save", help="write one line per query to this file")
    a = p.parse_args()
    saved, opened, count, lines = json.loads(ANSWERS.read_text(encoding="utf-8")), {}, Counter(), []
    for x in json.loads(Path(a.bugs).read_text(encoding="utf-8")):
        key = str(x["id"])
        if key not in saved:
            continue
        if x["db_id"] not in opened:
            db = open_database(Path(a.databases) / x["db_id"] / f"{x['db_id']}.sqlite")
            opened[x["db_id"]] = db, Finder(db)
        r = review(x["question"], x["sql"], *opened[x["db_id"]], [Ollama(a.live) if a.live else Saved(saved[key])])
        passed = r.verdict in ("agree", "fine")
        count[bool(x["label"]), passed] += 1
        lines.append({"id": key, "right": bool(x["label"]), "verdict": r.verdict, "judge": r.judged, "checks": sorted(r.findings), "unfinished": r.unfinished})
        print(f"{len(lines)}/{len(saved)}", end="\r", flush=True)
    print()
    wrong, right = count[False, True] + count[False, False], count[True, True] + count[True, False]
    print(f"{len(lines)} queries, {len(CHECKS)} data checks")
    print(f"right decisions: {(count[False, False] + count[True, True]) / len(lines):.1%}")
    print(f"wrong queries it stopped at: {count[False, False]} of {wrong}")
    print(f"right queries it stopped at: {count[True, False]} of {right}")
    print(f"right when it says fine: {count[True, True] / (count[True, True] + count[False, True]):.1%}")
    if a.save:
        Path(a.save).write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
