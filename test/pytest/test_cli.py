import json
import os
import stat
import subprocess
import sys

import pytest
from click.testing import CliRunner

import db as cli_module
from db import cli, main


@pytest.fixture
def run(lib):
    data, schema = lib
    runner = CliRunner()

    def invoke(*args, input=None, code=0, expect=None):
        result = runner.invoke(cli, ["--data-dir", str(data), "--schema", str(schema), *args],
                               input=input, catch_exceptions=False)
        assert result.exit_code == code, result.output
        if expect is not None:
            assert result.output.strip() == expect
        return result.output

    invoke.data, invoke.schema = data, schema
    return invoke


def lines(text):
    return [json.loads(line) for line in text.splitlines()]


def test_get_and_query(run):
    run("get", "books", "b1", "author.name", expect="Sam Lee")
    run("query", "objects.shelves.s1.items.author.name", expect='["Sam Lee"]')
    run("query", "objects.shelves.s1.books.b1.authors.a1.name", expect="Sam Lee")
    assert json.loads(run("get", "books", "b1"))["title"] == "Tide Pools"


def test_errors_are_one_line_and_nonzero(run):
    for args in (["add", "authors", '{"id":"a1"}'], ["get", "authors", "absent"],
                 ["query", "objects.books.b1.authors.a2.name"], ["read", "../authors.db"],
                 ["add", "authors", "{bad"], ["read", "nope"], ["read", "books", "--where", "zzz=1"]):
        out = run(*args, code=1)
        assert out.startswith("Error:") and out.count("\n") == 1


def test_usage_errors_exit_two(run, tmp_path):
    run("read", "books", "--limit", "-1", code=2)
    run("truncate", "books", code=2)
    run("delete-where", "books", code=2)
    run("drop-table", "books", code=2)
    run("drop-column", "books", "notes", code=2)
    run("restore", str(tmp_path), code=2)
    runner = CliRunner()
    missing = runner.invoke(cli, ["--data-dir", str(tmp_path / "missing"), "read", "books"])
    assert missing.exit_code == 2 and "--data-dir" in missing.output


def test_missing_schema_is_usage_error(tmp_path):
    result = CliRunner().invoke(cli, ["--data-dir", str(tmp_path), "--schema", str(tmp_path / "no.json"), "tables"])
    assert result.exit_code == 2


def test_bad_schema_is_reported(lib, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    result = CliRunner().invoke(cli, ["--data-dir", str(lib[0]), "--schema", str(bad), "tables"])
    assert result.exit_code == 1 and result.output.startswith("Error:") and "bad.json" in result.output


def test_environment_variables(lib):
    data, schema = lib
    result = CliRunner().invoke(cli, ["count", "books"], env={
        "DBAPI_DATA_DIR": str(data), "DBAPI_SCHEMA": str(schema), "DBAPI_LOCK_TIMEOUT": "1"})
    assert result.output.strip() == "1"


def test_defaults_use_example(root):
    result = CliRunner().invoke(cli, ["get", "books", "b1", "title"])
    assert result.output.strip() == "Tide Pools"
    assert cli_module.EXAMPLE == root / "example"


def test_version_and_help():
    assert "0.3.0" in CliRunner().invoke(cli, ["--version"]).output
    out = CliRunner().invoke(cli, ["--help"]).output
    for name in ("init", "add", "read", "update", "delete", "check", "backup", "add-column", "import"):
        assert name in out


def test_add_read_stdin_and_generated_ids(run):
    run("add", "authors", '{"name":"A. Kim","id":"a2"}')
    run("add", "books", input='{"id":"b2","author":"a2","title":"Dunes","topics":["sand","wind"],"notes":"A\\nB <:_:> C"}\n')
    assert "b2 <:_:> Dunes <:_:> a2 <:_:> :sand::wind:" in (run.data / "books.db").read_text()
    run("get", "books.db", "b2", "notes", expect="A\nB <:_:> C")
    assert len(lines(run("read", "authors"))) == 2
    run("put", "authors", '{"id":"a2","name":"Replaced"}')
    run("put", "authors", input='{"id":"a3","name":"Third"}')
    run("get", "authors", "a2", "name", expect="Replaced")


def test_read_options(run):
    for i, (title, topics) in enumerate([("Zed", ["a"]), ("Abe", ["b"]), ("Mid", [])], 2):
        run("add", "books", json.dumps({"id": f"b{i}", "title": title, "author": "a1", "topics": topics}))
    ordered = lines(run("read", "books", "-o", "title", "--limit", "2", "--offset", "1", "-f", "id,title"))
    assert ordered == [{"id": "b4", "title": "Mid"}, {"id": "b1", "title": "Tide Pools"}]
    desc = lines(run("read", "books", "--order-by=-title", "-w", "topics~zzz", "-w", "title!~Z"))
    assert desc == []
    assert [r["id"] for r in lines(run("read", "books", "-w", "topics=a"))] == ["b2"]
    expanded = lines(run("read", "books", "-w", "id=b1", "-e", "author"))
    assert expanded[0]["author"]["name"] == "Sam Lee"
    assert json.loads(run("read", "authors", "--format", "json")) == [{"id": "a1", "name": "Sam Lee"}]
    assert run("read", "authors", "--format", "csv") == "id,name\na1,Sam Lee\n"
    assert run("read", "authors", "--format", "tsv") == "id\tname\na1\tSam Lee\n"
    assert run("read", "authors", "--format", "table").splitlines()[0] == "id | name"
    assert run("read", "authors", "-w", "name=none") == ""
    assert run("read", "authors", "-w", "name=none", "--format", "json").strip() == "[]"


def test_add_prints_generated_id(tmp_path):
    schema = tmp_path / "s.json"
    schema.write_text(json.dumps({"delimiter": " | ", "tables": {"t.db": {"id": "text"}}, "auto_id": {"t.db": "increment"}}))
    data = tmp_path / "d"
    runner = CliRunner()
    args = ["--data-dir", str(data), "--schema", str(schema)]
    assert runner.invoke(cli, [*args, "init"]).output.strip() == "t.db"
    assert runner.invoke(cli, [*args, "init"]).output == ""
    assert runner.invoke(cli, [*args, "add", "t.db", "{}"]).output.strip() == "1"
    assert runner.invoke(cli, [*args, "add", "t.db", '{"id": "x"}']).output == ""


def test_count_distinct_agg_exists(run):
    run("count", "books", expect="1")
    run("count", "books", "-w", "title~zzz", expect="0")
    run("distinct", "books", "topics", expect='["coasts", "wildlife"]')
    run("agg", "books", "count", expect="1")
    run("agg", "books", "min", "title", expect="Tide Pools")
    run("agg", "books", "sum", "title", code=1)
    run("exists", "books", "b1", expect="")
    run("exists", "books", "zz", code=1, expect="")


def test_update_delete_truncate(run):
    run("update", "books", "b1", '{"title":"New"}')
    run("update", "books", "b1", input='{"topics":["x"]}')
    run("get", "books", "b1", "topics", expect='["x"]')
    run("update", "books", "zz", "{}", code=1)
    run("update-where", "books", '{"title":"All"}', "-w", "id=b1", expect="1")
    run("update-where", "books", input='{"title":"Every"}', expect="1")
    run("delete-where", "books", "-w", "title=Every", expect="1")
    run("add", "authors", '{"id":"a2","name":"Two"}')
    run("delete", "authors", "a2")
    run("delete", "authors", "a2", code=1)
    run("truncate", "authors", "--yes", expect="1")
    assert run("read", "authors") == ""


def test_batch_and_import(run, tmp_path):
    ops = tmp_path / "ops.json"
    ops.write_text(json.dumps([{"op": "add", "table": "authors", "record": {"id": "a5", "name": "Five"}},
                               {"op": "delete", "table": "authors", "id": "a1"}]))
    run("batch", str(ops), expect="2")
    run("batch", input="[]", expect="0")
    run("batch", input='[{"op":"nope","table":"authors"}]', code=1)
    data = tmp_path / "in.jsonl"
    data.write_text('{"id":"a6","name":"Six"}\n{"id":"a7","name":"Seven"}\n')
    run("import", "authors", str(data), expect="2")
    run("import", "authors", input='{"id":"a8","name":"Eight"}', expect="1")
    csvfile = tmp_path / "in.csv"
    csvfile.write_text("id,name\na9,Nine\n")
    run("import", "authors", str(csvfile), "--format", "csv", expect="1")
    run("import", "authors", "-", "--upsert", input='{"id":"a9","name":"Nine!"}', expect="1")
    run("import", "authors", "--replace", input='{"id":"only","name":"Only"}', expect="1")
    assert [r["id"] for r in lines(run("read", "authors"))] == ["only"]


def test_check_compact_backup_restore(run, tmp_path):
    run("check", expect="")
    (run.data / "authors.db").write_text("a1 <:_:> Sam\n\n\nbroken\n")
    out = run("check", code=1)
    assert "authors.db:4:" in out
    (run.data / "authors.db").write_text("a1 <:_:> Sam\n\n\n")
    run("compact", expect="authors.db")
    run("compact", "authors", expect="")
    dest = tmp_path / "backup"
    assert run("backup", str(dest)).split() == ["authors.db", "books.db", "shelves.db"]
    run("backup", str(dest), code=1)
    run("truncate", "books", "--yes")
    out = run("restore", str(dest), "--yes")
    assert "books.db" in out
    run("count", "books", expect="1")


def test_introspection(run):
    assert [t["table"] for t in lines(run("tables"))] == ["authors.db", "books.db", "shelves.db"]
    assert json.loads(run("describe", "books"))["fields"]["author"] == "ref:authors.db"
    assert json.loads(run("schema"))["delimiter"] == " <:_:> "


def test_schema_commands(run):
    run("create-table", "tags.db", '{"id":"text","label":"text"}', "--alias", "tags", "--header", "HEADER")
    run("create-table", "more.db", input='{"id":"text"}')
    run("add", "tags", '{"id":"t1","label":"one"}')
    run("add-column", "tags", "weight", "int", "--default", "5", "--position", "1")
    run("get", "tags", "t1", "weight", expect="5")
    run("add-column", "tags", "extra", "text")
    run("rename-column", "tags", "label", "name")
    run("retype-column", "tags", "weight", "text")
    run("drop-column", "tags", "extra", "--yes")
    run("rename-table", "tags", "labels.db")
    run("get", "labels.db", "t1", "name", expect="one")
    run("drop-table", "labels.db", "--yes")
    run("drop-table", "more.db", "--yes")
    run("drop-table", "authors", "--yes", code=1)


def test_lock_timeout_option(run):
    from database import Database
    held = Database(run.data, run.schema)
    with held.lock(True):
        result = CliRunner().invoke(cli, ["--data-dir", str(run.data), "--schema", str(run.schema),
                                          "--lock-timeout", "0.05", "count", "books"])
        assert result.exit_code == 1 and "Timed out" in result.output


def test_main_function_and_exit_codes(monkeypatch, capsys, lib):
    data, schema = lib
    monkeypatch.setattr(sys, "argv", ["db", "--data-dir", str(data), "--schema", str(schema), "get", "books", "b1", "title"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 0 and capsys.readouterr().out == "Tide Pools\n"
    monkeypatch.setattr(sys, "argv", ["db", "--data-dir", str(data), "--schema", str(schema), "get", "books", "zz"])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 1 and capsys.readouterr().err.startswith("Error:")


# --- invocation styles ---------------------------------------------------------------

def sh(args, cwd, env=None):
    return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def test_invocation_styles(root, tmp_path):
    assert os.access(root / "db.py", os.X_OK) and stat.S_IMODE((root / "db.py").stat().st_mode) & 0o111
    elsewhere = tmp_path / "dir with spaces"
    elsewhere.mkdir()
    for args in (["db.py", "get", "books", "b1", "title"], ["-m", "db", "get", "books", "b1", "title"]):
        result = sh(args, root)
        assert result.stdout == "Tide Pools\n" and result.returncode == 0
    result = sh([str(root / "db.py"), "get", "books", "b1", "title"], elsewhere)
    assert result.stdout == "Tide Pools\n"
    result = sh([str(root / "db.py"), "get", "books", "zz"], elsewhere)
    assert result.returncode == 1 and result.stderr.startswith("Error:")


def test_package_invocation_from_parent(root, tmp_path):
    (tmp_path / "dbapi").symlink_to(root, target_is_directory=True)
    result = sh(["-m", "dbapi", "get", "books", "b1", "title"], tmp_path)
    assert result.stdout == "Tide Pools\n", result.stderr
    result = sh(["-m", "dbapi.db", "--version"], tmp_path)
    assert "0.3.0" in result.stdout
    code = ("from dbapi.database import Database; from pathlib import Path; "
            "d = Database(Path('dbapi/example/tables'), Path('dbapi/example/schema.json')); "
            "print(d.get('books.db', 'b1', 'author.name'))")
    assert sh(["-c", code], tmp_path).stdout == "Sam Lee\n"


def test_fresh_database_via_cli_in_new_directory(root, tmp_path):
    work = tmp_path / "my project"
    work.mkdir()
    (work / "schema.json").write_text(json.dumps({"delimiter": " <:_:> ", "tables": {
        "notes.db": {"id": "text", "title": "text", "tags": "list", "body": "prose"}},
        "aliases": {"notes": "notes.db"}, "defaults": {"notes.db": {"title": "Untitled"}}}))
    env = {"DBAPI_SCHEMA": str(work / "schema.json"), "DBAPI_DATA_DIR": str(work / "tables")}
    assert sh([str(root / "db.py"), "init"], work, env).stdout == "notes.db\n"
    assert sh([str(root / "db.py"), "add", "notes", '{"id":"n1","tags":["draft","ideas"],"body":"First\\nSecond"}'],
              work, env).returncode == 0
    assert (work / "tables" / "notes.db").read_text() == "n1 <:_:> Untitled <:_:> :draft::ideas: <:_:> First\\nSecond\n"
