import re
import sqlite3
import zipfile
from datetime import date, datetime, time
from itertools import zip_longest

from openpyxl import load_workbook

from .table_file import fill_table, split_header, table_name

MAX_OPENED = 1_500_000_000
DAMAGED = "this Excel file is damaged or uses something that can not be read, save it again as .xlsx or .csv"


def plain(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat(" ", "seconds")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if value is None or isinstance(value, (int, float)):
        return value
    value = str(value).strip()
    return None if not value or re.fullmatch(r"#(DIV/0|REF|VALUE|NAME|NUM|NULL)[!?]", value) else value


def read_sheet(values, formulas):
    rows, unsaved = [], 0
    for row, written in zip_longest(values, formulas, fillvalue=()):
        unsaved += sum(v is None and isinstance(f, str) and f.startswith("=") for v, f in zip(row, written))
        row = [plain(v) for v in row]
        while row and row[-1] is None:
            row.pop()
        if row:
            rows.append(row)
    return rows, unsaved


def open_sheets(source):
    book = load_workbook(source, read_only=True, data_only=True)
    written = load_workbook(source, read_only=True)
    try:
        for sheet in book.worksheets:
            sheet.reset_dimensions()
            written[sheet.title].reset_dimensions()
            yield sheet.title, *read_sheet(sheet.iter_rows(values_only=True), written[sheet.title].iter_rows(values_only=True))
    finally:
        book.close()
        written.close()


def safely(sheets):
    while True:
        try:
            yield next(sheets)
        except StopIteration:
            return
        except (KeyError, TypeError, AttributeError, IndexError, SyntaxError, ValueError, OSError) as e:
            raise ValueError(DAMAGED) from e


def excel_to_sqlite(source, target):
    with zipfile.ZipFile(source) as z:
        if sum(f.file_size for f in z.infolist()) > MAX_OPENED:
            raise ValueError("this Excel file is too large")
    con, about, used, waiting, sheets = sqlite3.connect(target), {}, set(), 0, open_sheets(source)
    try:
        for title, rows, unsaved in safely(sheets):
            if not rows:
                waiting += unsaved
                continue
            header, body, notes = split_header(rows)
            table, n = table_name(title), 2
            while table in used:
                table, n = f"{table_name(title)}_{n}", n + 1
            used.add(table)
            if unsaved:
                notes.append(f"{unsaved} formulas have no saved result, open the file in Excel and save it once")
            about.update(fill_table(con, table, header, body))
            if notes:
                about[table] = ", ".join(notes)
        con.commit()
    finally:
        con.close()
        sheets.close()
    if not used and waiting:
        raise ValueError("the formulas in this file have no saved result, open it in Excel and save it once")
    if not used:
        raise ValueError("the file is empty")
    return about
