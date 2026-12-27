import re
import zipfile
from datetime import datetime

import pytest
from openpyxl import Workbook

from second_look.database import open_database


def book(tmp_path, **sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        sheet = wb.create_sheet(name)
        for row in rows:
            sheet.append(row)
    path = tmp_path / "shop.xlsx"
    wb.save(path)
    return open_database(path)


def test_every_sheet_is_a_table(tmp_path):
    db = book(tmp_path, Orders=[["id", "total"], [1, 10.5], [2, 20]], Customers=[["name"], ["Ada"]], Empty=[])
    assert {(c.table, c.name, c.type) for c in db.columns} == {("orders", "id", "INTEGER"), ("orders", "total", "REAL"), ("customers", "name", "TEXT")}
    assert db.run("SELECT sum(total) FROM orders").rows == [(30.5,)]


def test_dates_and_booleans(tmp_path):
    db = book(tmp_path, A=[["day", "paid"], [datetime(2026, 5, 2), True], [datetime(2026, 6, 1, 9, 30), False]])
    assert db.run("SELECT day, paid FROM a").rows == [("2026-05-02", 1), ("2026-06-01 09:30:00", 0)]
    assert db.run("SELECT count(*) FROM a WHERE strftime('%m', day) = '05'").rows == [(1,)]


def test_title_above_the_header_and_total_below(tmp_path):
    db = book(tmp_path, Sales=[["Sales 2026"], [], [None, "city", "amount"], [None, "Gdynia", 10], [None, "Sopot", 20], [None, "Total", 30]])
    assert [c.name for c in db.columns] == ["city", "amount"]
    assert db.run("SELECT sum(amount) FROM sales").rows == [(30,)]
    assert db.changes == ["sales: 1 line above the header left out, the total row at the bottom left out"]


def test_a_product_called_total_stays(tmp_path):
    db = book(tmp_path, A=[["product", "n"], ["Total Cleaner", 1], ["Soap", 2], ["Total Cleaner", 3]])
    assert db.run("SELECT sum(n) FROM a").rows == [(6,)] and not db.changes


def test_formulas_without_a_result_are_reported(tmp_path):
    db = book(tmp_path, A=[["a", "b"], [1, "=A2*2"], [2, "=A3*2"]])
    assert "2 formulas have no saved result" in db.changes[0]


def test_text_numbers_and_errors(tmp_path):
    db = book(tmp_path, A=[["x", "y"], ["1,200", "#DIV/0!"], ["N/A", 4]])
    assert db.run("SELECT sum(x), sum(y) FROM a").rows == [(1200, 4)]


def test_not_an_excel_file(tmp_path):
    path = tmp_path / "x.xlsx"
    path.write_text("hello")
    with pytest.raises(ValueError):
        open_database(path)


def test_real_numbers_next_to_a_missing_one(tmp_path):
    db = book(tmp_path, A=[["x", "y"], ["a", 9], ["b", "N/A"], ["c", 100], ["d", "-"]])
    assert db.columns[1].type == "INTEGER"
    assert db.run("SELECT x FROM a WHERE y IS NOT NULL ORDER BY y DESC LIMIT 1").rows == [("c",)]
    assert db.changes == ["a.y: words like N/A are empty"]


def test_a_remark_inside_a_number_column_is_reported(tmp_path):
    db = book(tmp_path, A=[["x"], *[[n] for n in range(20)], ["see note 3"]])
    assert db.columns[0].type == "TEXT" and "kept as text because of values like 'see note 3'" in db.changes[0]


def rewrite(path, name, change):
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n).decode() for n in z.namelist()}
    parts[name] = change(parts[name])
    with zipfile.ZipFile(path, "w") as z:
        for n, text in parts.items():
            z.writestr(n, text)


def small_book(path, rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)


def test_wrong_size_written_in_the_file(tmp_path):
    small_book(tmp_path / "t.xlsx", [["city", "n"], ["Gdynia", 1], ["Sopot", 2]])
    rewrite(tmp_path / "t.xlsx", "xl/worksheets/sheet1.xml", lambda x: re.sub(r'<dimension ref="[^"]*"', '<dimension ref="A1"', x))
    db = open_database(tmp_path / "t.xlsx")
    assert db.run("SELECT * FROM sheet").rows == [("Gdynia", 1), ("Sopot", 2)]


def test_only_formulas_without_results(tmp_path):
    small_book(tmp_path / "t.xlsx", [["=1+1", "=2+2"]])
    with pytest.raises(ValueError, match="saved result"):
        open_database(tmp_path / "t.xlsx")


def test_damaged_file_gets_a_clear_message(tmp_path):
    small_book(tmp_path / "t.xlsx", [["a"], [1]])
    rewrite(tmp_path / "t.xlsx", "xl/styles.xml", lambda x: x[: len(x) // 2])
    with pytest.raises(ValueError, match="damaged"):
        open_database(tmp_path / "t.xlsx")
