import copy
import difflib
import re
import time

import sqlglot
from sqlglot import exp

from .compare import table, tidy
from .database import quote
from .search import english, plain, same_start, words
from .table_file import read_dates

SINGLE = (exp.Count, exp.Sum, exp.Avg)
SIZE = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)


def text(db, tree):
    return tree.sql(dialect=db.dialect)


def changed(db, tree, before):
    after = db.run(text(db, tree))
    return after.ok and set(table(after)) != set(table(before))


def check_empty(db, tree, result):
    if not result.rows:
        return "The query returned no rows. A filter value may not exist in the data."
    if all(v is None for row in result.rows for v in row):
        return "The query returned only empty values."
    asked = [x.unalias().unnest() for x in tree.expressions] if isinstance(tree, exp.Select) else []
    if asked and all(isinstance(x, (exp.Predicate, exp.Connector, exp.Not)) for x in asked):
        return None
    if len(result.rows) == 1 and all(v is None or v == 0 for v in result.rows[0]):
        return "The answer is zero. Check that the filter values are written like in the data."


def check_division(db, tree, result):
    if not tree.find(exp.Div):
        return None
    new = tree.copy()
    for div in list(new.find_all(exp.Div)):
        div.set("this", exp.Mul(this=exp.Paren(this=div.this.copy()), expression=exp.Literal.number("1.0")))
    if changed(db, new, result):
        return "Whole numbers are divided, so the part after the decimal point is lost."


def ordered(tree):
    if isinstance(tree, exp.Select) and tree.args.get("limit") and tree.args.get("order"):
        return tree.args["order"].expressions


def check_tie(db, tree, result):
    if not ordered(tree):
        return None
    answers = []
    for desc in (False, True):
        new = tree.copy()
        for place in range(1, min(len(result.names), 20) + 1):
            new.args["order"].append("expressions", exp.Ordered(this=exp.Literal.number(place), desc=desc))
        got = db.run(text(db, new))
        if not got.ok:
            return None
        answers.append(set(table(got)))
    if answers[0] != answers[1]:
        return "Several rows share the same rank, and LIMIT keeps only some of them."


def check_nulls(db, tree, result):
    keys = ordered(tree)
    if not keys or bool(keys[0].args.get("desc")) != (db.nulls_first_when == "desc"):
        return None
    new = tree.copy()
    order = new.args["order"]
    first = order.expressions[0].this.copy()
    if isinstance(first, exp.Literal):
        return None
    order.set("expressions", [exp.Ordered(this=exp.Is(this=exp.Paren(this=first), expression=exp.Null()))] + order.expressions)
    if changed(db, new, result):
        return f"Empty values are sorted first, so a missing value was treated as the {'highest' if db.nulls_first_when == 'desc' else 'lowest'} one."


def counted_columns(node):
    if isinstance(node, exp.Column):
        return [node]
    if isinstance(node, exp.Case):
        parts = [i.args.get("true") for i in node.args["ifs"]] + [node.args.get("default")]
    elif isinstance(node, exp.If):
        parts = [node.args.get("true"), node.args.get("false")]
    else:
        parts = list(node.iter_expressions())
    return [c for part in parts if part is not None for c in counted_columns(part)]


def table_of(column, tables, homes):
    if column.table:
        return {column.table.lower()} & set(tables)
    return homes.get(column.name.lower(), set())


def group_parts(tree, homes):
    parts = []
    for g in tree.args["group"].expressions if tree.args.get("group") else []:
        if isinstance(g, exp.Literal) and g.is_int and 0 < int(g.this) <= len(tree.expressions):
            g = tree.expressions[int(g.this) - 1].unalias()
        elif isinstance(g, exp.Column) and not g.table and g.name.lower() not in homes:
            g = next((x.unalias() for x in tree.expressions if x.alias.lower() == g.name.lower()), g)
        parts.append(g.copy())
    return parts


def row_key(db, t):
    main = [c.name for c in db.columns if c.is_main and c.table.lower() == t.name.lower()]
    return f"{quote(t.alias_or_name)}.{quote(main[0]) if len(main) == 1 else db.row_id}"


def counts_other_table(db, tree, tables, alias, value, question):
    things = asked_things(question)
    if stem(tables[alias].name) in things:
        return False
    keys = [row_key(db, t) for t in tables.values() if stem(t.name) in things]
    for other, t in tables.items():
        keys += [f"{quote(other)}.{quote(b)}" for a, b, c, _ in db.links if a.lower() == t.name.lower() and stem(c) in things]
    if not keys:
        return False
    new = tree.copy()
    new.set("expressions", [sqlglot.parse_one(f"COUNT(DISTINCT {keys[0]})", dialect=db.dialect)])
    got = db.run(text(db, new))
    return got.ok and len(got.rows) == 1 and got.rows[0][0] == value


def used_columns(db, sql):
    try:
        tree = sqlglot.parse_one(sql, dialect=db.dialect)
    except (sqlglot.errors.SqlglotError, RecursionError):
        return []
    tables, names = {t.name.lower() for t in tree.find_all(exp.Table)}, {c.name.lower() for c in tree.find_all(exp.Column)}
    return [i for i, c in enumerate(db.columns) if c.table.lower() in tables and c.name.lower() in names]


def check_repeats(db, tree, result, question=""):
    if not isinstance(tree, exp.Select) or not tree.args.get("joins"):
        return None
    source = tree.args.get("from_") or tree.args.get("from")
    tables = {t.alias_or_name.lower(): t for t in [source.this, *(j.this for j in tree.args["joins"])] if isinstance(t, exp.Table)}
    homes, keys = {}, set()
    for alias, t in tables.items():
        for c in db.columns:
            if c.table.lower() == t.name.lower():
                homes.setdefault(c.name.lower(), set()).add(alias)
                if c.is_main:
                    keys.add((alias, c.name.lower()))
    group = tree.args.get("group")
    per_row = {(a, c.name.lower()) for c in (group.find_all(exp.Column) if group else []) for a in table_of(c, tables, homes)} & keys
    parts = group_parts(tree, homes)
    labels = [f"part{n}" for n in range(len(parts))]
    rest = {k: v for k, v in tree.args.items() if k in ("from_", "from", "joins", "where") and v}
    for call in [c for item in tree.expressions for c in item.find_all(*SINGLE)]:
        if call.find_ancestor(exp.Select) is not tree or call.find(exp.Distinct):
            continue
        used = set()
        for column in counted_columns(call.this):
            used |= table_of(column, tables, homes)
        if len(used) != 1:
            continue
        alias = used.pop()
        if isinstance(call, exp.Count) and any(a == alias for a, _ in per_row):
            continue
        inner = exp.Select(**{k: v.copy() if isinstance(v, exp.Expression) else [x.copy() for x in v] for k, v in rest.items()})
        row = sqlglot.parse_one(row_key(db, tables[alias]), dialect=db.dialect)
        inner.set("expressions", [exp.alias_(row, "row_number"), exp.alias_(call.this.copy(), "counted")]
                  + [exp.alias_(p.copy(), label) for p, label in zip(parts, labels)])
        name = call.key.upper()
        each = "".join(f"{label}, " for label in labels)
        by = f" GROUP BY {', '.join(labels)}" if labels else ""
        start = f"WITH joined AS ({text(db, inner)}) SELECT {each}{name}(counted) FROM "
        before = db.run(f"{start}joined{by}")
        after = db.run(f"{start}(SELECT DISTINCT {each}row_number, counted FROM joined) AS once{by}")
        if not before.ok or not after.ok:
            continue
        once = {row[:-1]: row[-1] for row in after.rows}
        for *place, value in before.rows:
            other = once.get(tuple(place))
            if value is not None and other is not None and tidy(value) != tidy(other):
                alone = not place and isinstance(call, exp.Count) and len(tree.expressions) == 1 and tree.expressions[0].unalias() is call
                if alone and counts_other_table(db, tree, tables, alias, value, question):
                    continue
                real = tables[alias].name
                where = f" for {', '.join(repr(str(p)[:40]) for p in place)}" if place else ""
                return f"The join repeats rows of {real}. {name}{where} gives {value:.10g}, but {other:.10g} if each row of {real} is used once."


def stem(word):
    word = word.lower()
    return word[:-3] + "y" if word.endswith("ies") else word[:-1] if word.endswith("s") else word


STOP_AT = set("in of for from that who which with were was did does do have has had are is to by on at among whose where contain contains".split())


def asked_things(question):
    found = re.search(r"(?:how many|number of|percent(?:age)?s? of|ratio of)\s+(?:percent(?:age)?s?\s+)?(?:of\s+)?(?:all\s+)?(?:the\s+)?(.+)", question, re.I)
    if found and re.match(r"(them|those|these)\b", found[1], re.I):
        found = re.search(r"(?:among|of)\s+(?:all\s+)?(?:the\s+)?(?!them|those|these)(.+)", question, re.I)
    out = set()
    for w in re.findall(r"[a-z]+", found[1].lower())[:6] if found else []:
        if w in STOP_AT:
            break
        out.add(stem(w))
    return out - {"the"}


def check_counted(db, tree, result, question):
    if not isinstance(tree, exp.Select) or tree.args.get("group") or len(result.rows) != 1:
        return None
    ones = [x for item in tree.expressions for x in item.find_all(exp.Sum) if isinstance(x.this, (exp.Case, exp.If)) and {n.this for n in x.find_all(exp.Literal) if isinstance(n.parent, (exp.If, exp.Case))} == {"0", "1"}]
    counts = [c for item in tree.expressions for c in item.find_all(exp.Count) if c.find_ancestor(exp.Select) is tree] + ones
    if not counts or any(c.find(exp.Distinct) for c in counts):
        return None
    source = tree.args.get("from_") or tree.args.get("from")
    used = [t for t in [source.this, *(j.this for j in tree.args.get("joins") or [])] if isinstance(t, exp.Table)]
    names = {c.table for c in db.columns}
    things = asked_things(question)
    if re.search(r"\b(percentages?|ratio|proportion)\b", question, re.I) and not things & {stem(n) for n in names}:
        outside = re.sub(r"\bin (\S+ ){0,2}\S+", " ", question.lower())
        things = {stem(w) for w in re.findall(r"[a-z]+", outside)} & {stem(t.name) for t in used}
    for thing in sorted(names):
        if stem(thing) not in things:
            continue
        key = [row_key(db, t) for t in used if t.name.lower() == thing.lower()]
        for t in used:
            key += [f"{quote(t.alias_or_name)}.{quote(b)}" for a, b, c, _ in db.links if a.lower() == t.name.lower() and c.lower() == thing.lower()]
        fixed = {e.this.name.lower() for e in tree.find_all(exp.EQ) if isinstance(e.this, exp.Column) and isinstance(e.expression, exp.Literal)}
        if not key or key[0].split(".")[-1].strip('`"').lower() in fixed:
            continue
        new = tree.copy()
        new.set("expressions", [exp.Count(this=exp.Star()), sqlglot.parse_one(f"COUNT(DISTINCT {key[0]})", dialect=db.dialect)])
        got = db.run(text(db, new))
        if got.ok and got.rows and got.rows[0][1] and got.rows[0][0] > got.rows[0][1]:
            return f"The question asks about {thing}. The query counts {got.rows[0][0]} rows, but they belong to {got.rows[0][1]} different {thing}."


def check_dates(db, tree, result):
    new, hit = tree.copy(), False
    for node in list(new.find_all(exp.GT, exp.LTE, exp.Between)):
        column = node.this
        end = node.args.get("high") if isinstance(node, exp.Between) else node.expression
        if isinstance(column, exp.Column) and isinstance(end, exp.Literal) and re.fullmatch(r"\d{4}-\d\d-\d\d", end.name):
            node.set("this", exp.Anonymous(this="date", expressions=[column.copy()]))
            hit = True
    if hit and changed(db, new, result):
        return "The dates in the data also hold a time, so the day at the edge of the range is counted differently than you may expect."


def check_mentioned(db, tree, result, question):
    names = {c.table.lower() for c in db.columns} | {c.name.lower() for c in db.columns} | {re.split(r'[/\\ ]', db.name)[-1].lower().split('.')[0]}
    codes = re.findall(r"\b(?=\w*[A-Za-z])(?=\w*\d)\w{4,}\b", question)
    query = text(db, tree).lower()
    for code in codes:
        low = code.lower()
        if low in names or low in query or re.fullmatch(r"\d+[a-z]{1,2}|(usd?|eur|gbp|pln)\d+", low):
            continue
        amount = re.fullmatch(r"(\d+)[a-z]+", low)
        if amount and re.search(rf"(?<!\d){amount[1]}(?!\d)", query) or low in re.sub(r"(?<=\w)[ -](?=\w)", "", query):
            continue
        if not any(low in part for part in re.findall(r"\w+", query)):
            return f"The question mentions {code}, but the query does not use it."


def check_extra_join(db, tree, result, question):
    if not question or not isinstance(tree, exp.Select) or not tree.args.get("joins"):
        return None
    asked = words(question)
    if tree.args.get("group") and any(isinstance(c.this, exp.Star) for c in tree.find_all(exp.Count)):
        return None
    for place, join in enumerate(tree.args["joins"]):
        t, on = join.this, join.args.get("on")
        if not isinstance(t, exp.Table) or on is None or join.side or on.find(exp.Literal):
            continue
        if any(w == a or stem(w) == stem(a) or not english(question) and same_start(a, w) for w in words(t.name) for a in asked):
            continue
        rest = tree.copy()
        rest.args["joins"].pop(place)
        own = {c.name.lower() for c in db.columns if c.table.lower() == t.name.lower()}
        if any(c.table.lower() == t.alias_or_name.lower() or not c.table and c.name.lower() in own for c in rest.find_all(exp.Column)):
            continue
        kept = tree.copy()
        kept.args["joins"][place].set("side", "LEFT")
        kept.args["joins"][place].set("kind", None)
        if changed(db, kept, result):
            return f"{t.name} is joined but not used, and the join drops rows that have no match there."


def check_same_row(db, tree, result):
    if ordered(tree) and 1 < len(result.rows) <= 100 and len(set(result.rows)) < len(result.rows):
        return "The list has the same row more than once, so LIMIT returned fewer different results than it seems."


def check_and_or(db, tree, result):
    where = tree.args.get("where")
    for either in where.find_all(exp.Or) if where else []:
        both, last = either.left, either.right
        if not isinstance(both, exp.And):
            continue
        near, far = both.right.find(exp.Column), last.find(exp.Column)
        if near is None or far is None or near.name.lower() != far.name.lower():
            continue
        new = tree.copy()
        same = next(o for o in new.args["where"].find_all(exp.Or) if o == either)
        same.replace(exp.And(this=both.left.copy(), expression=exp.Paren(this=exp.Or(this=both.right.copy(), expression=last.copy()))))
        if changed(db, new, result):
            return f"AND and OR are mixed without brackets, so the other filters do not apply to {last.sql(dialect=db.dialect)}."


def bare(name):
    for sign in ("' '", "'.'", "'-'", "','", "'\"'"):
        name = f"replace({name}, {sign}, '')"
    return f"lower({name})"


def closest(db, name, place, value):
    rows = db.run(f"SELECT DISTINCT {name} FROM {place} WHERE length({name}) BETWEEN 3 AND 60 LIMIT 3000").rows
    known = {plain(str(r[0])).lower(): str(r[0]) for r in rows}
    return [known[k] for k in difflib.get_close_matches(plain(value).lower(), known, 2, 0.85)] if len(value) > 3 and not re.search(r"\d", value) else []


def value_home(db, asked, value, written):
    if len(value) < 3:
        return ""
    texts = [c for c in db.columns if c.table == asked.table and c.name != asked.name and re.search("char|text|clob|string", c.type or "text", re.I)]
    end = time.monotonic() + 2
    for sign in (f"= {bare(written)}", f"LIKE '%' || {bare(written)} || '%'"):
        for c in texts[:30]:
            if time.monotonic() > end:
                return ""
            if db.run(f"SELECT 1 FROM {quote(c.table)} WHERE {bare(quote(c.name))} {sign} LIMIT 1").rows:
                return c.name
    return ""


def check_not_a_date(db, tree, result):
    if db.dialect != "sqlite":
        return None
    tables = {t.alias_or_name.lower(): t.name.lower() for t in tree.find_all(exp.Table)}
    for call in tree.find_all(exp.Func):
        written = call.sql(dialect="sqlite")
        if isinstance(call, exp.Connector) or not re.match(r"(strftime|date|datetime|julianday)\(", written, re.I):
            continue
        column = next(call.find_all(exp.Column), None)
        if column is None or re.search(r"unixepoch|auto|julianday'|substr|replace|\|\|", written, re.I):
            continue
        near = {tables.get(column.table.lower())} if column.table else set(tables.values())
        homes = [c for c in db.columns if c.table.lower() in near and c.name.lower() == column.name.lower()]
        if len(homes) != 1:
            continue
        name, place = quote(homes[0].name), quote(homes[0].table)
        got = db.run(f"SELECT {name} FROM {place} WHERE typeof({name}) = 'text' AND trim({name}) != '' LIMIT 3")
        dates = db.run(f"SELECT 1 FROM {place} WHERE date({name}) IS NOT NULL AND ({name} LIKE '%-%-%' OR {name} LIKE '%:%' OR typeof({name}) != 'text') LIMIT 1")
        if got.rows and dates.ok and not dates.rows:
            there = ", ".join(repr(str(r[0])[:30]) for r in got.rows)
            return f"{homes[0].name} is not written as a full date, so date functions do not work on it. It holds text like {there}."


def check_itself(db, tree, result):
    if not isinstance(tree, exp.Select) or tree.args.get("group") or not tree.args.get("where"):
        return None
    source = tree.args.get("from_") or tree.args.get("from")
    for test in tree.args["where"].find_all(exp.EQ):
        column, inner = test.this, test.expression.this if isinstance(test.expression, exp.Subquery) else None
        if test.find_ancestor(exp.Select) is not tree or not isinstance(column, exp.Column) or not isinstance(inner, exp.Select):
            continue
        start, named = inner.args.get("from_") or inner.args.get("from"), inner.args.get("where")
        named = named.this if named else None
        if not start or not source or start.this.name.lower() != source.this.name.lower() or not isinstance(named, exp.EQ):
            continue
        key, value = named.this, named.expression
        if not isinstance(key, exp.Column) or not isinstance(value, exp.Literal) or not value.is_string or key.name.lower() == column.name.lower():
            continue
        outer = exp.column(key.this.copy(), table=source.this.alias_or_name)
        if any(c.name.lower() == key.name.lower() and c.find_ancestor(exp.Select) is tree for c in tree.args["where"].find_all(exp.Column)):
            continue
        new = tree.copy().where(exp.NEQ(this=outer, expression=value.copy()))
        if changed(db, new, result):
            return f"{value.this} is counted in its own answer. Leave that row out if the question means the others."


def lost_values(db, tree):
    tables = {t.alias_or_name.lower(): t.name.lower() for t in tree.find_all(exp.Table)}
    for test in tree.find_all(exp.EQ, exp.NEQ, exp.In):
        column, given = test.this, test.expressions if isinstance(test, exp.In) else [test.expression]
        given = [v for v in given if isinstance(v, exp.Literal) and v.is_string and v.this.strip()]
        if not isinstance(column, exp.Column) or not given:
            continue
        near = {tables.get(column.table.lower())} if column.table else set(tables.values())
        homes = [c for c in db.columns if c.table.lower() in near and c.name.lower() == column.name.lower()]
        if len(homes) != 1:
            continue
        name, place = quote(homes[0].name), quote(homes[0].table)
        for value in given[:20]:
            written = value.sql(dialect=db.dialect)
            found = db.run(f"SELECT 1 FROM {place} WHERE {name} = {written} LIMIT 1")
            if not found.ok or found.rows:
                continue
            close = [r[0] for r in db.run(f"SELECT DISTINCT {name} FROM {place} WHERE {bare(name)} = {bare(written)} LIMIT 3").rows if re.search(r"\w", value.this)]
            if not any(str(c) == v.this for c in close for v in given):
                yield value, homes[0], close


def write_like_the_data(db, sql):
    try:
        tree = sqlglot.parse_one(sql, dialect=db.dialect)
        found = [(value, close[0]) for value, _, close in lost_values(db, tree) if len(close) == 1 and isinstance(close[0], str)]
        for value, right in found:
            value.replace(exp.Literal.string(right))
        return tree.sql(dialect=db.dialect) if found else sql
    except (sqlglot.errors.SqlglotError, AttributeError, RecursionError):
        return sql


def check_unknown_value(db, tree, result):
    for value, home, close in lost_values(db, tree):
        name, place = quote(home.name), quote(home.table)
        near_to = [] if close else closest(db, name, place, value.this)
        other = "" if close or near_to else value_home(db, home, value.this, value.sql(dialect=db.dialect))
        if other:
            return f"{home.name} is never {value.this!r} in the data. That value is in {other}."
        start = "It is written" if close else "The closest is" if near_to else "Some values there are"
        some = close or near_to or [r[0] for r in db.run(f"SELECT DISTINCT {name} FROM {place} WHERE {name} IS NOT NULL LIMIT 4").rows]
        if some:
            return f"{home.name} is never {value.this!r} in the data. {start} {', '.join(repr(str(v)[:30]) for v in some)}."


def check_years(db, tree, result, question):
    asked = {int(y) for y in re.findall(r"(?<![\d.,])(1[89]\d\d|20\d\d)(?!\d|[.,]\d)", question)}
    found = [re.match(r"(1[89]\d\d|20\d\d)(?=$|[-/%]|(0[1-9]|1[0-2])$)", str(x.this)) for x in tree.find_all(exp.Literal)]
    used = {int(m[1]) for m in found if m}
    if asked and used and not any(abs(a - b) <= 1 for a in asked for b in used):
        return f"The question asks about {', '.join(map(str, sorted(asked)))}, but the query uses {', '.join(map(str, sorted(used)))}."


MONTHS = "january february march april may june july august september october november december".split()


def check_months(db, tree, result, question):
    asked = {(int(y), MONTHS.index(m.lower()) + 1) for m, y in re.findall(rf"\b({'|'.join(MONTHS)}),? (?:of )?(\d{{4}})\b", question, re.I)}
    found = [re.match(r"(\d{4})-?(0[1-9]|1[0-2])(?=$|-|%)", str(x.this)) for x in tree.find_all(exp.Literal)]
    used = {(int(m[1]), int(m[2])) for m in found if m}
    lost = [f"{MONTHS[m - 1].title()} {y}" for y, m in sorted(asked) if not any(abs((y - a) * 12 + m - b) <= 1 for a, b in used)]
    if used and lost and len(asked) <= 2:
        return f"The question asks about {' and '.join(lost)}, but the query uses {', '.join(f'{MONTHS[m - 1].title()} {y}' for y, m in sorted(used))}."


def check_no_such_column(db, tree, result):
    if db.dialect != "sqlite":
        return None
    known = {c.name.lower() for c in db.columns} | {x.alias.lower() for x in tree.find_all(exp.Alias)} | {db.row_id, "oid", "_rowid_"}
    known |= {i.name.lower() for a in tree.find_all(exp.TableAlias) for i in a.args.get("columns") or []}
    if any(not isinstance(t.this, exp.Identifier) for t in tree.find_all(exp.Table)):
        return None
    for column in tree.find_all(exp.Column):
        value = isinstance(column.parent, (exp.EQ, exp.NEQ, exp.In, exp.Like, *SIZE)) and column.parent.this is not column
        if not column.table and isinstance(column.this, exp.Identifier) and column.this.quoted and column.name.lower() not in known and not value:
            return f"There is no column called {column.name}, so SQLite uses it as plain text."
    near = {t.name.lower() for t in tree.find_all(exp.Table)}
    names = {c.name.lower() for c in db.columns if c.table.lower() in near}
    for word in tree.find_all(exp.Literal):
        place = word.parent
        if not word.is_string and word.this in names and (place is tree or isinstance(place, (exp.AggFunc, exp.Alias))):
            return f"{word.this} is used as a number here and not as the column {word.this}. The column needs quotes."
        if word.is_string and word.this.lower() in names and (isinstance(place, (exp.Func, exp.Ordered)) or place is tree) and not isinstance(place, (exp.Case, exp.If)):
            return f"{word.this!r} is in single quotes, so it is a word and not the column {word.this}."


def check_no_comparison(db, tree, result):
    todo = [w.this for w in tree.find_all(exp.Where)]
    while todo:
        part = todo.pop()
        if isinstance(part, (exp.And, exp.Or)):
            todo += [part.this, part.expression]
        elif isinstance(part, (exp.Paren, exp.Not)):
            todo.append(part.this)
        elif isinstance(part, exp.Column):
            homes = [(quote(c.name), quote(c.table)) for c in db.columns if c.name.lower() == part.name.lower()]
            if homes and all(len(db.run(f"SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL LIMIT 3").rows) > 2 for c, t in homes):
                return f"WHERE uses {part.name} alone and does not compare it with anything."


NUMBER = re.compile(r"-?\d+(\.\d+)?")


def text_values(db, tree, column):
    used = {t.alias_or_name.lower(): t.name.lower() for t in tree.find_all(exp.Table)}
    near = {used.get(column.table.lower())} if column.table else set(used.values())
    homes = [c for c in db.columns if c.name.lower() == column.name.lower() and c.table.lower() in near]
    if len(homes) != 1 or not re.search("char|text|clob|string|^$", homes[0].type or "", re.I):
        return ()
    name = quote(homes[0].name)
    found = [r[0] for r in db.run(f"SELECT DISTINCT {name} FROM {quote(homes[0].table)} WHERE {name} IS NOT NULL LIMIT 2000").rows]
    return sorted(found) if all(isinstance(v, str) for v in found) else ()


def numbers_as_text(db, tree, column):
    found = text_values(db, tree, column)
    if not all(NUMBER.fullmatch(v) for v in found):
        return ()
    return next(((a, b) for a, b in zip(found, found[1:]) if float(a) > float(b)), ())


def check_text_numbers(db, tree, result):
    new, wrong = tree.copy(), None
    for column in list(new.find_all(exp.Column)):
        place = column.parent
        compared = isinstance(place, SIZE) and any(isinstance(x, exp.Literal) for x in place.iter_expressions())
        if not compared and not isinstance(place, (exp.Max, exp.Min, exp.Ordered)):
            continue
        pair = numbers_as_text(db, tree, column)
        if pair:
            wrong = wrong or (column.name, *pair)
            column.replace(exp.cast(column.copy(), "DOUBLE"))
            for x in list(place.iter_expressions()) if compared else []:
                if isinstance(x, exp.Literal) and NUMBER.fullmatch(x.this):
                    x.replace(exp.Literal.number(x.this))
    if not wrong:
        return None
    read = db.run(text(db, new))
    rows = [sorted(str([float(v) if NUMBER.fullmatch(str(v)) else v for v in row]) for row in r.rows) for r in (result, read)]
    if read.ok and rows[0] != rows[1]:
        return f"{wrong[0]} holds numbers saved as text, so {wrong[2]} counts as bigger than {wrong[1]}. Read as numbers, the answer is different."


WITH_UNIT = re.compile(r"[$€£]?(\d[\d,]*(?:\.\d+)?) ?[A-Za-z%(°²³/$€£][^:]*")


def size(found):
    return float(found[1].replace(",", ""))


def check_late_limit(db, tree, result):
    limit = tree.args.get("limit")
    if not isinstance(tree, exp.Select) or not limit or tree.args.get("group") or not tree.expressions:
        return None
    totals = [x.find(exp.AggFunc) for x in tree.expressions]
    if not all(totals) or any(t.find_ancestor(exp.Window) or t.find_ancestor(exp.Select) is not tree for t in totals):
        return None
    order = tree.args.get("order")
    if isinstance(totals[0], (exp.Max, exp.Min)) and order and order.expressions[0].this == totals[0].this:
        return None
    if limit.expression.sql() != "1" or order:
        return f"LIMIT works after {totals[0].key.upper()}, so all rows are counted in and not only the first {limit.expression.sql()}."


def check_text_dates(db, tree, result):
    for column in tree.find_all(exp.Column):
        place = column.parent
        if isinstance(place, exp.Ordered) and not (place.parent.parent and place.parent.parent.args.get("limit")):
            continue
        if not isinstance(place, (exp.Max, exp.Min, exp.Ordered, *SIZE)):
            continue
        found = text_values(db, tree, column)
        sizes = {v: m for v in found for m in [WITH_UNIT.fullmatch(v)] if m}
        if found and len(sizes) == len(found):
            pair = next(((a, b) for a, b in zip(found, found[1:]) if size(sizes[a]) > size(sizes[b])), None)
            if pair:
                return f"{column.name} holds numbers with words like {pair[0][:40]!r}, so they are compared letter by letter and {pair[1][:40]!r} counts as bigger."
        dates = read_dates(found) if found else None
        if dates and dates[0]:
            pair = next(((a, b) for a, b in zip(found, found[1:]) if dates[0].get(a, "") > dates[0].get(b, "")), None)
            if pair:
                return f"{column.name} holds dates as text like {pair[0]}, so they are compared letter by letter and {pair[1]} counts as later than {pair[0]}."


SMALL = "one two three four five six seven eight nine ten eleven twelve".split()


def check_own_limit(db, tree, result, question):
    limit = tree.args.get("limit")
    if not limit or tree.args.get("offset") or not isinstance(limit.expression, exp.Literal) or not limit.expression.is_int:
        return None
    n = int(limit.expression.this)
    said = re.findall(r"\d+|[a-z]+", question.lower())
    if not english(question):
        return None
    if n > 1 and len(result.rows) == n and str(n) not in said and not (n <= 12 and SMALL[n - 1] in said):
        return f"The query keeps only {n} rows, but the question does not say {n}."


def check_one_number(db, tree, result, question):
    if not isinstance(tree, exp.Select) or len(tree.expressions) != 1 or len(result.rows) < 2 or not tree.args.get("group"):
        return None
    if isinstance(tree.expressions[0].unalias(), exp.Count) and re.match(r"\s*(how many|what is the (total )?number|count)\b", question, re.I) \
            and not re.search(r"\b(each|every|per|respectively|by)\b", question, re.I):
        return f"The question asks for one number, but the query returns {len(result.rows)} rows."


WANTS_ORDER = re.compile(r"\b(ascending|descending|alphabetic(al)?|lexicographic(al)?|chronological|increasing|decreasing|reverse|numerical)(ly)?\b[\w ]{0,20}\border\b"
                         r"|\b((a|de)scending(ly)?|alphabetically|chronologically|sorted|in order of)\b|\bsort (the|them|it|by|all|results?)\b"
                         r"|\border (them|the (results?|list|rows|names?)|results?)\b.{0,40}\bby\b|\brank(ed)? (them |the \w+ )?by\b"
                         r"|\bfrom (the )?(highest|lowest|most|least|oldest|youngest|newest|earliest|latest|largest|smallest|biggest)( \w+)? to\b", re.I)


def wants_order(question, db):
    if WANTS_ORDER.search(question):
        return True
    has_orders = any("order" in name.lower() for c in db.columns for name in (c.table, c.name))
    return not has_orders and bool(re.search(r"\border(ed)? by\b|\b(in the|by) order of\b", question, re.I))


def check_not_sorted(db, tree, result, question):
    if len(result.rows) > 1 and wants_order(question, db) and not tree.args.get("order") and len(set(result.rows)) > 1:
        return "The question asks for an order, but the query does not sort the rows."


CHECKS = {"empty": check_empty, "mentioned": check_mentioned, "years": check_years, "months": check_months, "no_such_column": check_no_such_column,
          "late_limit": check_late_limit, "own_limit": check_own_limit, "one_number": check_one_number, "not_sorted": check_not_sorted,
          "same_row": check_same_row, "unknown": check_unknown_value, "no_comparison": check_no_comparison, "not_a_date": check_not_a_date,
          "text_numbers": check_text_numbers, "text_dates": check_text_dates, "dates": check_dates, "division": check_division,
          "and_or": check_and_or, "itself": check_itself, "nulls": check_nulls, "extra_join": check_extra_join, "counted": check_counted,
          "repeats": check_repeats, "tie": check_tie}
CHECK_SECONDS = 6
NEED_QUESTION = {"not_sorted", "own_limit", "one_number", "years", "months", "repeats", "counted", "mentioned", "extra_join"}


def run_checks(db, sql, result, question="", unfinished=None):
    if not result.ok:
        return {}
    unfinished = [] if unfinished is None else unfinished
    try:
        tree = sqlglot.parse_one(sql, dialect=db.dialect)
    except (sqlglot.errors.SqlglotError, RecursionError):
        tree = None
    found, start, db, stopped = {}, time.monotonic(), copy.copy(db), []
    ask = db.run

    def run(query):
        got = ask(query)
        if got.error.startswith("stopped after"):
            stopped.append(query)
        return got

    db.run = run
    for name, check in CHECKS.items():
        db.seconds = max(1, min(2, round(CHECK_SECONDS - (time.monotonic() - start))))
        if time.monotonic() - start > CHECK_SECONDS or tree is None and name != "empty":
            unfinished.append(name)
            continue
        stopped.clear()
        try:
            note = check(db, tree, result, question) if name in NEED_QUESTION else check(db, tree, result)
        except (sqlglot.errors.SqlglotError, AttributeError, LookupError, TypeError, ValueError, ArithmeticError, RecursionError):
            note = None
            unfinished.append(name)
        if stopped and not note:
            unfinished.append(name)
        if note:
            found[name] = note
    return found
