import re
import logging

import sqlglot
from sqlglot import exp

from .search import STOP

logging.getLogger("sqlglot").setLevel(logging.ERROR)
FLIP = {exp.GT: exp.LT, exp.LT: exp.GT, exp.GTE: exp.LTE, exp.LTE: exp.GTE}
NUMBER = re.compile(r"-?[\d.,]+")
TESTS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike, exp.In, exp.Between, exp.Is)


def names(tree):
    return {t.alias_or_name.lower(): t.name for t in tree.find_all(exp.Table)}


def plain(node, aliases, homes, dialect):
    node = node.copy()
    for col in list(node.find_all(exp.Column)):
        name = col.name.lower()
        table = aliases.get(col.table.lower()) if col.table else None
        if not table:
            near = [t for t in set(aliases.values()) if name in homes.get(t.lower(), ())]
            table = near[0] if len(near) == 1 else col.table
        new = exp.column(name, table=table.lower() or None)
        if col is node:
            node = new
        else:
            col.replace(new)
    return node.sql(dialect=dialect)


def conditions(tree, show):
    found = {}
    places = [w.this for w in tree.find_all(exp.Where, exp.Having)] + [j.args["on"] for j in tree.find_all(exp.Join) if j.args.get("on")]
    for place in places:
        for part in place.flatten() if isinstance(place, exp.And) else [place]:
            part = part.unnest()
            if part.find(exp.Select) or isinstance(part, exp.EQ) and isinstance(part.left, exp.Column) and isinstance(part.right, exp.Column):
                continue
            if type(part) in FLIP and (part.left.is_string or part.left.is_number):
                part = FLIP[type(part)](this=part.right.copy(), expression=part.left.copy())
            key = show(part.this) if isinstance(part, TESTS) else show(part)
            found.setdefault(key, set()).add(show(part))
    return found


def simple(total, show):
    case = total.this
    if isinstance(total, (exp.Count, exp.Sum)) and isinstance(case, exp.Case) and not case.this and len(case.args["ifs"]) == 1:
        when, rest = case.args["ifs"][0], case.args.get("default")
        counts = when.args["true"].sql() == "1" and (rest is None or rest.sql() in ("0", "NULL"))
        if counts and (isinstance(total, exp.Sum) or rest is None or rest.sql() == "NULL"):
            return f"the number of rows where {show(when.this)}"
    return show(total)


def facts(sql, db):
    tree = sqlglot.parse_one(sql, dialect=db.dialect)
    homes = {}
    for c in db.columns:
        homes.setdefault(c.table.lower(), set()).add(c.name.lower())
    aliases = names(tree)
    show = lambda node: plain(node, aliases, homes, db.dialect)
    top = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    limit = top.args.get("limit")
    named = {x.alias.lower(): x.unalias() for x in top.expressions if x.alias}
    order = [o.copy() for o in (top.args["order"].expressions if top.args.get("order") else [])]
    for o in order:
        if isinstance(o.this, exp.Column) and not o.this.table and o.this.name.lower() in named:
            o.this.replace(named[o.this.name.lower()].copy())
    return {
        "tables": {t.lower() for t in aliases.values() if t.lower() in homes},
        "sums": {simple(a, show) for a in tree.find_all(exp.AggFunc)},
        "tests": conditions(tree, show),
        "shown": {show(x.unalias()) for x in top.expressions if not x.find(exp.AggFunc)},
        "joins": {" = ".join(sorted((show(e.left), show(e.right)))) for e in tree.find_all(exp.EQ)
                  if isinstance(e.left, exp.Column) and isinstance(e.right, exp.Column)},
        "groups": {show(g) for g in (top.args["group"].expressions if top.args.get("group") else [])},
        "order": [show(o) for o in order],
        "limit": limit.expression.sql() if limit and limit.expression else "",
        "distinct": bool(top.args.get("distinct")),
    }


def order_of(sql, db):
    try:
        return facts(sql, db)["order"]
    except (sqlglot.errors.SqlglotError, AttributeError, TypeError, RecursionError):
        return []


def short(part):
    return part if len(part) <= 160 else part[:150] + " ..."


def say(verb, mine, theirs):
    mine, theirs = " and ".join(short(p) for p in sorted(mine)), " and ".join(short(p) for p in sorted(theirs))
    if mine and theirs:
        return [f"Your query {verb} {mine}, the other {verb} {theirs}."]
    if mine or theirs:
        return [f"Only {'your' if mine else 'the other'} query {verb} {mine or theirs}."]
    return []


def differences(yours, other, db, limit=4):
    try:
        a, b = facts(yours, db), facts(other, db)
    except (sqlglot.errors.SqlglotError, AttributeError, TypeError, RecursionError):
        return []
    left, right = [{t for tests in x["tests"].values() for t in tests} for x in (a, b)]
    out = say("calculates", a["sums"] - b["sums"], b["sums"] - a["sums"])
    out += say("filters on", left - right, right - left)
    out += say("shows", a["shown"] - b["shown"], b["shown"] - a["shown"])
    out += say("reads from", a["tables"] - b["tables"], b["tables"] - a["tables"])
    if a["tables"] == b["tables"]:
        out += say("joins on", a["joins"] - b["joins"], b["joins"] - a["joins"])
    out += say("groups by", a["groups"] - b["groups"], b["groups"] - a["groups"])
    if a["limit"] != b["limit"]:
        out.append(f"Your query keeps {a['limit'] or 'all'} rows, the other keeps {b['limit'] or 'all'}.")
    elif a["limit"] and a["order"] != b["order"]:
        out += say("sorts by", {", ".join(a["order"]) or "nothing"}, {", ".join(b["order"]) or "nothing"})
    if a["distinct"] != b["distinct"]:
        out.append(f"Only {'your' if a['distinct'] else 'the other'} query removes repeated rows.")
    return out[:limit]


def hide_values(text, known, names=(), seen=()):
    def keep(value):
        value = value.strip("%").lower()
        return not value or value in names or re.search(rf"(?<!\w){re.escape(value)}(?!\w)", known.lower())

    text = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", lambda m: m[0] if keep(m[0][1:-1]) else f"{m[0][0]}hidden{m[0][0]}", text or "")
    parts = {w for v in seen for w in re.findall(r"[^\W\d_]{3,}", v) if w[0].isupper() and w.lower() not in STOP}
    hide = sorted((v for v in {*seen, *parts} if len(v) > 1 and not NUMBER.fullmatch(v) and not keep(v)), key=len, reverse=True)
    if hide:
        text = re.sub(rf"(?<!\w)(?:{'|'.join(map(re.escape, hide))})(?!\w)", "hidden", text, flags=re.I)
    return re.sub(r"(?<![\w.])-?\d[\d.,]*\d(?!\w)|(?<![\w.])-?\d(?![\w])", lambda m: m[0] if re.search(rf"(?<![\d.]){re.escape(m[0])}(?![\d])", known) else "hidden", text)
