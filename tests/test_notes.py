import pytest

from second_look.notes import read_notes


def lists(last):
    return "a0: &a0 [x, x, x]\n" + "".join(f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 9)}]\n" for i in range(1, 10)) + last


def merges():
    return "a0: &a0 {x: 1}\n" + "".join(f"a{i}: &a{i}\n  <<: [{', '.join([f'*a{i - 1}'] * 9)}]\n" for i in range(1, 10))


@pytest.mark.parametrize("text", [
    lists("models:\n  - name: m\n    description: *a9\n"),
    lists("models:\n  - name: *a9\n    description: hello\n"),
    merges(),
    "a: " + "[" * 5000,
    "day: 2024-13-45",
    "a: !!python/object/apply:os.system ['echo no']",
])
def test_bad_file_does_not_stop_the_others(tmp_path, text):
    (tmp_path / "bad.yml").write_text(text)
    (tmp_path / "good.yml").write_text("models:\n  - name: orders\n    description: one row per order\n")
    assert "one row per order" in [n.text for n in read_notes(tmp_path)]


def test_same_columns_many_times_is_cut(tmp_path):
    columns = ", ".join(["{name: c, description: d}"] * 3000)
    (tmp_path / "big.yml").write_text(f"a: &a {{name: m, columns: [{columns}]}}\nmodels: [{', '.join(['*a'] * 3000)}]\n")
    assert len(read_notes(tmp_path)) == 20000


def test_shared_columns_still_work(tmp_path):
    (tmp_path / "s.yml").write_text("base: &b {description: the city}\nmodels:\n  - name: customers\n    columns:\n      - {<<: *b, name: city}\n")
    note, = read_notes(tmp_path)
    assert (note.text, note.table, note.column) == ("the city", "customers", "city")
