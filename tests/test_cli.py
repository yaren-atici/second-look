import pytest

from second_look import cli


@pytest.mark.parametrize("sql, said, code", [
    ("SELECT count(*) FROM customers", "Yes", 0),
    ("SELECT count(*) FROM customers", "No", 1),
    ("SELEC 1", "Yes", 1),
])
def test_quick(shop, fake, tmp_path, monkeypatch, capsys, sql, said, code):
    model = fake(said)
    model.steps = True
    monkeypatch.setattr(cli, "Ollama", lambda *a: model)
    assert cli.main([str(shop.path), "How many customers?", "--sql", sql, "--quick", "--memory", str(tmp_path / "m.db")]) == code
    assert "The query you gave" in capsys.readouterr().out


def test_missing_file(tmp_path, capsys):
    assert cli.main([str(tmp_path / "no.db"), "q", "--sql", "SELECT 1", "--memory", str(tmp_path / "m.db")]) == 2
    assert "no database" in capsys.readouterr().err
