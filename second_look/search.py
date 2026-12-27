import math
import os
import re
import time
import unicodedata
from collections import Counter

from .database import quote

STOP = set("a an and are as at be been by can did do does for from had has have how in into is it its list many me much "
           "of on or our please provide show than that the their them there these they this to was we were what when where "
           "which who whose will with you your give each every all any".split())


ENGLISH = set("the what which how who where when list show give find name of all are is".split())
READ_SECONDS = 30


def plain(text):
    flat = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L").replace("ı", "i"))
    return "".join(c for c in flat if not unicodedata.combining(c))


def words(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", plain(text)).lower().replace("_", " ")
    out = []
    for w in re.findall(r"[^\W\d_]+|\d+", text):
        if w in STOP:
            continue
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def fold(text):
    return " ".join(re.findall(r"\w+", plain(text.casefold())))


def english(question):
    return bool(ENGLISH & set(re.findall(r"[a-z]+", question.lower())))


def same_start(one, two):
    same = len(os.path.commonprefix([one, two]))
    return same > 3 and same * 2 >= max(len(one), len(two))


def cosine(a, b):
    top = sum(x * y for x, y in zip(a, b))
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return top / size if size else 0.0


class Search:
    def __init__(self, texts, embed=None):
        self.counts = [Counter(words(t)) for t in texts]
        seen = Counter(w for c in self.counts for w in c)
        n = len(texts)
        self.weight = {w: math.log(1 + (n - k + 0.5) / (k + 0.5)) for w, k in seen.items()}
        self.sizes = [sum(c.values()) for c in self.counts]
        self.average = sum(self.sizes) / n if n else 1
        self.embed = embed
        self.vectors = embed(texts) if embed and texts else None

    def asked(self, question):
        said = words(question)
        if english(question):
            return said
        return list(dict.fromkeys(k for w in said for k in ([w] if w in self.weight else self.close(w))))

    def close(self, word):
        return [k for k in self.weight if same_start(word, k)]

    def by_words(self, question):
        scores, said = [], self.asked(question)
        for c, size in zip(self.counts, self.sizes):
            s = 0.0
            for w in said:
                if w in c:
                    s += self.weight[w] * c[w] * 2.2 / (c[w] + 1.2 * (0.25 + 0.75 * size / (self.average or 1)))
            scores.append(s)
        return scores

    def rank(self, question):
        scores = self.by_words(question)
        order = sorted(range(len(scores)), key=lambda i: -scores[i])
        if not self.vectors:
            return order
        q = self.embed([question])[0]
        near = [cosine(q, v) for v in self.vectors]
        meaning = iter(sorted(range(len(near)), key=lambda i: -near[i]))
        mixed = []
        for n, i in enumerate(order, 1):
            mixed.append(i)
            if n % 3 == 0:
                mixed.append(next(meaning))
        return list(dict.fromkeys(mixed))


class Finder:
    def __init__(self, db, notes=(), embed=None):
        self.db = db
        by_column = {(n.table.lower(), n.column.lower()): n for n in notes if n.column}
        for c in db.columns:
            note = by_column.get((c.table.lower(), c.name.lower()))
            if note:
                c.note, c.source = note.text, note.source
        self.general = [n for n in notes if not n.column]
        self.columns = Search([f"{c.table} {c.name} {c.name} {c.note}" for c in db.columns], embed)
        self.facts = Search([f"{n.table} {n.text}" for n in self.general], embed)
        self.examples, self.places, self.seen, end = {}, {}, {}, time.monotonic() + READ_SECONDS
        for i, c in enumerate(db.columns):
            if c.type and not re.search("char|text|clob|string", c.type, re.I):
                continue
            if time.monotonic() > end:
                break
            found = db.samples(c.table, c.name)
            self.examples[i] = found[:3]
            for v in found:
                self.places.setdefault(fold(v), {}).setdefault(i, []).append(v)

    def some_values(self, place):
        if place not in self.seen:
            c = self.db.columns[place]
            name = quote(c.name)
            got = self.db.run(f"SELECT DISTINCT {name} FROM {quote(c.table)} WHERE {name} IS NOT NULL LIMIT 3")
            self.seen[place] = [v if isinstance(v, (int, float)) else " ".join(str(v).split())[:60] for (v,) in got.rows]
        return self.seen[place]

    def values(self, question):
        parts = re.findall(r"\w+", question)
        found = {}
        for n in range(6, 0, -1):
            for i in range(len(parts) - n + 1):
                piece = parts[i:i + n]
                if n == 1 and (len(piece[0]) < 3 or piece[0].lower() in STOP):
                    continue
                for col, written in self.places.get(fold(" ".join(piece)), {}).items():
                    found.setdefault(col, next((v for v in written if v == " ".join(piece)), written[0]))
        return found

    def find(self, question, size=20):
        values = self.values(question)
        strong = sorted(values, key=lambda i: -len(values[i]))[:size // 2]
        chosen = strong + [i for i in self.columns.rank(question) if i not in strong]
        chosen = set(chosen[:size])
        tables = {self.db.columns[i].table for i in chosen}
        chosen |= {i for i, c in enumerate(self.db.columns) if c.is_key and c.table in tables}
        score = self.facts.by_words(question)
        facts = [self.general[i] for i in self.facts.rank(question) if score[i] > 0 or self.facts.vectors][:4]
        return sorted(chosen), {i: values[i] for i in strong}, facts
