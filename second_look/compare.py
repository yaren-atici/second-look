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
            return {tuple(r[j] for j in done) for r in b} == a
        for j in options[len(done)]:
            if j not in done and tries < 500 and search(done + [j]):
                return True
        return False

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
