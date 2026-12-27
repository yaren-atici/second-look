import sqlite3
from pathlib import Path

from .search import words


class Memory:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path)
        self.con.execute("CREATE TABLE IF NOT EXISTS choices (id INTEGER PRIMARY KEY, base TEXT, question TEXT, sql TEXT, "
                         "rejected TEXT, saved TEXT DEFAULT CURRENT_TIMESTAMP)")
        self.con.commit()

    def save(self, base, question, sql, rejected=""):
        with self.con:
            self.con.execute("DELETE FROM choices WHERE base = ? AND question = ?", (base, question))
            self.con.execute("INSERT INTO choices (base, question, sql, rejected) VALUES (?, ?, ?, ?)", (base, question, sql, rejected))

    def similar(self, base, question, limit=2, least=0.5):
        mine = set(words(question))
        found = []
        for q, sql, day in self.con.execute("SELECT question, sql, date(saved) FROM choices WHERE base = ?", (base,)):
            other = set(words(q))
            score = len(mine & other) / len(mine | other) if mine | other else 0
            if score >= least:
                found.append((score, q, sql, day))
        return [f[1:] for f in sorted(found, key=lambda f: -f[0])[:limit]]

    def forget(self, base):
        with self.con:
            return self.con.execute("DELETE FROM choices WHERE base = ?", (base,)).rowcount

    def close(self):
        self.con.close()
