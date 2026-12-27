import argparse
import json
from collections import Counter
from pathlib import Path

from second_look.checks import run_checks
from second_look.compare import compare
from second_look.database import open_database

ANSWERS = Path(__file__).parent / "answers" / "strong_model.json"


def main():
    p = argparse.ArgumentParser(description="Repeat the test with the published queries of a strong 2026 model.")
    p.add_argument("queries", help="predict_dev.json from schemagate")
    p.add_argument("corrected", help="arcwise_plat_sql_only_with_diff.json, the corrected answers")
    p.add_argument("databases", help="the dev_databases folder of BIRD")
    p.add_argument("--save", help="write one line per query to this file")
    a = p.parse_args()
    judged, opened, count, lines = json.loads(ANSWERS.read_text(encoding="utf-8")), {}, Counter(), []
    queries = json.loads(Path(a.queries).read_text(encoding="utf-8"))
    for x in json.loads(Path(a.corrected).read_text(encoding="utf-8")):
        key, name = str(x["question_id"]), x["db_id"]
        if name not in opened:
            opened[name] = open_database(Path(a.databases) / name / f"{name}.sqlite")
        sql, db = queries[key].split("\t----- bird")[0], opened[name]
        good, got = db.run(x["SQL"]), db.run(sql)
        if not good.ok:
            continue
        right = got.ok and (set(map(str, got.rows)) == set(map(str, good.rows)) or compare(got, good) in ("same", "repeats"))
        found = sorted(run_checks(db, sql, got, x["question"])) if got.ok else ["does not run"]
        stopped = bool(found) or judged.get(key) == "no"
        count[right, "all"] += 1
        count[right, "checks"] += bool(found)
        count[right, "first look"] += stopped
        lines.append({"id": key, "right": right, "checks": found, "judge": judged.get(key, "")})
    for part in ("checks", "first look"):
        print(f"{part}: stopped at {count[False, part]} of {count[False, 'all']} wrong queries and {count[True, part]} of {count[True, 'all']} right ones")
    if a.save:
        Path(a.save).write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
