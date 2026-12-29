import json

import pytest

from storage import Layout, load_schema, parse_schema, validate_config


def layout(fields, sep=" <:_:> ", **extra):
    config = {"delimiter": sep, "tables": {"t.db": {"id": "text", **fields}}, **extra}
    return Layout(config, "t.db")


@pytest.mark.parametrize("sep", [" <:_:> ", " | ", "\t", "||", "aa", "é", "😀 ", "<<", "/"])
@pytest.mark.parametrize("text", [
    "plain", "a\nb", "a\r\nb", 'q"uote', "back\\slash", "ünï😀", "<:_:>", "x <:_:> y",
    " | ", "||", "aaa", "<<<", "\ta", "é é", "😀 😀 ", "//", "\\u003c"])
def test_prose_round_trips_with_any_separator(sep, text):
    lay = layout({"body": "prose"}, sep=sep)
    try:
        line = lay.encode({"id": "1", "body": text})
    except ValueError:
        return  # An ambiguous boundary may be rejected, never mangled.
    assert "\n" not in line
    assert lay.decode(line)["body"] == text


def test_prose_with_default_separator_matches_legacy_form():
    lay = layout({"body": "prose"})
    assert lay.encode({"id": "1", "body": "A\nB <:_:> C"}) == r"1 <:_:> A\nB \u003c:_:> C"


def test_prose_separator_starting_with_backslash_is_rejected_not_corrupted():
    lay = layout({"body": "prose"}, sep="\\n")
    with pytest.raises(ValueError):
        lay.encode({"id": "1", "body": "a\nb"})


def test_prose_requires_string():
    with pytest.raises(ValueError, match="Expected text"):
        layout({"body": "prose"}).encode({"id": "1", "body": 5})


def test_text_rejects_delimiter_and_newlines():
    lay = layout({"name": "text"})
    for bad in ("a <:_:> b", "a\nb", "a\rb", 5):
        with pytest.raises(ValueError):
            lay.encode({"id": "1", "name": bad})


@pytest.mark.parametrize("items", [[""], ["a::b"], [":a"], ["a:"], ["x <:_:> y"]])
def test_list_rejects_ambiguous_items(items):
    with pytest.raises(ValueError):
        layout({"tags": "list"}).encode({"id": "1", "tags": items})


def test_list_encodings_and_single_internal_colon():
    lay = layout({"tags": "list"})
    assert lay.encode({"id": "1"}).endswith(" <:_:> ::")
    assert lay.encode({"id": "1", "tags": ["one"]}).endswith(":one:")
    assert lay.decode(lay.encode({"id": "1", "tags": ["a:b", "c"]}))["tags"] == ["a:b", "c"]
    with pytest.raises(ValueError, match="Expected a list"):
        lay.encode({"id": "1", "tags": "x"})


def test_decode_errors():
    lay = layout({"tags": "list"})
    with pytest.raises(ValueError, match="Expected 2 fields"):
        lay.decode("1")
    with pytest.raises(ValueError, match="Malformed list"):
        lay.decode("1 <:_:> bad")
    with pytest.raises(ValueError, match="Empty id"):
        lay.decode(" <:_:> :a:")


def test_encode_validates_record_shape():
    lay = layout({})
    for bad in ("x", {}, {"id": ""}, {"id": 5}):
        with pytest.raises(ValueError):
            lay.encode(bad)
    with pytest.raises(ValueError, match="Unknown fields"):
        lay.encode({"id": "1", "zzz": 1})


def test_header_is_reserved():
    lay = layout({}, headers={"t.db": "id"})
    with pytest.raises(ValueError, match="reserved header"):
        lay.encode({"id": "id"})


def test_port():
    lay = layout({"p": "port"}, defaults={"t.db": {"p": 80}})
    assert lay.decode(lay.encode({"id": "1", "p": "0443"}))["p"] == "443"
    assert lay.decode(lay.encode({"id": "1"}))["p"] == "80"
    for bad in (0, 65536, "abc", "1.5", "٣"):
        with pytest.raises(ValueError):
            lay.encode({"id": "1", "p": bad})
    with pytest.raises(ValueError, match="port"):
        layout({"p": "port"}).encode({"id": "1"})


@pytest.mark.parametrize("kind,value,stored,decoded", [
    ("int", 5, "5", 5), ("int", "-7", "-7", -7), ("int", "+3", "3", 3),
    ("float", 1.5, "1.5", 1.5), ("float", 2, "2.0", 2.0), ("float", "0.25", "0.25", 0.25),
    ("bool", True, "true", True), ("bool", False, "false", False), ("bool", "true", "true", True),
    ("date", "2026-01-02", "2026-01-02", "2026-01-02"),
    ("datetime", "2026-01-02T03:04:05Z", "2026-01-02T03:04:05+00:00", "2026-01-02T03:04:05+00:00"),
    ("datetime", "2026-01-02T03:04:05", "2026-01-02T03:04:05", "2026-01-02T03:04:05"),
    ("int", None, "", None), ("float", "", "", None), ("bool", None, "", None),
    ("date", None, "", None)])
def test_typed_values(kind, value, stored, decoded):
    lay = layout({"v": kind})
    line = lay.encode({"id": "1", "v": value})
    assert line.endswith(" <:_:> " + stored)
    assert lay.decode(line)["v"] == decoded


@pytest.mark.parametrize("kind,bad", [
    ("int", True), ("int", 1.5), ("int", "1.5"), ("int", "x"), ("int", []),
    ("float", True), ("float", "x"), ("float", float("nan")), ("float", float("inf")), ("float", []),
    ("bool", "yes"), ("bool", 1), ("date", "2026-13-01"), ("date", 5), ("datetime", "nope")])
def test_typed_values_reject_bad_input(kind, bad):
    with pytest.raises(ValueError):
        layout({"v": kind}).encode({"id": "1", "v": bad})


def test_typed_cells_are_validated_on_decode():
    with pytest.raises(ValueError, match="v:"):
        layout({"v": "int"}).decode("1 <:_:> abc")


def test_references():
    config = {"delimiter": " | ", "tables": {
        "a.db": {"id": "text"}, "b.db": {"id": "text", "a": "ref:a.db", "many": "list:a.db"}}}
    lay = Layout(config, "b.db")
    assert lay.encode({"id": "1", "a": {"$ref": "a.db", "id": "x"}}) == "1 | x | ::"
    with pytest.raises(ValueError, match="Incorrect reference"):
        lay.encode({"id": "1", "a": {"$ref": "b.db", "id": "x"}})
    assert lay.targets == {"a": "a.db", "many": "a.db"}


def test_required_and_unique_and_defaults():
    lay = layout({"a": "text", "b": "list"}, required={"t.db": ["a", "b"]},
                 unique={"t.db": ["a", ["a", "b"]]}, defaults={"t.db": {"a": "d"}})
    assert lay.required == ["a", "b"] and lay.unique == [("a",), ("a", "b")]
    with pytest.raises(ValueError, match="Missing required"):
        lay.encode({"id": "1"})


@pytest.mark.parametrize("config,message", [
    ([], "JSON object"),
    ({"delimiter": "", "tables": {}}, "delimiter"),
    ({"delimiter": "\n", "tables": {}}, "delimiter"),
    ({"delimiter": "|"}, "tables"),
    ({"delimiter": "|", "tables": {}}, "tables"),
    ({"delimiter": "|", "tables": {"../x": {"id": "text"}}}, "Invalid table name"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "aliases": []}, "aliases"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "aliases": {"x.y": "a"}}, "Invalid alias"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "aliases": {"": "a"}}, "Invalid alias"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "aliases": {"x": "nope"}}, "unknown table"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}, "b": {"id": "text"}}, "aliases": {"a": "b"}}, "conflicts"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "enforce_references": "yes"}, "enforce_references"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "defaults": []}, "'defaults' must be an object"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "defaults": {"zzz": {}}}, "unknown table"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "headers": {"a": 5}}, "Invalid header"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "on_delete": {"a": []}}, "must be an object"),
    ({"delimiter": "|", "tables": {"a": {"id": "text"}}, "on_delete": {"a": {"id": "cascade"}}}, "reference field"),
])
def test_validate_config_rejects(config, message):
    with pytest.raises(ValueError, match=message):
        validate_config(config)


def test_validate_config_messages():
    base = {"delimiter": "|", "tables": {"a.db": {"id": "text", "r": "ref:a.db"}}}
    validate_config({**base, "on_delete": {"a.db": {"r": "cascade"}}})
    with pytest.raises(ValueError, match="must be one of"):
        validate_config({**base, "on_delete": {"a.db": {"r": "explode"}}})
    with pytest.raises(ValueError, match="Invalid alias"):
        validate_config({**base, "aliases": {"a.b": "a.db"}})


@pytest.mark.parametrize("fields,extra,message", [
    ({"id": "int"}, {}, "needs a text id"),
    ([], {}, "needs a text id"),
    ({"id": "text", "": "text"}, {}, "Invalid field name"),
    ({"id": "text", "a.b": "text"}, {}, "Invalid field name"),
    ({"id": "text", "x": "nonsense"}, {}, "Invalid field type"),
    ({"id": "text", "x": 5}, {}, "Invalid field type"),
    ({"id": "text", "x": "ref:missing.db"}, {}, "Invalid field type"),
    ({"id": "text", "x": "text"}, {"defaults": {"t.db": {"zzz": "1"}}}, "unknown or id"),
    ({"id": "text", "x": "text"}, {"defaults": {"t.db": {"id": "1"}}}, "unknown or id"),
    ({"id": "text", "x": "int"}, {"defaults": {"t.db": {"x": "bad"}}}, "Invalid default"),
    ({"id": "text", "x": "text"}, {"defaults": {"t.db": []}}, "must be a dict"),
    ({"id": "text", "x": "text"}, {"required": {"t.db": ["nope"]}}, "unknown field"),
    ({"id": "text", "x": "text"}, {"required": {"t.db": "x"}}, "must be a list"),
    ({"id": "text", "x": "text"}, {"unique": {"t.db": [[]]}}, "Invalid unique"),
    ({"id": "text", "x": "text"}, {"unique": {"t.db": [5]}}, "Invalid unique"),
    ({"id": "text", "x": "text"}, {"auto_id": {"t.db": "random"}}, "auto_id"),
])
def test_layout_rejects(fields, extra, message):
    config = {"delimiter": "|", "tables": {"t.db": fields}, **extra}
    with pytest.raises(ValueError, match=message):
        Layout(config, "t.db")


def test_layout_rejects_bad_delimiter_and_unknown_table():
    with pytest.raises(ValueError, match="delimiter"):
        Layout({"delimiter": 5, "tables": {}}, "x")
    with pytest.raises(ValueError, match="Unknown table"):
        Layout({"delimiter": "|", "tables": {}}, "x")


def test_parse_schema_reports_source_and_duplicate_keys(tmp_path):
    with pytest.raises(ValueError, match="my.json: Duplicate key 'id'"):
        parse_schema('{"delimiter": "|", "tables": {"a": {"id": "text", "id": "text"}}}', "my.json")
    with pytest.raises(ValueError, match="my.json"):
        parse_schema("{not json", "my.json")
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"delimiter": "|", "tables": {"a": {"id": "text"}}}))
    assert load_schema(path)["tables"] == {"a": {"id": "text"}}
