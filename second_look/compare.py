import re
from collections import Counter


def tidy(value):
    if isinstance(value, str) and re.fullmatch(r"-?(0|[1-9]\d{0,14})(\.\d+)?", value):
        value = float(value)
    if isinstance(value, (int, float)):
        value = float(f"{value:.12g}")
        return round(value, 2) if abs(value) >= 1 else float(f"{value:.3g}")
    return value


def table(result):
    return [tuple(tidy(v) for v in row) for row in result.rows]


def match_columns(small, big):
    a, b = set(small), set(big)
    width, other = len(small[0]), len(big[0])
    left = [{r[i] for r in a} for i in range(width)]
    right = [{r[i] for r in b} for i in range(other)]
    options = [[j for j in range(other) if right[j] == col] for col in left]
    tries = 0

    def search(done):
        nonlocal tries
        if len(done) == width:
            tries += 1
            return {tuple(r[j] for j in done) for r in b} == a and done
        for j in options[len(done)]:
            found = tries < 500 and j not in done and search(done + [j])
            if found:
                return found
        return []

    return search([])


def compare(first, second):
    if not first.ok or not second.ok:
        return "error"
    a, b = table(first), table(second)
    if Counter(a) == Counter(b):
        return "same"
    if not a or not b:
        return "different"
    if set(a) == set(b):
        return "repeats"
    small, big = (a, b) if len(a[0]) <= len(b[0]) else (b, a)
    return "same" if match_columns(small, big) else "different"


def same_order(first, second):
    a, b = table(first), table(second)
    small, big = (a, b) if not a or not b or len(a[0]) <= len(b[0]) else (b, a)
    if not small or len(small) != len(big):
        return True
    places = range(len(small[0])) if len(small[0]) == len(big[0]) and Counter(small) == Counter(big) else match_columns(small, big)
    return small == [tuple(row[i] for i in places) for row in big]
