import pytest

from query import Condition, aggregate, build_filter, cell_text, order, parse_where, render, window
from storage import Layout

CONFIG = {"delimiter": " | ", "tables": {"t.db": {
    "id": "text", "name": "text", "n": "int", "f": "float", "ok": "bool", "p": "port",
    "tags": "list", "d": "date"}}}
LAY = Layout(CONFIG, "t.db")
ROWS = [
    {"id": "1", "name": "alpha", "n": 3, "f": 1.5, "ok": True, "p": "80", "tags": ["x", "yy"], "d": "2026-01-01"},
    {"id": "2", "name": "beta", "n": None, "f": 2.5, "ok": False, "p": "9", "tags": [], "d": None},
    {"id": "3", "name": "", "n": 10, "f": None, "ok": None, "p": "700", "tags": ["y"], "d": "2025-05-05"},
]


def ids(where):
    test = build_filter(LAY, where)
    return [r["id"] for r in ROWS if test(r)]


@pytest.mark.parametrize("text,expected", [
    ("n=3", ["1"]), ("n!=3", ["2", "3"]), ("n>3", ["3"]), ("n>=3", ["1", "3"]),
    ("n<10", ["1"]), ("n<=10", ["1", "3"]), ("n=", ["2"]), ("n!=", ["1", "3"]),
    ("name~et", ["2"]), ("name!~a", ["3"]), ("name^=al", ["1"]), ("name$=ta", ["2"]),
    ("name=", ["3"]), ("name = beta", ["2"]), ("f>2", ["2"]), ("ok=true", ["1"]), ("ok=false", ["2"]),
    ("ok=", ["3"]), ("p>50", ["1", "3"]), ("p=9", ["2"]), ("p=", []),
    ("tags=x", ["1"]), ("tags!=x", ["2", "3"]), ("tags~y", ["1", "3"]), ("tags!~y", ["2"]),
    ("tags=", ["2"]), ("d>2025-12-31", ["1"]), ("d<2026-01-01", ["3"]), ("d=", ["2"]),
    ("n>=1", ["1", "3"]),
])
def test_conditions(text, expected):
    assert ids(text) == expected


def test_filter_forms():
    assert ids(None) == ["1", "2", "3"]
    assert ids({"n": 3}) == ["1"]
    assert ids(("n", ">", 3)) == ["3"]
    assert ids(lambda r: r["id"] == "2") == ["2"]
    assert ids(["n>0", lambda r: r["name"] != "alpha"]) == ["3"]
    assert ids([("ok", "=", True)]) == ["1"]


@pytest.mark.parametrize("bad", ["zzz=1", "n=abc", "ok=maybe", "tags>1", "no operator here", "=1"])
def test_bad_conditions(bad):
    with pytest.raises(ValueError):
        build_filter(LAY, bad)


def test_parse_where():
    assert parse_where("a >= 5") == ("a", ">=", "5")
    assert parse_where("a~b=c") == ("a", "~", "b=c")
    with pytest.raises(ValueError, match="Invalid condition"):
        parse_where("nothing")


def test_condition_direct():
    assert Condition(LAY, "n", "=", 3).test(ROWS[0])


def test_order_nulls_last_and_stable():
    assert [r["id"] for r in order(LAY, ROWS, ["n"])] == ["1", "3", "2"]
    assert [r["id"] for r in order(LAY, ROWS, ["-n"])] == ["3", "1", "2"]
    assert [r["id"] for r in order(LAY, ROWS, ["p"])] == ["2", "1", "3"]  # numeric port order
    assert [r["id"] for r in order(LAY, ROWS, ["name"])] == ["1", "2", "3"]
    assert [r["id"] for r in order(LAY, ROWS, None)] == ["1", "2", "3"]


def test_window():
    assert window([1, 2, 3], None, None) == [1, 2, 3]
    assert window([1, 2, 3], 1, 1) == [2]
    assert window([1, 2, 3], None, 2) == [3]
    with pytest.raises(ValueError):
        window([], None, -1)


def test_aggregates():
    assert aggregate(LAY, "sum", "p", ROWS) == 789
    assert aggregate(LAY, "avg", "n", ROWS) == 6.5
    assert aggregate(LAY, "max", "p", ROWS) == 700
    assert aggregate(LAY, "min", "d", ROWS) == "2025-05-05"
    assert aggregate(LAY, "count", None, ROWS) == 3
    assert aggregate(LAY, "count", "d", ROWS) == 2
    assert aggregate(LAY, "min", "f", []) is None


@pytest.mark.parametrize("func,field", [("bogus", "n"), ("sum", "name"), ("sum", "zzz"), ("max", "tags")])
def test_aggregate_errors(func, field):
    with pytest.raises(ValueError):
        aggregate(LAY, func, field, ROWS)


def test_cell_text():
    assert [cell_text(v) for v in (None, True, False, 5, 1.5, "s", ["a", "é"], {"k": 1})] == [
        "", "true", "false", "5", "1.5", "s", '["a", "é"]', '{"k": 1}']


def test_render_formats():
    rows = [{"a": "x,y", "b": None, "c": ["1"]}, {"a": "line\nbreak", "b": True, "c": []}]
    assert render(rows, ["a", "b", "c"], "jsonl").splitlines()[0] == '{"a": "x,y", "b": null, "c": ["1"]}'
    assert render([], ["a"], "jsonl") == ""
    assert render(rows[:1], ["a"], "json") == '[{"a": "x,y", "b": null, "c": ["1"]}]'
    assert render(rows, ["a", "b", "c"], "csv") == 'a,b,c\n"x,y",,"[""1""]"\n"line\nbreak",true,[]'
    assert render(rows[:1], ["a", "b"], "tsv") == "a\tb\nx,y\t"
    table = render(rows, ["a", "b"], "table").splitlines()
    assert table[0] == "a           | b" and table[1] == "------------+-----"
    assert table[2] == "x,y         |" and table[3] == "line\\nbreak | true"
    with pytest.raises(ValueError, match="Unknown format"):
        render(rows, ["a"], "xml")
