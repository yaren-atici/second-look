import csv
import io
import re
import sqlite3
from datetime import date
from pathlib import Path

MAX_COLUMNS = 2000
KEYWORDS = set("all as by case check default from group having in index into join limit not null on or order select set table then to union "
               "unique update user values view when where with".split())
NOTHING = {"na", "n/a", "#n/a", "nan", "null", "none", "-", "--", ".", "..", "?", "missing", "unknown", "(n/a)", "n/d", "–", "—"}
TOTAL = re.compile(r"(\w+ )?(sub)?totals?|toplam|genel toplam|suma|razem|summe|gesamt|somme", re.I)
MONEY = re.compile(r"\s*([$€£%₺¥]|zł|TL|PLN|EUR|USD|GBP)\s*")
FOOT = re.compile(r"\*|(sources?|notes?|kaynak|not|źródło|quelle)\s*:", re.I)
MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
CLOCK = r"(?:[ T](\d{1,2}):(\d\d)(?::(\d\d))?(?: ?([AP]M))?)?"
BY_PLACE = re.compile(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d\d)" + CLOCK, re.I)
YEAR_FIRST = re.compile(r"(\d{4})([./-])(\d{1,2})\2(\d{1,2})" + CLOCK, re.I)
DAY_NAME = re.compile(r"(\d{1,2})[ -]([A-Za-z]{3,9})\.?,?[ -](\d{4}|\d\d)" + CLOCK, re.I)
NAME_DAY = re.compile(r"([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})" + CLOCK, re.I)
WHOLE, NUMBER = re.compile(r"-?(0|[1-9]\d{0,17})"), re.compile(r"-?(0|[1-9]\d*)?\.\d+([eE][-+]?\d+)?|-?(0|[1-9]\d{0,17})")


def guess_encoding(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    if b"\0" in data[:200]:
        return "utf-16-le" if data[1:200:2].count(0) > data[0:200:2].count(0) else "utf-16-be"
    try:
        data.decode("utf-8-sig")
        return "utf-8-sig"
    except UnicodeDecodeError:
        pass
    if re.search(rb"[a-z][\xd5\xca][A-Za-z]", data):
        return "mac_roman"
    near = b"".join(set(re.findall(rb"(?<=[A-Za-z])[\x80-\xff]|[\x80-\xff](?=[A-Za-z])", data)))
    inside = b"".join(set(re.findall(rb"(?<=[A-Za-z])[\x80-\xff](?=[A-Za-z])", data)))
    west = set(near.decode("cp1252", "ignore"))
    polish = re.search(rb"[A-Za-z]\x9c[bcdklmnprtwz\xe6]|[a-z]\xf1[cdkst]|[a-z]\xe6(?![A-Za-z\x80-\xff])|\xc8[a-z]", data)
    if polish or set(inside.decode("cp1250", "ignore")) & set("ąłżźľťş") or set(near.decode("cp1250", "ignore")) & set("ěšžŠŽ") and not west & set("åñã"):
        return "cp1250"
    if set(near.decode("cp1254", "ignore")) & set("ğışĞİŞ") and not west & set("æèìø"):
        return "cp1254"
    if set(near.decode("cp1250", "ignore")) & set("őűŐŰ") and not west & set("ãàâêèôç"):
        return "cp1250"
    return "cp1252"


def read_text(path):
    data = Path(path).read_bytes()
    return data.decode(guess_encoding(data), errors="replace").lstrip("\ufeff")


def find_mark(text):
    bare = re.sub(r'"[^"]*"', "", text[:200_000])
    lines = [line for line in bare.splitlines()[:30] if line.strip()]
    best = (0, 0), ","
    for mark in ";\t|,":
        counts = [line.count(mark) for line in lines if mark in line]
        usual = max(set(counts), key=lambda n: (counts.count(n), n)) if counts else 0
        best = max(best, ((counts.count(usual), usual), mark), key=lambda b: b[0])
    return best[1]


def split_header(rows):
    filled = [sum(v is not None for v in r) for r in rows]
    usual = sorted(filled[:200])[len(filled[:200]) // 2]
    start = next(i for i, n in enumerate(filled) if n >= max(1, usual * 0.6) and (n > 1 or usual == 1))
    header, body, notes = list(rows[start]), rows[start + 1:], []
    width = max(len(r) for r in rows[start:])
    header += [None] * (width - len(header))
    above = [i for i, v in enumerate(rows[start - 1]) if v is not None] if start else []
    words = sum(isinstance(v, str) and not NUMBER.fullmatch(v) for v in header)
    if len(above) > 1 and above[-1] >= max(2, width // 3) and words >= filled[start] * 0.8:
        group = None
        for i in range(width):
            group = rows[start - 1][i] if i in above else group
            header[i] = " ".join(str(v) for v in (group, header[i]) if v is not None) or None
        notes, start = ["the names come from two header lines"], start - 1
    if not words and body and width > 1 and None not in header:
        notes.append("the first line looks like data, but it was used for the names")
    if start:
        notes.append(f"{start} line{'s' if start > 1 else ''} above the header left out")
    names = [str(v) if v is not None else "" for v in header]
    body = [(list(r) + [None] * width)[:width] for r in body]
    keep = [i for i in range(width) if names[i] or any(r[i] is not None for r in body)]
    names, body = [names[i] for i in keep], [[r[i] for i in keep] for r in body]
    while len(body) > 1 and len(names) > 2 and is_foot(body[-1]):
        body.pop()
        notes = [n for n in notes if "foot" not in n] + ["the foot note at the bottom left out"]
    whole = len(body)
    while len(body) > 1 and is_total(body[-1]):
        body.pop()
    if len(body) < whole:
        notes.append("the total row at the bottom left out")
    return names, body, notes


def clean_names(names):
    out, seen = [], set()
    for i, name in enumerate(names, 1):
        name = re.sub(r"\s+", " ", name.replace('"', "").replace("\0", "")).strip().rstrip(":").strip() or f"column {i}"
        base, n = name, 2
        while name.lower() in seen:
            name, n = f"{base} {n}", n + 1
        seen.add(name.lower())
        out.append(name)
    return out


def month_number(name):
    full = "january february march april may june july august september october november december".split()
    name = name.lower()
    return MONTHS.get(name[:3]) if name in full or len(name) == 3 or name == "sept" else None


def year_of(text):
    year = int(text)
    if len(text) == 4:
        return year
    year += 2000
    return year - 100 if year > date.today().year + 10 else year


def read_dates(values):
    real = [v for v in values if v.lower() not in NOTHING]
    for shape in (YEAR_FIRST, BY_PLACE, DAY_NAME, NAME_DAY):
        if real and shape.fullmatch(real[0]):
            break
    else:
        return None
    found = {v: shape.fullmatch(v) for v in real}
    if not all(found.values()):
        return None
    order = ""
    if shape is BY_PLACE:
        first, second = max(int(m[1]) for m in found.values()), max(int(m[3]) for m in found.values())
        dots = all(m[2] == "." for m in found.values())
        if first <= 12 and second <= 12 and not dots:
            return {}, f"kept as text, dates like {real[0]} can start with the day or the month", "TEXT"
        if any(m[2] == "-" and len(m[4]) == 2 for m in found.values()):
            return None
        order = "month" if second > 12 else "day"
    out = {}
    for v, m in found.items():
        if shape is YEAR_FIRST:
            y, mo, d = int(m[1]), int(m[3]), int(m[4])
        elif shape is BY_PLACE:
            y, mo, d = year_of(m[4]), int(m[3 if order == "day" else 1]), int(m[1 if order == "day" else 3])
        elif shape is DAY_NAME:
            y, mo, d = year_of(m[3]), month_number(m[2]), int(m[1])
        else:
            y, mo, d = int(m[3]), month_number(m[1]), int(m[2])
        hour, minute, second, half = m.groups()[-4:]
        try:
            day = date(y, mo or 0, d).isoformat()
        except ValueError:
            return None
        if hour:
            hour = int(hour) % 12 + (12 if half.lower() == "pm" else 0) if half else int(hour)
            day += f" {hour:02}:{minute}" + (f":{second}" if second else "")
        out[v] = day
    if all(k == v for k, v in out.items()):
        return None
    old = max(out, key=out.get)
    return out, f"dates like {old} are now {out[old]}", "TEXT"


def read_numbers(values, comma_is_decimal=False):
    real = [v for v in values if v.lower() not in NOTHING]
    if not real or not any(c.isdigit() for c in "".join(real)):
        return None
    signs = {found[1] for v in real for found in [MONEY.search(v)] if found}
    if not comma_is_decimal and all(re.fullmatch(r"-?[\d.\s]*(,\d{1,2})?", MONEY.sub("", v)) for v in real):
        comma_is_decimal = sum("," in v for v in real) * 2 > len(real)
    dots_too = comma_is_decimal and any(re.search(r"\.\d{3},\d", v) for v in real)
    out, points, marks, minus = {}, False, False, False
    for v in real:
        plain = MONEY.sub("", v)
        if plain.startswith("−"):
            plain, minus = "-" + plain[1:], True
        short = re.sub(r"(?<=\d)\s*([*†‡]+|\[\w+\])$", "", plain)
        plain, marks = short, marks or short != plain
        if re.fullmatch(r"-?\d{1,3}(\s\d{3})+([.,]\d+)?", plain):
            plain = re.sub(r"\s", "", plain)
        if dots_too and re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", plain):
            plain = plain.replace(".", "")
        if comma_is_decimal and "." not in plain and re.fullmatch(r"-?\d+(,\d+)?", plain):
            points = points or bool(re.search(r",(\d{1,2}|\d{4,})$", plain))
            plain = plain.replace(",", ".")
        elif not comma_is_decimal and re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", plain):
            plain = plain.replace(",", "")
        if not NUMBER.fullmatch(plain) or re.fullmatch(r"-?0\d+", plain):
            return None
        out[v] = float(plain) if "." in plain or "e" in plain.lower() else int(plain)
    if comma_is_decimal and not points and any("," in v for v in real):
        return None
    about = [f"{sign} removed from the numbers" for sign in sorted(signs)]
    if any("," in v for v in real):
        about.append("decimal commas became points" if comma_is_decimal else "commas removed from the numbers")
    if minus:
        about.append("long minus signs became normal ones")
    if marks:
        about.append("marks like * after the numbers removed")
    if len(real) < len(values):
        about.append("words like N/A are empty")
    return out, ", ".join(about), "REAL" if any(isinstance(v, float) for v in out.values()) else "INTEGER"


def is_foot(row):
    filled = [v for v in row if v is not None]
    return len(filled) == 1 and isinstance(filled[0], str) and bool(FOOT.match(filled[0]))


def is_total(row):
    words = [v for v in row if isinstance(v, str) and not NUMBER.fullmatch(v)]
    return bool(words and TOTAL.fullmatch(words[0].rstrip(":").strip()))


def read_rows(text, mark):
    def rows(t):
        return [r for r in csv.reader(io.StringIO(t, newline=""), delimiter=mark) if any(v.strip() for v in r)]

    def uneven(found):
        return sum(len(r) != len(found[0]) for r in found)

    usual = rows(text)
    if '\\"' not in text:
        return usual
    other = rows(re.sub(r'\\(["\\])', lambda m: '""' if m[1] == '"' else "\\", text))
    inside = re.search(r'\\"(?!["\r\n]|$|' + re.escape(mark) + ")", text)
    return other if (uneven(other), -len(other), not inside) < (uneven(usual), -len(usual), bool(inside)) else usual


def table_name(text):
    name = re.sub(r"\W+", "_", text).strip("_").lower() or "data"
    return f"data_{name}" if name[0].isdigit() or name in KEYWORDS else name


def fill_table(con, table, names, rows, comma_is_decimal=False):
    if len(names) > MAX_COLUMNS:
        raise ValueError(f"a table can have at most {MAX_COLUMNS} columns, this one has {len(names)}")
    names, kinds, about = clean_names(names), [], {}
    for i, name in enumerate(names):
        values = [r[i] for r in rows if r[i] is not None]
        words = {v for v in values if isinstance(v, str)}
        got = None
        if words and all(NUMBER.fullmatch(v) for v in words) and not any(re.fullmatch(r"-?0\d+", v) for v in words):
            got = {v: int(v) if WHOLE.fullmatch(v) else float(v) for v in words}, "", ""
        elif words:
            got = read_numbers(words, comma_is_decimal) or read_dates(words)
            if got is None and len(words) < len(set(values)) and all(w.lower() in NOTHING for w in words):
                got = {}, "words like N/A are empty", ""
        if got:
            for row in rows:
                if isinstance(row[i], str):
                    row[i] = got[0].get(row[i], None if row[i].lower() in NOTHING else row[i])
            if got[1]:
                about[f"{table}.{name}"] = got[1]
            values = [r[i] for r in rows if r[i] is not None]
        texts = [v for v in values if isinstance(v, str)]
        if not values or texts:
            kinds.append("TEXT")
            odd = [v for v in texts if not NUMBER.fullmatch(v)]
            if values and 0 < len(odd) <= len(values) * 0.1:
                about[f"{table}.{name}"] = f"mostly numbers, but kept as text because of values like {odd[0][:30]!r}"
        else:
            kinds.append("REAL" if any(isinstance(v, float) for v in values) else "INTEGER")
    columns = ", ".join(f'"{n}" {k}' for n, k in zip(names, kinds))
    con.execute(f'CREATE TABLE "{table}" ({columns})')
    con.executemany(f'INSERT INTO "{table}" VALUES ({", ".join("?" * len(names))})', rows)
    return about


def csv_to_sqlite(source, target, table=None):
    text = read_text(source)
    if not text.strip():
        raise ValueError("the file is empty")
    csv.field_size_limit(10_000_000)
    said = re.match(r"sep=(.)\r?\n", text)
    text, mark = (text[said.end():], said[1]) if said else (text, find_mark(text))
    try:
        rows = [[v.strip() or None for v in r] for r in read_rows(text, mark)]
    except csv.Error as e:
        raise ValueError(f"the file could not be read: {e}") from e
    if not rows:
        raise ValueError("the file is empty")
    names, body, notes = split_header(rows)
    name = table_name(table or Path(source).stem)
    con = sqlite3.connect(target)
    try:
        about = fill_table(con, name, names, body, mark == ";")
        if notes:
            about[name] = ", ".join(notes)
        con.commit()
    finally:
        con.close()
    return about
