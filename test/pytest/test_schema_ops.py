import json

import pytest

import schema_ops
import transfer
from database import Database


def schema_json(db):
    return json.loads(db.schema_path.read_text())


@pytest.fixture
def sdb(make):
    db = make({"a.db": {"id": "text", "name": "text", "n": "text"},
               "b.db": {"id": "text", "owner": "ref:a.db", "tags": "list"}},
              aliases={"a": "a.db", "b": "b.db"}, defaults={"a.db": {"name": "anon"}},
              required={"a.db": ["name"]}, unique={"a.db": ["n", ["name", "n"]]},
              on_delete={"b.db": {"owner": "cascade"}})
    db.add("a.db", {"id": "1", "name": "x", "n": "5"})
    db.add("a.db", {"id": "2", "name": "y", "n": "6"})
    db.add("b.db", {"id": "b1", "owner": "1"})
    return db


def test_create_table(sdb):
    schema_ops.create_table(sdb, "c.db", {"id": "text", "v": "int"}, alias="c", header="HEADER")
    assert (sdb.root / "c.db").read_text() == "HEADER\n"
    sdb.add("c.db", {"id": "1", "v": 3})
    assert sdb.resolve("c") == "c.db"
    assert schema_json(sdb)["headers"]["c.db"] == "HEADER"
    schema_ops.create_table(sdb, "d.db", {"id": "text"})
    assert (sdb.root / "d.db").read_text() == ""
    with pytest.raises(ValueError, match="already exists"):
        schema_ops.create_table(sdb, "c.db", {"id": "text"})
    with pytest.raises(ValueError, match="text id"):
        schema_ops.create_table(sdb, "e.db", {"id": "int"})
    assert not (sdb.root / "e.db").exists() and "e.db" not in schema_json(sdb)["tables"]


def test_drop_table(sdb):
    with pytest.raises(ValueError, match="references it"):
        schema_ops.drop_table(sdb, "a")
    schema_ops.drop_table(sdb, "b")
    assert not (sdb.root / "b.db").exists()
    cfg = schema_json(sdb)
    assert "b.db" not in cfg["tables"] and "b" not in cfg["aliases"] and "b.db" not in cfg["on_delete"]
    with pytest.raises(ValueError, match="nonempty"):
        schema_ops.drop_table(sdb, "a")
    assert (sdb.root / "a.db").exists()


def test_drop_table_with_missing_file(make):
    db = make({"a.db": {"id": "text"}, "b.db": {"id": "text"}})
    (db.root / "b.db").unlink()
    schema_ops.drop_table(db, "b.db")
    assert list(db.layouts) == ["a.db"]


def test_rename_table(sdb):
    schema_ops.rename_table(sdb, "a", "people.db")
    cfg = schema_json(sdb)
    assert list(cfg["tables"]) == ["people.db", "b.db"]
    assert cfg["tables"]["b.db"]["owner"] == "ref:people.db"
    assert cfg["aliases"]["a"] == "people.db" and "people.db" in cfg["defaults"]
    assert (sdb.root / "people.db").exists() and not (sdb.root / "a.db").exists()
    assert sdb.get("b.db", "b1", "owner.name") == "x"
    with pytest.raises(ValueError, match="already exists"):
        schema_ops.rename_table(sdb, "people.db", "b.db")
    (sdb.root / "people.db").unlink()
    schema_ops.rename_table(sdb, "people.db", "zzz.db")  # a missing file is tolerated


def test_add_column(sdb):
    schema_ops.add_column(sdb, "a", "age", "int", default=7, position=1)
    assert list(sdb.layouts["a.db"].fields)[:2] == ["id", "age"]
    assert sdb.get("a.db", "1", "age") == 7
    assert schema_json(sdb)["defaults"]["a.db"]["age"] == 7
    schema_ops.add_column(sdb, "a", "note", "prose")
    assert sdb.get("a.db", "2", "note") == ""
    assert (sdb.root / "a.db").read_text().splitlines()[0] == "1 | 7 | x | 5 | "
    with pytest.raises(ValueError, match="already exists"):
        schema_ops.add_column(sdb, "a", "age", "int")
    before = (sdb.root / "a.db").read_text()
    with pytest.raises(ValueError):
        schema_ops.add_column(sdb, "a", "bad", "nonsense")
    with pytest.raises(ValueError, match="Invalid default"):
        schema_ops.add_column(sdb, "a", "num", "int", default="x")
    assert (sdb.root / "a.db").read_text() == before and "bad" not in schema_json(sdb)["tables"]["a.db"]


def test_drop_column(sdb):
    schema_ops.drop_column(sdb, "a", "n")
    assert "n" not in schema_json(sdb)["tables"]["a.db"]
    assert schema_json(sdb)["unique"]["a.db"] == []
    assert (sdb.root / "a.db").read_text() == "1 | x\n2 | y\n"
    with pytest.raises(ValueError, match="Cannot drop the id"):
        schema_ops.drop_column(sdb, "a", "id")
    with pytest.raises(ValueError, match="does not exist"):
        schema_ops.drop_column(sdb, "a", "zzz")
    schema_ops.drop_column(sdb, "a", "name")
    assert schema_json(sdb)["required"]["a.db"] == [] and "name" not in schema_json(sdb)["defaults"]["a.db"]


def test_drop_column_prunes_on_delete(sdb):
    schema_ops.drop_column(sdb, "b", "owner")
    assert "owner" not in schema_json(sdb)["on_delete"]["b.db"]


def test_rename_column(sdb):
    schema_ops.rename_column(sdb, "a", "name", "title")
    cfg = schema_json(sdb)
    assert list(cfg["tables"]["a.db"]) == ["id", "title", "n"]
    assert cfg["defaults"]["a.db"] == {"title": "anon"} and cfg["required"]["a.db"] == ["title"]
    assert cfg["unique"]["a.db"] == ["n", ["title", "n"]]
    schema_ops.rename_column(sdb, "b", "owner", "boss")
    assert schema_json(sdb)["on_delete"]["b.db"] == {"boss": "cascade"}
    assert sdb.get("a.db", "1", "title") == "x"
    with pytest.raises(ValueError, match="already exists"):
        schema_ops.rename_column(sdb, "a", "title", "n")
    with pytest.raises(ValueError, match="Cannot rename the id"):
        schema_ops.rename_column(sdb, "a", "id", "key")


def test_retype_column(sdb):
    schema_ops.retype_column(sdb, "a", "n", "int")
    assert sdb.get("a.db", "1", "n") == 5
    schema_ops.retype_column(sdb, "a", "n", "text")
    assert (sdb.root / "a.db").read_text().splitlines()[0] == "1 | x | 5"
    schema_ops.retype_column(sdb, "a", "n", "float")
    schema_ops.retype_column(sdb, "a", "n", "prose")
    assert sdb.get("a.db", "1", "n") == "5.0"
    sdb.add("a.db", {"id": "3", "name": "z", "n": "bad"})
    before = (sdb.root / "a.db").read_text()
    with pytest.raises(ValueError, match=r"a\.db:1"):
        schema_ops.retype_column(sdb, "a", "n", "int")
    assert (sdb.root / "a.db").read_text() == before
    with pytest.raises(ValueError, match="Cannot change the type of the id"):
        schema_ops.retype_column(sdb, "a", "id", "int")


def test_retype_typed_null_to_text(make):
    db = make({"t.db": {"id": "text", "v": "int"}})
    db.add("t.db", {"id": "1"})
    db.add("t.db", {"id": "2", "v": 4})
    schema_ops.retype_column(db, "t.db", "v", "text")
    assert [r["v"] for r in db.read("t.db")] == ["", "4"]


def test_failed_migration_leaves_schema_and_memory_untouched(sdb):
    before_cfg = sdb.schema_path.read_text()
    with pytest.raises(ValueError):
        schema_ops.rename_column(sdb, "a", "n", "id")
    assert sdb.schema_path.read_text() == before_cfg
    assert "n" in sdb.layouts["a.db"].fields


# --- import / backup / restore ---------------------------------------------------

def test_import_formats(sdb):
    n = transfer.import_records(sdb, "a.db", '{"id": "3", "name": "c", "n": "7"}\n\n{"id": "4", "name": "d", "n": "8"}\n')
    assert n == 2
    assert transfer.import_records(sdb, "a.db", '[{"id": "5", "name": "e", "n": "9"}]', "json") == 1
    csv_text = "id,name,n\n6,f,10\n7,,11\n"
    assert transfer.import_records(sdb, "a.db", csv_text, "csv") == 2
    assert sdb.get("a.db", "7", "name") == "anon"  # empty cells take schema defaults
    assert sdb.count("a.db") == 7


def test_import_csv_lists(sdb):
    transfer.import_records(sdb, "b.db", 'id,tags\nx,"[""p"",""q""]"\ny,r;s\nz,\n', "csv")
    assert sdb.get("b.db", "x", "tags") == ["p", "q"]
    assert sdb.get("b.db", "y", "tags") == ["r", "s"]
    assert sdb.get("b.db", "z", "tags") == []


def test_import_upsert_and_replace_all(sdb):
    transfer.import_records(sdb, "a.db", '{"id": "1", "name": "new", "n": "50"}', upsert=True)
    assert sdb.get("a.db", "1", "name") == "new" and sdb.count("a.db") == 2
    transfer.import_records(sdb, "a.db", '{"id": "9", "name": "only", "n": "90"}', replace_all=True)
    assert [r["id"] for r in sdb.read("a.db")] == ["9"]


def test_import_is_atomic_and_reports_errors(sdb):
    before = (sdb.root / "a.db").read_text()
    for text, fmt, message in [
            ('{"id": "8", "name": "ok", "n": "80"}\n{"id": "1", "name": "dup", "n": "81"}', "jsonl", "Duplicate id"),
            ('{"id": "8"}\nnot json', "jsonl", "line 2"),
            ('{"a": 1}', "json", "JSON array"),
            ("x", "yaml", "Unknown format")]:
        with pytest.raises(ValueError, match=message):
            transfer.import_records(sdb, "a.db", text, fmt)
    assert (sdb.root / "a.db").read_text() == before


def test_backup_and_restore(sdb, tmp_path):
    dest = tmp_path / "bk" / "one"
    assert transfer.backup(sdb, dest) == ["a.db", "b.db"]
    assert json.loads((dest / "schema.json").read_text()) == schema_json(sdb)
    saved = (sdb.root / "b.db").read_text()
    (sdb.root / "b.db").unlink()
    assert transfer.backup(sdb, tmp_path / "bk" / "two") == ["a.db"]
    (sdb.root / "b.db").write_text(saved)
    sdb.delete("a.db", "2")
    sdb.add("a.db", {"id": "3", "name": "new", "n": "99"})
    assert transfer.restore(sdb, dest) == ["a.db", "b.db"]
    assert [r["id"] for r in sdb.read("a.db")] == ["1", "2"]
    assert (sdb.root / "b.db").exists()


def test_backup_rejects_bad_destinations(sdb, tmp_path):
    with pytest.raises(ValueError, match="inside the data directory"):
        transfer.backup(sdb, sdb.root / "inside")
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "x").write_text("x")
    with pytest.raises(ValueError, match="new or empty"):
        transfer.backup(sdb, busy)
    afile = tmp_path / "afile"
    afile.write_text("x")
    with pytest.raises(ValueError, match="new or empty"):
        transfer.backup(sdb, afile)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert transfer.backup(sdb, empty)


def test_restore_validates_and_rolls_back(sdb, tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        transfer.restore(sdb, tmp_path / "nope")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="No tables"):
        transfer.restore(sdb, empty)
    before = {p.name: p.read_text() for p in sdb.root.iterdir()}
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "a.db").write_text("1 | x | 1\n")
    (bad / "b.db").write_text("garbage\n")
    with pytest.raises(ValueError, match="b.db:1"):
        transfer.restore(sdb, bad)
    inconsistent = tmp_path / "inconsistent"
    inconsistent.mkdir()
    (inconsistent / "a.db").write_text("1 | x | 1\n2 | y | 1\n")
    with pytest.raises(ValueError, match="inconsistent"):
        transfer.restore(sdb, inconsistent)
    assert {p.name: p.read_text() for p in sdb.root.iterdir()} == before
    (inconsistent / "a.db").unlink()
    (inconsistent / "a.db").symlink_to(sdb.root / "a.db")
    with pytest.raises(ValueError, match="No tables"):
        transfer.restore(sdb, inconsistent)
