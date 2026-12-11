import json

from wrongnumber.cli import main


def test_cli_text_and_exit_code(tmp_path, capsys):
    (tmp_path / "s.sql").write_text(
        "CREATE TABLE o (id INT PRIMARY KEY, amount INT); CREATE TABLE i (id INT PRIMARY KEY, oid INT);"
    )
    q = tmp_path / "q.sql"
    q.write_text("SELECT SUM(o.amount)\nFROM o JOIN i ON i.oid = o.id\n")
    assert main([str(q), "-s", str(tmp_path / "s.sql"), "--color", "never"]) == 1
    out = capsys.readouterr().out
    assert "q.sql:1:8  error  WN101 join-fanout" in out and "^^^^^^^^^^^^^" in out


def test_cli_json_and_suppression(tmp_path, capsys):
    q = tmp_path / "q.sql"
    q.write_text("-- wrongnumber: ignore WN203\nSELECT * FROM t WHERE x = NULL;\nSELECT * FROM t WHERE y = NULL;\n")
    assert main([str(q), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert [f["line"] for f in data[0]["findings"]] == [3]


def test_cli_rules_and_explain(capsys):
    assert main(["rules"]) == 0
    assert "WN101" in capsys.readouterr().out
    assert main(["explain", "join-fanout"]) == 0
    assert "inflated" in capsys.readouterr().out


def test_cli_github_format(capsys):
    assert main(["--sql", "select * from t where x = null", "--format", "github"]) == 1
    assert capsys.readouterr().out.startswith("::error file=<sql>,line=1,col=")


def test_feedback_prompt():
    import wrongnumber

    rep = wrongnumber.check("select * from t where x = null")
    text = wrongnumber.feedback(rep)
    assert "WN203" in text and "IS NULL" in text
    assert wrongnumber.feedback(wrongnumber.check("select 1")) == ""


def test_missing_file_is_a_clean_error(capsys):
    assert main(["does-not-exist.sql"]) == 2
    assert "no such file" in capsys.readouterr().err


def test_parse_failure_summary_is_not_clean(tmp_path, capsys):
    bad = tmp_path / "bad.sql"
    bad.write_text("SELEC FROM;")
    assert main([str(bad), "--color", "never"]) == 2
    out = capsys.readouterr().out
    assert "could not be parsed" in out
    assert "No wrong numbers" not in out
    assert "\x1b[" not in out
