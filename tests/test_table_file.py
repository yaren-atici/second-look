import pytest

from second_look.database import open_database
from second_look.table_file import csv_to_sqlite


def write(tmp_path, text, name="sales.csv", encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return open_database(path)


def test_types(tmp_path):
    db = write(tmp_path, "id,price,code,note\n1,2.50,007,\n2,3,012,ok\n")
    assert [c.type for c in db.columns] == ["INTEGER", "REAL", "TEXT", "TEXT"]
    assert db.run("SELECT sum(price), min(code), count(note) FROM sales").rows == [(5.5, "007", 1)]


def test_semicolons_quotes_and_line_breaks(tmp_path):
    db = write(tmp_path, 'name;text\nAda;"one; two\nthree"\n')
    assert db.run("SELECT text FROM sales").rows == [("one; two\nthree",)]


def test_polish_file_from_excel(tmp_path):
    db = write(tmp_path, "miasto;ilość\nGdańsk;3\n", encoding="cp1250")
    assert db.run('SELECT miasto, "ilość" FROM sales').rows == [("Gdańsk", 3)]


def test_repeated_and_missing_names(tmp_path):
    db = write(tmp_path, "a,A,,a\n1,2,3,4\n5,6\n")
    assert [c.name for c in db.columns] == ["a", "A 2", "column 3", "a 3"]
    assert len(db.run("SELECT * FROM sales").rows) == 2


def test_strange_table_name(tmp_path):
    db = write(tmp_path, "a\n1\n", name="x'); DROP TABLE y; --.csv")
    assert db.columns[0].table == "x_drop_table_y"
    csv_to_sqlite(tmp_path / "x'); DROP TABLE y; --.csv", tmp_path / "new.db", 'x"); DROP TABLE y; --')
    assert open_database(tmp_path / "new.db").columns[0].table == "x_drop_table_y"


def test_empty_file(tmp_path):
    with pytest.raises(ValueError):
        write(tmp_path, "")


def test_not_a_database(tmp_path):
    path = tmp_path / "x.db"
    path.write_text("hello, this is not a database at all")
    with pytest.raises(ValueError):
        open_database(path)


@pytest.mark.parametrize("values, total", [
    (["6,186", "19,708"], 25894),
    (["$4,000", "$2,800.50"], 6800.5),
    (["12%", "7.5%"], 19.5),
    (["5", "N/A", "-", "7"], 12),
    (["-1.5", "NULL"], -1.5),
])
def test_numbers_written_for_people(tmp_path, values, total):
    db = write(tmp_path, "name\tx\n" + "".join(f"a\t{v}\n" for v in values))
    assert db.run("SELECT sum(x) FROM sales").rows == [(total,)]


def test_decimal_comma_in_a_polish_file(tmp_path):
    db = write(tmp_path, "nazwa;cena\nchleb;3,50\nser;1 200,00\n")
    assert db.run("SELECT sum(cena) FROM sales").rows == [(1203.5,)]


@pytest.mark.parametrize("text", [
    "x;y\na;1,234\nb;5,678\n",
    "x,y\na,007\nb,N/A\n",
    "x,y\na,NA\nb,PL\n",
    "x,y\na,10-12\nb,3\n",
    "x,y\na,10 20\nb,3\n",
])
def test_unclear_values_stay_text(tmp_path, text):
    db = write(tmp_path, text)
    assert db.columns[1].type == "TEXT"


def test_changes_are_written_down(tmp_path):
    db = write(tmp_path, "x,share\na,12%\nb,N/A\n")
    assert db.columns[1].note == "% removed from the numbers, words like N/A are empty"


def test_removed_commas_are_written_down(tmp_path):
    db = write(tmp_path, 'x\ty\na\t6,186\nb\t1,200\n')
    assert db.changes == ["sales.y: commas removed from the numbers"]


def read(tmp_path, text):
    (tmp_path / "t.csv").write_text(text, encoding="utf-8", newline="")
    db = open_database(tmp_path / "t.csv")
    return db.run("SELECT * FROM t").rows, " ".join(db.changes)


@pytest.mark.parametrize("text, rows", [
    ('a,b\n"say \\"hi\\" now",1\n', [('say "hi" now', 1)]),
    ('a,b\n"6\'5\\"",190\n"6\'1\\"",180\n', [("6'5\"", 190), ("6'1\"", 180)]),
    ('a,b\n"C:\\files\\",1\n"C:\\",2\n', [("C:\\files\\", 1), ("C:\\", 2)]),
    ('a,b\n"say ""hi""",1\n', [('say "hi"', 1)]),
    ("a,b\none\u2028two,1\n", [("one\u2028two", 1)]),
])
def test_quotes_and_line_ends(tmp_path, text, rows):
    assert read(tmp_path, text)[0] == rows


@pytest.mark.parametrize("text, rows, change", [
    ("a\n−6\n5\n", [(-6,), (5,)], "minus"),
    ("a\n2006*\n2007\n", [(2006,), (2007,)], "marks"),
    ("a\n10[1]\n20[note]\n", [(10,), (20,)], "marks"),
    ("a\n5\n—\n", [(5,), (None,)], "empty"),
])
def test_numbers_from_web_pages(tmp_path, text, rows, change):
    got, changes = read(tmp_path, text)
    assert got == rows and change in changes


@pytest.mark.parametrize("last, left", [("Total,30", 2), ("Career totals:,30", 2), (",Total", 2), ("Totally new,30", 3), ("30,30", 3)])
def test_total_row_is_left_out(tmp_path, last, left):
    got, changes = read(tmp_path, f"name,n\nx,10\ny,20\n{last}\n")
    assert len(got) == left and ("total row" in changes) == (left == 2)


@pytest.mark.parametrize("text, encoding", [
    ("miasto;sklep\nŁódź;Żabka\nGdańsk;Róża\n", "cp1250"),
    ("město;jméno\nPlzeň;Jiří\nBrno;Šárka\n", "cp1250"),
    ("şehir;isim\nİzmir;Ayşe Yıldız\nMuğla;Çağrı\n", "cp1254"),
    ("ville;nom\nOrléans;Hélène\nNîmes;Façade à côté\n", "cp1252"),
    ("ciudad;nombre\nLogroño;Muñoz\n", "cp1252"),
    ("stadt;name\nKöln;Jürgen Groß\n", "cp1252"),
    ("şehir;isim\nİzmir;Łukasz\n", "utf-16"),
    ("şehir;isim\nİzmir;Łukasz\n", "utf-16-le"),
    ("answer;n\nI don’t know;3\n", "mac_roman"),
])
def test_old_encodings(tmp_path, text, encoding):
    db = write(tmp_path, text, encoding=encoding)
    lines = [tuple(line.split(";")) for line in text.splitlines()]
    assert [c.name for c in db.columns] == list(lines[0])
    assert [tuple(str(v) for v in r) for r in db.run("SELECT * FROM sales").rows] == lines[1:]


@pytest.mark.parametrize("text, names, rows", [
    ("Sales report\n\nname,n\nx,1\ny,2\n", ["name", "n"], 2),
    ("sep=;\nname;n\nx;1,5\n", ["name", "n"], 1),
    ("Report, 2024\nname;n\nx;1,5\ny;2,5\n", ["name", "n"], 2),
    (",,2023,,2024,\ncity,shop,sold,back,sold,back\na,b,1,2,3,4\nc,d,5,6,7,8\n", ["city", "shop", "2023 sold", "2023 back", "2024 sold", "2024 back"], 2),
    ("Source,World Data,,,,\nname,code,y1,y2,y3,y4\na,b,1,2,3,4\nc,d,1,2,3,4\n", ["name", "code", "y1", "y2", "y3", "y4"], 2),
    ("a,b\n1,2,3\n4,5,6\n", ["a", "b", "column 3"], 2),
    ("1,2\n3,4\n", ["1", "2"], 1),
])
def test_lines_above_the_header(tmp_path, text, names, rows):
    db = write(tmp_path, text)
    assert [c.name for c in db.columns] == names
    assert db.run("SELECT count(*) FROM sales").rows == [(rows,)]


@pytest.mark.parametrize("text, message", [("a," * 5000 + "\n" + "1," * 5000, "2000 columns"), ("x\n" + "a" * 10_000_001, "could not be read")])
def test_strange_files_get_a_clear_message(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        write(tmp_path, text)


@pytest.mark.parametrize("values, expected", [
    (["31/12/2024", "01/02/2025"], ["2024-12-31", "2025-02-01"]),
    (["1/16/18", "1/2/18"], ["2018-01-16", "2018-01-02"]),
    (["05.01.2024", "06.02.2024"], ["2024-01-05", "2024-02-06"]),
    (["December 11, 1948", "May 2, 1950"], ["1948-12-11", "1950-05-02"]),
    (["28-May-15", "3-Jun-15"], ["2015-05-28", "2015-06-03"]),
    (["2015-3-1", "2015-10-12"], ["2015-03-01", "2015-10-12"]),
    (["3/20/2014 4:31 PM", "3/21/2014 12:05 AM"], ["2014-03-20 16:31", "2014-03-21 00:05"]),
    (["5/9/82", "5/20/15"], ["1982-05-09", "2015-05-20"]),
    (["31/12/2024", "N/A"], ["2024-12-31", None]),
    (["03/04/2024", "05/06/2024"], ["03/04/2024", "05/06/2024"]),
    (["31/12/2024", "12/31/2024"], ["31/12/2024", "12/31/2024"]),
    (["30/02/2024", "31/12/2024"], ["30/02/2024", "31/12/2024"]),
    (["10-5-12", "13-2-10"], ["10-5-12", "13-2-10"]),
    (["2024-01-05", "2024-02-05"], ["2024-01-05", "2024-02-05"]),
    (["31/12/2024", "soon"], ["31/12/2024", "soon"]),
])
def test_dates(tmp_path, values, expected):
    got, _ = read(tmp_path, "id;d\n" + "".join(f"{n};{v}\n" for n, v in enumerate(values)))
    assert [row[1] for row in got] == expected


@pytest.mark.parametrize("values, expected", [
    (['"12,50"', '"7,25"'], [12.5, 7.25]),
    (['"1.234,56"', '"99,10"'], [1234.56, 99.1]),
    (['"1 234,50 zł"', '"20,00 zł"'], [1234.5, 20]),
    (['"₺1.234,50"', '"₺2.000,00"'], [1234.5, 2000]),
    (["100 EUR", "250 EUR"], [100, 250]),
    (['"2,2"', "0", "3"], ["2,2", "0", "3"]),
    (["(18)", "7"], ["(18)", "7"]),
])
def test_money_and_decimal_commas(tmp_path, values, expected):
    got, _ = read(tmp_path, "id,n\n" + "".join(f"{n},{v}\n" for n, v in enumerate(values)))
    assert [row[1] for row in got] == expected


def test_foot_note_and_missing_header(tmp_path):
    got, changes = read(tmp_path, "a,b,c\n1,2,3\nTotal,2,3\nSource: city office,,\n")
    assert got == [("1", 2, 3)] or got == [(1, 2, 3)]
    assert "foot note" in changes and "total row" in changes
    assert "first line looks like data" in read(tmp_path, "1,2\n3,4\n")[1]


@pytest.mark.parametrize("file, table", [("2024.csv", "data_2024"), ("2023-sales.csv", "data_2023_sales"), ("order.csv", "data_order"), ("Orders 24.csv", "orders_24")])
def test_table_name_works_without_quotes(tmp_path, file, table):
    (tmp_path / file).write_text("a,b\n1,2\n")
    assert open_database(tmp_path / file).run(f"SELECT a FROM {table}").rows == [(1,)]


def test_colon_after_a_column_name(tmp_path):
    (tmp_path / "a.csv").write_text("Name:,Won on: ,a:b\nAda,3,x\nEce,4,y\n")
    db = open_database(tmp_path / "a.csv")
    assert [c.name for c in db.columns] == ["Name", "Won on", "a:b"]
