import re
from dataclasses import dataclass
from pathlib import Path

import yaml

MAX_FILE, MAX_NOTES, MAX_KEYS = 2_000_000, 20_000, 10_000


class Loader(yaml.SafeLoader):
    def flatten_mapping(self, node):
        super().flatten_mapping(node)
        if len(node.value) > MAX_KEYS:
            raise yaml.YAMLError("too many keys")


@dataclass
class Note:
    text: str
    source: str
    table: str = ""
    column: str = ""


def flat(text):
    return " ".join(str(text)[:4000].split()) if isinstance(text, (str, int, float)) else ""


def from_yaml(path):
    data = yaml.load(path.read_text(encoding="utf-8", errors="replace"), Loader=Loader)
    if not isinstance(data, dict):
        return []
    out = []
    models = [m for m in data.get("models") or [] if isinstance(m, dict)]
    for source in data.get("sources") or []:
        if isinstance(source, dict):
            models += [t for t in source.get("tables") or [] if isinstance(t, dict)]
    for m in models:
        name = flat(m.get("name"))
        if m.get("description"):
            out.append(Note(flat(m["description"]), f"{path.name}: {name}", name))
        for c in m.get("columns") or []:
            if isinstance(c, dict) and c.get("description"):
                column = flat(c.get("name"))
                out.append(Note(flat(c["description"]), f"{path.name}: {name}.{column}", name, column))
                if len(out) >= MAX_NOTES:
                    return out
    return out


def from_text(path):
    out, start, block = [], 1, []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for number, line in enumerate([*lines, ""], 1):
        if line.strip() and not re.match(r"\s*(#|[-*] )", line):
            if not block:
                start = number
            block.append(line)
            continue
        if block:
            out.append(Note(flat(" ".join(block))[:600], f"{path.name}, line {start}"))
            block = []
        if re.match(r"\s*[-*] ", line):
            start, block = number, [re.sub(r"^\s*[-*] ", "", line)]
    return out


def read_notes(folder):
    if not folder:
        return []
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"no notes folder at {folder}")
    out = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.stat().st_size > MAX_FILE or any(p.startswith(".") for p in path.relative_to(folder).parts):
            continue
        if path.suffix.lower() in (".yml", ".yaml"):
            try:
                out += from_yaml(path)
            except (yaml.YAMLError, ValueError, RecursionError):
                continue
        elif path.suffix.lower() in (".md", ".txt"):
            out += from_text(path)
    return out
