import multiprocessing
import os
import stat
import threading

import pytest

from conftest import make_schema
from database import Database, rows


def table_text(db, name):
    return (db.root / name).read_text()


LIB = {
    "authors.db": {"id": "text", "name": "text"},
    "books.db": {"id": "text", "title": "text", "author": "ref:authors.db", "year": "int",
                 "tags": "list", "rating": "float", "stock": "int"},
    "shelves.db": {"id": "text", "items": "list:books.db"},
}


@pytest.fixture
def shop(make):
    db = make(LIB, aliases={"authors": "authors.db", "books": "books.db", "shelves": "shelves.db"})
    db.add("authors.db", {"id": "a1", "name": "Sam"})
    db.add("authors.db", {"id": "a2", "name": "Kim"})
    db.add("books.db", {"id": "b1", "title": "Tides", "author": "a1", "year": 2001, "tags": ["sea"], "rating": 4.5, "stock": 3})
    db.add("books.db", {"id": "b2", "title": "Dunes", "author": "a2", "year": 1999, "tags": ["sand", "wind"], "rating": 3.0, "stock": 0})
    db.add("books.db", {"id": "b3", "title": "Tidy", "author": "a1", "year": 2010})
    db.add("shelves.db", {"id": "s1", "items": ["b2", "b1"]})
    return db


def test_constructor_accepts_strings_and_rejects_bad_schema(tmp_path):
    (tmp_path / "s.json").write_text('{"delimiter": "|", "tables": {"a": {"id": "text"}}}')
    assert Database(str(tmp_path), str(tmp_path / "s.json")).resolve("a") == "a"
    (tmp_path / "bad.json").write_text("{}")
    with pytest.raises(ValueError, match="bad.json"):
        Database(tmp_path, tmp_path / "bad.json")


def test_resolve_and_table_path_safety(db, tmp_path):
    assert db.resolve("books") == "books.db" and db.resolve("books.db") == "books.db"
    with pytest.raises(ValueError, match="Unknown table"):
        db.resolve("nope")
    for bad in ("../x", "", ".hidden", "a/b", 5):
        with pytest.raises(ValueError, match="Invalid table name"):
            db.open_table_path(bad)
    (db.root / "link.db").symlink_to(db.root / "books.db")
    with pytest.raises(ValueError, match="Unsafe"):
        db.open_table_path("link.db")
    (db.root / "dir.db").mkdir()
    with pytest.raises(ValueError, match="Unsafe"):
        db.open_table_path("dir.db")


def test_rows_skips_blank_lines_and_header(make, tmp_path):
    db = make({"a.db": {"id": "text", "n": "text"}}, headers={"a.db": "HEADER"})
    (db.root / "a.db").write_text("HEADER\n\n1 | x\n  \n")
    assert [r["id"] for r in db.read("a.db")] == ["1"]
    (db.root / "a.db").write_text("HEADER\n1 | x\nHEADER\n")
    with pytest.raises(ValueError, match=r"a\.db:3: Expected 2 fields"):
        list(db.read("a.db"))


def test_add_preserves_header_blank_lines_and_missing_newline(make):
    db = make({"a.db": {"id": "text", "n": "text"}}, headers={"a.db": "HEADER"})
    (db.root / "a.db").write_text("HEADER\n1 | x")
    db.add("a.db", {"id": "2", "n": "y"})
    assert table_text(db, "a.db") == "HEADER\n1 | x\n2 | y\n"
    (db.root / "a.db").write_text("")
    db.add("a.db", {"id": "3"})
    assert table_text(db, "a.db") == "3 | \n"


def test_add_returns_record_and_rejects_duplicates(shop):
    assert shop.add("authors.db", {"id": "a9", "name": "Z"}) == {"id": "a9", "name": "Z"}
    with pytest.raises(ValueError, match="Duplicate id"):
        shop.add("authors.db", {"id": "a9"})


def test_save_locked_replace_and_duplicates_in_file(shop):
    with shop.lock(True):
        shop.save_locked("authors.db", {"id": "a1", "name": "New"}, replace=True)
        shop.save_locked("authors.db", {"id": "a7", "name": "Seven"}, replace=True)
    assert shop.get("authors.db", "a1", "name") == "New"
    assert shop.exists("authors.db", "a7")
    with (shop.root / "authors.db").open("a") as f:
        f.write("a1 | Dup\n")
    with pytest.raises(ValueError, match="Duplicate id"):
        shop.upsert("authors.db", {"id": "a1", "name": "x"})


def test_malformed_existing_row_blocks_write_with_location(shop):
    with (shop.root / "authors.db").open("a") as f:
        f.write("broken\n")
    with pytest.raises(ValueError, match=r"authors\.db:3"):
        shop.add("authors.db", {"id": "zz"})


def test_atomic_replace_preserves_permissions_and_cleans_up(shop, monkeypatch):
    path = shop.root / "authors.db"
    path.chmod(0o640)
    shop.add("authors.db", {"id": "a9"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o640

    def boom(src, dst):
        raise OSError("disk full")

    before = path.read_text()
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        shop.add("authors.db", {"id": "a10"})
    monkeypatch.undo()
    assert path.read_text() == before
    assert sorted(p.name for p in shop.root.iterdir()) == ["authors.db", "books.db", "shelves.db"]


def test_replace_lines_handles_empty(shop):
    shop.replace_lines(shop.root / "authors.db", [])
    assert table_text(shop, "authors.db") == ""
    shop.replace_lines(shop.root / "authors.db", ["x | y", ""])
    assert table_text(shop, "authors.db") == "x | y\n"


def test_lookup_related_follow_and_get(shop):
    assert shop.lookup("books.db", "b1")["title"] == "Tides"
    with pytest.raises(ValueError, match="No record 'zz'"):
        shop.lookup("books.db", "zz")
    assert shop.related("books.db", []) == []
    assert [r["id"] for r in shop.related("books.db", ["b2", "b1", "b2"])] == ["b2", "b1", "b2"]
    with pytest.raises(ValueError):
        shop.related("books.db", ["nope"])
    assert shop.get("books.db", "b1", "author.name") == "Sam"
    assert shop.get("books.db", "b1", None)["id"] == "b1"
    assert shop.get("shelves.db", "s1", "items.author.name") == ["Kim", "Sam"]
    with pytest.raises(ValueError, match="Cannot traverse"):
        shop.get("books.db", "b1", "title.x")
    with pytest.raises(ValueError, match="Unknown field or relation"):
        shop.get("books.db", "b1", "zzz")
    with pytest.raises(ValueError, match="Cannot traverse"):
        shop.get("shelves.db", "s1", "id.x")


def test_empty_reference_traversal_and_alias_paths(shop):
    shop.add("books.db", {"id": "b4", "title": "Anon"})
    with pytest.raises(ValueError, match="empty reference"):
        shop.get("books.db", "b4", "author.name")
    assert shop.get("books.db", "b4", "author") == ""
    assert shop.query("objects.books.b4.authors") == []
    assert shop.query("objects.shelves.s1.books") == shop.related("books.db", ["b2", "b1"])
    assert shop.query("objects.shelves.s1.books.b1.authors.a1.name") == "Sam"
    with pytest.raises(ValueError, match="not a member"):
        shop.query("objects.shelves.s1.books.b3")


def test_query_forms(shop):
    assert set(shop.query("objects")) == {"authors.db", "books.db", "shelves.db"}
    assert len(shop.query("objects.books")) == 3
    assert shop.query("objects.books.b1")["title"] == "Tides"
    assert shop.query("objects.books.b1.title") == "Tides"
    for bad in ("books", "objects..x", "objects.books."):
        with pytest.raises(ValueError, match="Expected objects"):
            shop.query(bad)


def test_multiple_links_to_one_target_choose_first_column(make):
    db = make({"p.db": {"id": "text"}, "c.db": {"id": "text", "mom": "ref:p.db", "dad": "ref:p.db"}},
              aliases={"p": "p.db", "c": "c.db"})
    db.add("p.db", {"id": "m"})
    db.add("p.db", {"id": "d"})
    db.add("c.db", {"id": "k", "mom": "m", "dad": "d"})
    assert db.query("objects.c.k.p")[0]["id"] == "m"
    assert db.get("c.db", "k", "dad")


def test_find_filters_orders_pages_projects(shop):
    ids = lambda rows_: [r["id"] for r in rows_]
    assert ids(shop.find("books.db", "title~Tid")) == ["b1", "b3"]
    assert ids(shop.find("books.db", ["title~Tid", "year>2005"])) == ["b3"]
    assert ids(shop.find("books.db", {"author": "a1"})) == ["b1", "b3"]
    assert ids(shop.find("books.db", [("year", "<", 2000)])) == ["b2"]
    assert ids(shop.find("books.db", lambda r: r["stock"] == 0)) == ["b2"]
    assert ids(shop.find("books.db", [lambda r: r["year"] > 2000])) == ["b1", "b3"]
    assert ids(shop.find("books.db", order_by=["-year"])) == ["b3", "b1", "b2"]
    assert ids(shop.find("books.db", order_by=["rating"])) == ["b2", "b1", "b3"]
    assert ids(shop.find("books.db", order_by=["-rating", "title"])) == ["b1", "b2", "b3"]
    assert ids(shop.find("books.db", order_by=["id"], limit=1, offset=1)) == ["b2"]
    assert shop.find("books.db", fields=["id"], limit=1) == [{"id": "b1"}]
    with pytest.raises(ValueError, match="negative"):
        shop.find("books.db", limit=-1)
    with pytest.raises(ValueError, match="Unknown field"):
        shop.find("books.db", fields=["zzz"])
    with pytest.raises(ValueError, match="Unknown field"):
        shop.find("books.db", order_by=["zzz"])
    with pytest.raises(ValueError, match="Unknown field"):
        shop.find("books.db", "zzz=1")


def test_find_expand(shop):
    found = shop.find("books.db", "id=b1", expand=["author"])
    assert found[0]["author"] == {"id": "a1", "name": "Sam"}
    shelf = shop.find("shelves.db", expand=["items"], fields=["items"])
    assert [b["id"] for b in shelf[0]["items"]] == ["b2", "b1"]
    shop.add("books.db", {"id": "b5", "title": "Anon"})
    assert shop.find("books.db", "id=b5", expand=["author"])[0]["author"] is None
    with pytest.raises(ValueError, match="Cannot expand"):
        shop.find("books.db", expand=["title"])
    shop.add("books.db", {"id": "b6", "author": "ghost"})
    with pytest.raises(ValueError, match="No record 'ghost'"):
        shop.find("books.db", "id=b6", expand=["author"])


def test_count_distinct_aggregate_exists(shop):
    assert shop.count("books.db") == 3
    assert shop.count("books.db", "year>2000") == 2
    assert shop.distinct("books.db", "author") == ["a1", "a2"]
    assert shop.distinct("books.db", "tags") == ["sea", "sand", "wind"]
    with pytest.raises(ValueError):
        shop.distinct("books.db", "zzz")
    assert shop.aggregate("books.db", "sum", "year") == 2001 + 1999 + 2010
    assert shop.aggregate("books.db", "max", "year") == 2010
    assert shop.aggregate("books.db", "min", "title") == "Dunes"
    assert shop.aggregate("books.db", "count") == 3
    assert shop.aggregate("books.db", "count", "rating") == 2
    assert shop.aggregate("books.db", "avg", "rating") == 3.75
    assert shop.aggregate("books.db", "sum", "year", "year>3000") is None
    with pytest.raises(ValueError, match="numeric"):
        shop.aggregate("books.db", "sum", "title")
    with pytest.raises(ValueError, match="not supported"):
        shop.aggregate("books.db", "max", "tags")
    with pytest.raises(ValueError, match="Unknown function"):
        shop.aggregate("books.db", "median", "year")
    with pytest.raises(ValueError, match="Unknown field"):
        shop.aggregate("books.db", "sum", "zzz")
    assert shop.exists("books.db", "b1") and not shop.exists("books.db", "zzz")


def test_update(shop):
    assert shop.update("books.db", "b1", {"title": "Tides II", "tags": []})["title"] == "Tides II"
    assert shop.get("books.db", "b1", "tags") == []
    assert shop.get("books.db", "b1", "author") == "a1"
    with pytest.raises(ValueError, match="No record"):
        shop.update("books.db", "zzz", {})
    with pytest.raises(ValueError, match="Cannot change a record id"):
        shop.update("books.db", "b1", {"id": "x"})
    with pytest.raises(ValueError, match="Expected an object"):
        shop.update("books.db", "b1", [])
    assert shop.update("books.db", "b1", {"id": "b1"})["id"] == "b1"


def test_update_where(shop):
    assert shop.update_where("books.db", "author=a1", {"stock": 9}) == 2
    assert shop.aggregate("books.db", "sum", "stock") == 18
    assert shop.update_where("books.db", "author=zzz", {"stock": 1}) == 0
    for bad in ({"id": "x"}, []):
        with pytest.raises(ValueError):
            shop.update_where("books.db", None, bad)


def test_update_where_is_atomic_on_failure(make):
    db = make({"t.db": {"id": "text", "n": "text"}}, unique={"t.db": ["n"]})
    db.add("t.db", {"id": "1", "n": "a"})
    db.add("t.db", {"id": "2", "n": "b"})
    before = table_text(db, "t.db")
    with pytest.raises(ValueError, match="unique"):
        db.update_where("t.db", None, {"n": "same"})
    assert table_text(db, "t.db") == before


def test_delete_variants(shop):
    assert shop.delete("books.db", "b3") == 1
    assert not shop.exists("books.db", "b3")
    with pytest.raises(ValueError, match="No record"):
        shop.delete("books.db", "b3")
    assert shop.delete_where("books.db", "stock=0") == 1
    assert shop.delete_where("books.db", "stock=0") == 0
    assert shop.truncate("books.db") == 1
    assert shop.count("books.db") == 0 and table_text(shop, "books.db") == ""


def test_upsert_and_add_many(shop):
    shop.upsert("authors.db", {"id": "a1", "name": "Changed"})
    shop.upsert("authors.db", {"id": "a3", "name": "Third"})
    assert shop.count("authors.db") == 3
    assert len(shop.add_many("authors.db", [{"id": "a4"}, {"id": "a5"}])) == 2
    before = table_text(shop, "authors.db")
    with pytest.raises(ValueError, match="Duplicate id"):
        shop.add_many("authors.db", [{"id": "a6"}, {"id": "a1"}])
    assert table_text(shop, "authors.db") == before
    assert len(shop.upsert_many("authors.db", [{"id": "a1", "name": "U"}, {"id": "a7"}])) == 2


def test_required_unique_and_auto_ids(make, tmp_path):
    db = make({"t.db": {"id": "text", "email": "text", "n": "text", "m": "text"}},
              required={"t.db": ["email"]}, unique={"t.db": ["email", ["n", "m"]]},
              auto_id={"t.db": "increment"})
    assert db.add("t.db", {"email": "a@x", "n": "1", "m": "1"})["id"] == "1"
    assert db.add("t.db", {"email": "b@x", "n": "1", "m": "2"})["id"] == "2"
    with pytest.raises(ValueError, match="Missing required"):
        db.add("t.db", {})
    with pytest.raises(ValueError, match="Duplicate value for unique field.*email"):
        db.add("t.db", {"email": "a@x"})
    with pytest.raises(ValueError, match="unique field.*n, m"):
        db.add("t.db", {"email": "c@x", "n": "1", "m": "1"})
    db.add("t.db", {"id": "x", "email": "c@x"})
    db.add("t.db", {"id": "y", "email": "d@x"})  # empty values never collide
    assert db.add("t.db", {"email": "e@x"})["id"] == "3"
    db.update("t.db", "1", {"email": "a@x"})  # a row never collides with itself
    uu = make_schema(tmp_path / "uuid", {"t.db": {"id": "text"}}, auto_id={"t.db": "uuid"})
    first, second = uu.add("t.db", {})["id"], uu.add("t.db", {})["id"]
    assert len(first) == 32 and first != second


def test_enforced_references_and_on_delete(make):
    db = make({"a.db": {"id": "text", "boss": "ref:a.db"},
               "b.db": {"id": "text", "owner": "ref:a.db", "peers": "list:a.db"}},
              enforce_references=True)
    db.add("a.db", {"id": "root", "boss": "root"})  # self reference is satisfied by itself
    with pytest.raises(ValueError, match="No record 'ghost' in a.db"):
        db.add("b.db", {"id": "1", "owner": "ghost"})
    with pytest.raises(ValueError, match="No record 'ghost'"):
        db.add("b.db", {"id": "1", "peers": ["root", "ghost"]})
    db.add("b.db", {"id": "1", "owner": "root", "peers": ["root"]})
    with pytest.raises(ValueError, match="references it"):
        db.delete("a.db", "root")
    db.delete("b.db", "1")
    assert db.delete("a.db", "root") == 1


def test_on_delete_cascade_and_set_null(make):
    db = make({"a.db": {"id": "text"},
               "b.db": {"id": "text", "owner": "ref:a.db", "peers": "list:a.db"},
               "c.db": {"id": "text", "b": "ref:b.db"}},
              on_delete={"b.db": {"owner": "cascade", "peers": "set_null"}, "c.db": {"b": "cascade"}})
    db.add_many("a.db", [{"id": "a1"}, {"id": "a2"}])
    db.add_many("b.db", [{"id": "b1", "owner": "a1", "peers": ["a2"]},
                         {"id": "b2", "owner": "a2", "peers": ["a1", "a2"]}])
    db.add("c.db", {"id": "c1", "b": "b1"})
    assert db.delete("a.db", "a2") == 2  # a2 and b2; peers cleanup removes no rows
    assert db.get("b.db", "b1", "peers") == []
    assert db.delete("a.db", "a1") == 3  # a1, b1 and c1 through two cascades
    assert db.count("c.db") == 0


def test_set_null_on_scalar_reference(make):
    db = make({"a.db": {"id": "text"}, "b.db": {"id": "text", "o": "ref:a.db"}},
              on_delete={"b.db": {"o": "set_null"}})
    db.add("a.db", {"id": "a1"})
    db.add("b.db", {"id": "b1", "o": "a1"})
    db.delete("a.db", "a1")
    assert db.get("b.db", "b1", "o") == ""


def test_unenforced_references_allow_dangling(shop):
    shop.add("books.db", {"id": "b9", "author": "ghost"})
    assert shop.delete("authors.db", "a1") == 1
    issues = shop.check()
    assert any("missing authors.db/ghost" in i["problem"] for i in issues)
    assert any("missing authors.db/a1" in i["problem"] for i in issues)


def test_transaction_rolls_back_every_file(shop):
    before = {n: table_text(shop, n) for n in LIB}
    with pytest.raises(RuntimeError):
        with shop.transaction():
            shop.add("authors.db", {"id": "a8"})
            shop.add("shelves.db", {"id": "s8"})
            with shop.transaction():  # nesting joins the outer one
                shop.add("authors.db", {"id": "a9"})
            raise RuntimeError("abort")
    assert {n: table_text(shop, n) for n in LIB} == before
    with shop.transaction():
        shop.add("authors.db", {"id": "a8"})
    assert shop.exists("authors.db", "a8")


def test_batch(shop):
    ops = [{"op": "add", "table": "authors", "record": {"id": "a3", "name": "T"}},
           {"op": "put", "table": "authors", "record": {"id": "a3", "name": "U"}},
           {"op": "update", "table": "authors", "id": "a3", "changes": {"name": "V"}},
           {"op": "delete", "table": "authors", "id": "a2"}]
    results = shop.batch(ops)
    assert results[2]["name"] == "V" and results[3] == 1
    before = table_text(shop, "authors.db")
    for bad, message in [([{"op": "add", "table": "authors", "record": {"id": "a4"}}, {"op": "zap", "table": "authors"}], "operation 2: Unknown op"),
                         ([{"op": "add", "table": "authors"}], "operation 1"),
                         ([5], "operation 1"), ("x", "list")]:
        with pytest.raises(ValueError, match=message):
            shop.batch(bad)
    assert table_text(shop, "authors.db") == before


def test_check_reports_everything(make):
    db = make({"a.db": {"id": "text", "n": "text", "r": "ref:b.db"}, "b.db": {"id": "text"}},
              required={"a.db": ["n"]}, unique={"a.db": ["n"]}, headers={"a.db": "HEADER"})
    (db.root / "a.db").write_text("HEADER\n1 | x | \n1 | y | \n2 | x | gone\n3 |  | \nbad\n")
    problems = [(i["table"], i["line"], i["problem"]) for i in db.check()]
    text = "\n".join(p[2] for p in problems)
    for needle in ("Duplicate id '1'", "Duplicate value for unique", "missing b.db/gone",
                   "Missing required field n", "Expected 3 fields"):
        assert needle in text
    (db.root / "b.db").unlink()
    assert any(i["line"] is None and "Cannot read table" in i["problem"] for i in db.check())


def test_check_clean(shop):
    assert shop.check() == []


def test_compact(make):
    db = make({"a.db": {"id": "text"}})
    (db.root / "a.db").write_text("1\n\n  \n2\n")
    assert db.compact() == ["a.db"]
    assert table_text(db, "a.db") == "1\n2\n"
    assert db.compact(["a.db"]) == []


def test_describe_and_tables(shop):
    info = shop.describe("books.db")
    assert info["aliases"] == ["books"] and info["fields"]["author"] == "ref:authors.db"
    assert {t["table"]: t["rows"] for t in shop.tables()} == {"authors.db": 2, "books.db": 3, "shelves.db": 1}


def test_initialize_is_idempotent_and_safe(tmp_path, make):
    db = make({"a.db": {"id": "text"}, "b.db": {"id": "text"}}, headers={"b.db": "id"})
    fresh = Database(tmp_path / "new" / "deep", db.schema_path)
    assert fresh.initialize() == ["a.db", "b.db"]
    assert (fresh.root / "b.db").read_text() == "id\n"
    fresh.add("a.db", {"id": "keep"})
    assert fresh.initialize() == []
    assert fresh.get("a.db", "keep", "id") == "keep"
    (fresh.root / "a.db").chmod(0o600)
    fresh.initialize()
    assert stat.S_IMODE((fresh.root / "a.db").stat().st_mode) == 0o600
    # A symlink or file in the way is refused before anything is written.
    other = Database(tmp_path / "other", db.schema_path)
    other.root.mkdir()
    (other.root / "b.db").symlink_to(other.root / "a.db")
    with pytest.raises(ValueError, match="Unsafe"):
        other.initialize()
    assert not (other.root / "a.db").exists()
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(OSError):
        Database(blocker / "sub", db.schema_path).initialize()
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        if os.geteuid() != 0:
            with pytest.raises(OSError):
                Database(ro, db.schema_path).initialize()
    finally:
        ro.chmod(0o700)


def test_lock_nesting_upgrade_and_timeout(shop):
    with shop.lock(True):
        with shop.lock(False):
            with shop.lock(True):
                shop.add("authors.db", {"id": "n1"})
    with shop.lock(False):
        with shop.lock(False):
            assert shop.get("authors.db", "n1", "id") == "n1"
        with pytest.raises(ValueError, match="upgrade"):
            with shop.lock(True):
                pass
    # A second descriptor on the same directory conflicts, as another process would.
    with shop.lock(True):
        other = Database(shop.root, shop.schema_path)
        with pytest.raises(TimeoutError):
            with other.lock(False, timeout=0.05):
                pass
        other.lock_timeout = 0.05
        with pytest.raises(TimeoutError):
            other.add("authors.db", {"id": "n2"})
    with shop.lock(False):
        with Database(shop.root, shop.schema_path).lock(False, timeout=0.05):
            pass  # shared locks coexist


def _worker(args):
    root, schema, prefix, n = args
    db = Database(root, schema)
    for i in range(n):
        db.add("authors.db", {"id": f"{prefix}{i}", "name": prefix})


def test_concurrent_writers_do_not_lose_records(shop):
    jobs = [(shop.root, shop.schema_path, p, 15) for p in "wxyz"]
    with multiprocessing.get_context("fork").Pool(4) as pool:
        pool.map(_worker, jobs)
    assert shop.count("authors.db") == 2 + 60
    assert shop.check() == []


def test_readers_see_consistent_tables_while_writing(shop):
    stop = threading.Event()
    errors = []

    def writer():
        db = Database(shop.root, shop.schema_path)
        for i in range(30):
            db.add_many("authors.db", [{"id": f"t{i}a"}, {"id": f"t{i}b"}])
        stop.set()

    def reader():
        db = Database(shop.root, shop.schema_path)
        while not stop.is_set():
            try:
                with db.lock(False):
                    assert len(list(db.read("authors.db"))) % 2 == 0
            except Exception as exc:  # pragma: no cover - only on failure
                errors.append(exc)
                return

    threads = [threading.Thread(target=reader) for _ in range(3)] + [threading.Thread(target=writer)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert not errors


def test_rows_helper_uses_stream_name(tmp_path, shop):
    with (shop.root / "authors.db").open() as stream:
        assert [r["id"] for r in rows(stream, shop.layouts["authors.db"])] == ["a1", "a2"]


def test_clone_config_is_independent(shop):
    clone = shop.clone_config()
    clone["tables"].clear()
    assert shop.config["tables"]
