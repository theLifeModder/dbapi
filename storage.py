"""Encode and decode one fixed-order table, preserving spaces in values."""

import json
import math
import re
from datetime import date, datetime

SIMPLE = ("text", "list", "port", "prose", "int", "float", "bool", "date", "datetime")
TYPED = ("int", "float", "bool", "date", "datetime")
TABLE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
INTEGER = re.compile(r"[+-]?[0-9]+")
POLICIES = ("restrict", "cascade", "set_null")
AUTO_IDS = ("uuid", "increment")
SECTIONS = ("defaults", "headers", "required", "unique", "auto_id", "on_delete")


def base_of(kind):
    return kind.partition(":")[0]


def is_empty(value):
    return value is None or value == "" or value == []


def check_delimiter(sep):
    if not isinstance(sep, str) or not sep or "\r" in sep or "\n" in sep:
        raise ValueError("Invalid field delimiter")


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate key {key!r}")
        result[key] = value
    return result


def parse_schema(text, source="schema"):
    """Parse and validate schema JSON, naming the source in every error."""
    try:
        config = json.loads(text, object_pairs_hook=_no_duplicates)
        validate_config(config)
    except ValueError as exc:
        raise ValueError(f"{source}: {exc}") from exc
    return config


def load_schema(path):
    return parse_schema(path.read_text(encoding="utf-8"), path)


def validate_config(config):
    """Check the parts of a schema that span tables. Layout checks one table."""
    if not isinstance(config, dict):
        raise ValueError("Schema must be a JSON object")
    check_delimiter(config.get("delimiter"))
    tables = config.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValueError("Schema needs a nonempty 'tables' object")
    for name in tables:
        if not TABLE_NAME.fullmatch(name):
            raise ValueError(f"Invalid table name {name!r}")
    aliases = config.get("aliases", {})
    if not isinstance(aliases, dict):
        raise ValueError("'aliases' must be an object")
    for alias, target in aliases.items():
        if not alias or "." in alias:
            raise ValueError(f"Invalid alias {alias!r}: use a nonempty name without dots")
        if target not in tables:
            raise ValueError(f"Alias {alias!r} names unknown table {target!r}")
        if alias in tables and alias != target:
            raise ValueError(f"Alias {alias!r} conflicts with another table's filename")
    if not isinstance(config.get("enforce_references", False), bool):
        raise ValueError("'enforce_references' must be true or false")
    for section in SECTIONS:
        value = config.get(section, {})
        if not isinstance(value, dict):
            raise ValueError(f"'{section}' must be an object keyed by table filename")
        for name in value:
            if name not in tables:
                raise ValueError(f"'{section}' names unknown table {name!r}")
    for table, header in config.get("headers", {}).items():
        if not isinstance(header, str) or "\n" in header or "\r" in header:
            raise ValueError(f"Invalid header for {table}")
    for table, fields in config.get("on_delete", {}).items():
        if not isinstance(fields, dict):
            raise ValueError(f"'on_delete' for {table} must be an object")
        for field, policy in fields.items():
            kind = tables[table].get(field) if isinstance(tables[table], dict) else None
            if not isinstance(kind, str) or base_of(kind) not in ("ref", "list") or ":" not in kind:
                raise ValueError(f"on_delete {table}/{field} must name a reference field")
            if policy not in POLICIES:
                raise ValueError(f"on_delete {table}/{field} must be one of {', '.join(POLICIES)}")


class Layout:
    def __init__(self, config, table):
        self.table = table
        self.sep = config.get("delimiter")
        check_delimiter(self.sep)
        tables = config.get("tables")
        if not isinstance(tables, dict) or table not in tables:
            raise ValueError(f"Unknown table {table!r}")
        self.fields = tables[table]
        if not isinstance(self.fields, dict) or self.fields.get("id") != "text":
            raise ValueError(f"{table} needs a text id")
        self.header = config.get("headers", {}).get(table)
        self.targets = {}
        for name, kind in self.fields.items():
            if not name or "." in name:
                raise ValueError(f"Invalid field name {name!r} in {table}")
            if kind in SIMPLE:
                continue
            base, _, target = kind.partition(":") if isinstance(kind, str) else ("", "", "")
            if base not in ("list", "ref") or target not in tables:
                raise ValueError(f"Invalid field type {kind!r} for {table}/{name}")
            self.targets[name] = target
        self.defaults = self._section(config, "defaults", dict)
        for name, value in self.defaults.items():
            if name not in self.fields or name == "id":
                raise ValueError(f"Default for unknown or id field {name!r} in {table}")
            try:
                self.pack(self.fields[name], value)
            except ValueError as exc:
                raise ValueError(f"Invalid default for {table}/{name}: {exc}") from exc
        self.required = self._names(self._section(config, "required", list), "required")
        self.unique = [tuple(group) for group in self._groups(self._section(config, "unique", list))]
        self.auto_id = config.get("auto_id", {}).get(table)
        if self.auto_id not in (None, *AUTO_IDS):
            raise ValueError(f"auto_id for {table} must be one of {', '.join(AUTO_IDS)}")
        self.on_delete = config.get("on_delete", {}).get(table, {})

    def _section(self, config, name, kind):
        value = config.get(name, {}).get(self.table, kind())
        if not isinstance(value, kind):
            raise ValueError(f"'{name}' for {self.table} must be a {kind.__name__}")
        return value

    def _names(self, names, label):
        for name in names:
            if name not in self.fields:
                raise ValueError(f"{label} names unknown field {name!r} in {self.table}")
        return list(names)

    def _groups(self, entries):
        groups = []
        for entry in entries:
            group = [entry] if isinstance(entry, str) else entry
            if not isinstance(group, list) or not group:
                raise ValueError(f"Invalid unique entry for {self.table}")
            groups.append(self._names(group, "unique"))
        return groups

    def blank(self, kind):
        base = base_of(kind)
        if base == "list":
            return []
        return None if base in TYPED else ""

    def text(self, value):
        if not isinstance(value, str) or self.sep in value or "\n" in value or "\r" in value:
            raise ValueError("Expected text without a field delimiter or line break")
        return value

    def pack_prose(self, value):
        if not isinstance(value, str):
            raise ValueError("Expected text")
        encoded = json.dumps(value, ensure_ascii=False)[1:-1]
        # Escape the first character of the delimiter's non-space core as a JSON
        # \u sequence wherever it occurs, so any separator survives. Decoding
        # needs no change. The default separator yields the original
        # \u003c:_:> form.
        core = self.sep.strip() or self.sep
        escape = json.dumps(core[0])[1:-1]
        if escape == core[0]:
            escape = "".join(f"\\u{unit:04x}" for unit in _utf16(core[0]))
        # A leading backslash or quote cannot be escaped safely; the boundary
        # check in encode() rejects such values instead.
        if core[0] not in '\\"':
            for _ in range(len(encoded) + 1):
                if core not in encoded:
                    break
                encoded = encoded.replace(core, escape + core[1:])
        return encoded

    def pack_typed(self, base, value):
        if value is None or value == "":
            return ""
        if base == "int":
            if isinstance(value, bool) or not (isinstance(value, int) or (
                    isinstance(value, str) and value.isascii() and INTEGER.fullmatch(value))):
                raise ValueError("Expected an integer")
            return str(int(value))
        if base == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ValueError("Expected a number")
            try:
                number = float(value)
            except ValueError:
                raise ValueError("Expected a number") from None
            if not math.isfinite(number):
                raise ValueError("Expected a finite number")
            return repr(number)
        if base == "bool":
            if isinstance(value, bool):
                return "true" if value else "false"
            if value in ("true", "false"):
                return value
            raise ValueError("Expected true or false")
        if not isinstance(value, str):
            raise ValueError(f"Expected an ISO {base} string")
        try:
            if base == "date":
                return date.fromisoformat(value).isoformat()
            return datetime.fromisoformat(re.sub(r"Z$", "+00:00", value)).isoformat()
        except ValueError:
            raise ValueError(f"Expected an ISO {base} string") from None

    def pack(self, kind, value):
        base = base_of(kind)
        if base == "port":
            value = str(value)
            if not (value.isascii() and value.isdecimal() and 1 <= int(value) <= 65535):
                raise ValueError("Expected port from 1 to 65535")
            return str(int(value))
        if base in TYPED:
            return self.pack_typed(base, value)
        if base == "prose":
            return self.pack_prose(value)
        if base == "list":
            if not isinstance(value, list):
                raise ValueError("Expected a list")
            for item in value:
                if not self.text(item) or "::" in item or item.startswith(":") or item.endswith(":"):
                    raise ValueError("Ambiguous or empty list item")
            return ":" + "::".join(value) + ":"
        if base == "ref" and isinstance(value, dict):
            if set(value) != {"$ref", "id"} or value["$ref"] != kind[4:]:
                raise ValueError("Incorrect reference target")
            value = value["id"]
        return self.text(value)

    def convert(self, base, cell):
        if cell == "":
            return None
        if base == "int":
            return int(cell)
        if base == "float":
            return float(cell)
        if base == "bool":
            return cell == "true"
        return cell

    def encode(self, obj):
        if not isinstance(obj, dict) or not obj.get("id"):
            raise ValueError("Expected a record with a nonempty string id")
        extra = obj.keys() - self.fields.keys()
        if extra:
            raise ValueError(f"Unknown fields: {sorted(extra)}")
        cells = []
        for name, kind in self.fields.items():
            default = self.defaults.get(name, self.blank(kind))
            try:
                cells.append(self.pack(kind, obj.get(name, default)))
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
        missing = [name for name in self.required
                   if cells[list(self.fields).index(name)] in ("", "::")]
        if missing:
            raise ValueError(f"Missing required fields: {missing}")
        line = self.sep.join(cells)
        if line.split(self.sep) != cells or line == self.header:
            raise ValueError("Ambiguous field boundary or reserved header")
        return line

    def decode(self, line):
        cells = line.rstrip("\r\n").split(self.sep)
        if len(cells) != len(self.fields):
            raise ValueError(f"Expected {len(self.fields)} fields, found {len(cells)}")
        obj = {}
        for (name, kind), cell in zip(self.fields.items(), cells):
            base = base_of(kind)
            if base == "list":
                if len(cell) < 2 or not cell.startswith(":") or not cell.endswith(":"):
                    raise ValueError(f"Malformed list in {name}")
                items = [] if cell == "::" else cell[1:-1].split("::")
                self.pack(kind, items)
                obj[name] = items
            elif base == "prose":
                obj[name] = json.loads('"' + cell + '"')
            elif base == "port":
                obj[name] = self.pack(kind, cell)
            elif base in TYPED:
                try:
                    obj[name] = self.convert(base, self.pack_typed(base, cell))
                except ValueError as exc:
                    raise ValueError(f"{name}: {exc}") from exc
            else:
                obj[name] = cell
        if not obj["id"]:
            raise ValueError("Empty id")
        return obj


def _utf16(char):
    data = char.encode("utf-16-be")
    return [int.from_bytes(data[i:i + 2], "big") for i in range(0, len(data), 2)]
