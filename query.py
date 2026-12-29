"""Filtering, ordering, aggregation and rendering of decoded records."""
import csv
import io
import json
import re

if __package__:
    from .storage import base_of, is_empty
else:
    from storage import base_of, is_empty

WHERE = re.compile(r"\s*([^\s=!<>~^$]+)\s*(!=|<=|>=|\^=|\$=|!~|=|<|>|~)(.*)", re.S)
NUMERIC = ("int", "float", "port")
FORMATS = ("json", "jsonl", "csv", "tsv", "table")
FUNCTIONS = ("count", "sum", "avg", "min", "max")


def parse_where(text):
    match = WHERE.fullmatch(text)
    if not match:
        raise ValueError(f"Invalid condition {text!r}. Use FIELD OP VALUE, for example title~tide")
    field, op, value = match.groups()
    return field, op, value.strip()


def number_or_none(kind, value):
    if is_empty(value):
        return None
    return int(value) if kind in ("int", "port") else float(value)


class Condition:
    """One comparison of a field with a value, coerced to the field's type."""

    def __init__(self, layout, field, op, value):
        if field not in layout.fields:
            raise ValueError(f"Unknown field {field!r} in {layout.table}")
        self.field, self.op = field, op
        self.base = base_of(layout.fields[field])
        self.is_list = self.base == "list"
        if self.is_list and op not in ("=", "!=", "~", "!~"):
            raise ValueError(f"Operator {op} is not supported for list field {field!r}")
        if not isinstance(value, str):
            self.expected = value
        elif self.base in NUMERIC:
            try:
                self.expected = number_or_none(self.base, value)
            except ValueError:
                raise ValueError(f"Expected a number for {field!r}, got {value!r}") from None
        elif self.base == "bool":
            if value not in ("", "true", "false"):
                raise ValueError(f"Expected true or false for {field!r}")
            self.expected = None if value == "" else value == "true"
        else:
            self.expected = value

    def actual(self, record):
        value = record[self.field]
        return int(value) if self.base == "port" and value != "" else value

    def test(self, record):
        actual, expected, op = self.actual(record), self.expected, self.op
        if self.is_list:
            hit = (not actual) if expected in ("", None) else (
                expected in actual if op in ("=", "!=") else any(expected in item for item in actual))
            return hit if op in ("=", "~") else not hit
        if op in ("=", "!="):
            hit = (is_empty(actual) and is_empty(expected)) or actual == expected
            return hit if op == "=" else not hit
        if op in ("~", "!~", "^=", "$="):
            text = "" if actual is None else str(actual)
            needle = "" if expected is None else str(expected)
            hit = {"~": needle in text, "!~": needle not in text,
                   "^=": text.startswith(needle), "$=": text.endswith(needle)}[op]
            return hit
        if actual is None or actual == "" or expected is None:
            return False
        return {"<": actual < expected, "<=": actual <= expected,
                ">": actual > expected, ">=": actual >= expected}[op]


def build_filter(layout, where):
    """Turn WHERE into one predicate. Accepts strings, tuples, a dict or callables."""
    if where is None:
        return lambda record: True
    if isinstance(where, dict):
        where = [(field, "=", value) for field, value in where.items()]
    elif isinstance(where, (str, tuple)) or callable(where):
        where = [where]
    tests = []
    for item in where:
        if callable(item):
            tests.append(item)
            continue
        field, op, value = parse_where(item) if isinstance(item, str) else item
        tests.append(Condition(layout, field, op, value).test)
    return lambda record: all(test(record) for test in tests)


def sort_key(layout, field):
    kind = base_of(layout.fields[field])
    if kind == "port":
        return lambda value: int(value)
    return lambda value: value


def order(layout, rows, order_by):
    for spec in reversed(order_by or []):
        field, desc = (spec[1:], True) if spec.startswith("-") else (spec, False)
        if field not in layout.fields:
            raise ValueError(f"Unknown field {field!r} in {layout.table}")
        key = sort_key(layout, field)
        present = [row for row in rows if not is_empty(row[field])]
        blank = [row for row in rows if is_empty(row[field])]
        present.sort(key=lambda row: key(row[field]), reverse=desc)
        rows = present + blank
    return rows


def window(rows, limit, offset):
    if offset is not None and offset < 0 or limit is not None and limit < 0:
        raise ValueError("limit and offset cannot be negative")
    start = offset or 0
    return rows[start:] if limit is None else rows[start:start + limit]


def project(layout, rows, fields):
    if not fields:
        return rows
    for field in fields:
        if field not in layout.fields:
            raise ValueError(f"Unknown field {field!r} in {layout.table}")
    return [{field: row[field] for field in fields} for row in rows]


def aggregate(layout, func, field, rows):
    if func not in FUNCTIONS:
        raise ValueError(f"Unknown function {func!r}. Use one of {', '.join(FUNCTIONS)}")
    if func == "count" and field is None:
        return len(rows)
    if field not in layout.fields:
        raise ValueError(f"Unknown field {field!r} in {layout.table}")
    kind = base_of(layout.fields[field])
    values = [row[field] for row in rows if not is_empty(row[field])]
    if func == "count":
        return len(values)
    if func in ("sum", "avg") and kind not in NUMERIC:
        raise ValueError(f"{func} needs a numeric field, not {layout.fields[field]!r}")
    if kind == "list" or kind.startswith("ref"):
        raise ValueError(f"{func} is not supported for {layout.fields[field]!r}")
    if kind == "port":
        values = [int(value) for value in values]
    if not values:
        return None
    if func == "sum":
        return sum(values)
    if func == "avg":
        return sum(values) / len(values)
    return min(values) if func == "min" else max(values)


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render(rows, columns, fmt):
    """Return rows as text in one of FORMATS."""
    if fmt == "jsonl":
        return "\n".join(json.dumps(row, ensure_ascii=False, allow_nan=False) for row in rows)
    if fmt == "json":
        return json.dumps(rows, ensure_ascii=False, allow_nan=False)
    if fmt in ("csv", "tsv"):
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter="," if fmt == "csv" else "\t", lineterminator="\n")
        writer.writerow(columns)
        writer.writerows([cell_text(row.get(column)) for column in columns] for row in rows)
        return buffer.getvalue().rstrip("\n")
    if fmt == "table":
        grid = [[cell_text(row.get(column)).replace("\n", "\\n") for column in columns] for row in rows]
        widths = [max([len(column)] + [len(line[i]) for line in grid]) for i, column in enumerate(columns)]
        lines = [" | ".join(text.ljust(width) for text, width in zip(columns, widths)).rstrip(),
                 "-+-".join("-" * width for width in widths)]
        lines += [" | ".join(text.ljust(width) for text, width in zip(line, widths)).rstrip()
                  for line in grid]
        return "\n".join(lines)
    raise ValueError(f"Unknown format {fmt!r}. Use one of {', '.join(FORMATS)}")
