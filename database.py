"""Database engine shared by the CLI and Python callers."""
import copy
import fcntl
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from .query import aggregate, build_filter, order, project, window
    from .storage import Layout, is_empty, load_schema, validate_config
    from .table import TableFile
else:
    from query import aggregate, build_filter, order, project, window
    from storage import Layout, is_empty, load_schema, validate_config
    from table import TableFile


def rows(stream, layout):
    for number, line in enumerate(stream, 1):
        if not line.strip() or (number == 1 and line.rstrip("\r\n") == layout.header):
            continue
        try:
            yield layout.decode(line)
        except ValueError as exc:
            raise ValueError(f"{stream.name}:{number}: {exc}") from exc


class Database:
    def __init__(self, root, schema):
        self.root = Path(root)
        self.schema_path = Path(schema)
        self.lock_timeout = None
        self._local = threading.local()
        self.configure(load_schema(self.schema_path))

    def configure(self, config):
        """Install a validated schema. Raises before changing any state."""
        validate_config(config)
        layouts = {name: Layout(config, name) for name in config["tables"]}
        self.config = config
        self.aliases = config.get("aliases", {})
        self.layouts = layouts
        self.enforce = config.get("enforce_references", False)

    def resolve(self, name):
        table = self.aliases.get(name, name)
        if table not in self.layouts:
            raise ValueError(f"Unknown table {name!r}")
        return table

    def open_table_path(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
            raise ValueError(f"Invalid table name {name!r}")
        path = self.root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Unsafe table {name!r}")
        return path

    # -- locking and atomic writes -------------------------------------------------

    @contextmanager
    def lock(self, write, timeout=None):
        """Hold a shared or exclusive lock. Nesting inside a compatible lock is free."""
        held = getattr(self._local, "mode", None)
        if held == "w" or (held == "r" and not write):
            yield
            return
        if held == "r":
            raise ValueError("Cannot upgrade a shared lock to an exclusive lock")
        # Lock the stable directory inode across atomic table replacements.
        fd = os.open(self.root, os.O_RDONLY)
        try:
            self._flock(fd, write, self.lock_timeout if timeout is None else timeout)
            self._local.mode = "w" if write else "r"
            try:
                yield
            finally:
                self._local.mode = None
        finally:
            os.close(fd)

    @staticmethod
    def _flock(fd, write, timeout):
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        if timeout is None:
            fcntl.flock(fd, mode)
            return
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for the database lock") from None
                time.sleep(0.01)

    @contextmanager
    def transaction(self):
        """Run several writes under one exclusive lock and undo them all on failure."""
        with self.lock(True):
            if getattr(self._local, "journal", None) is not None:
                yield
                return
            self._local.journal = {}
            try:
                yield
            except BaseException:
                self._rollback()
                raise
            finally:
                self._local.journal = None

    def _rollback(self):
        for path, original in self._local.journal.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                self.write_bytes(path, original, journal=False)

    def write_bytes(self, path, data, journal=True):
        """Atomically replace path, keeping its permission bits when it exists."""
        record = getattr(self._local, "journal", None)
        if journal and record is not None and path not in record:
            record[path] = path.read_bytes() if path.exists() else None
        temp = tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False)
        try:
            with temp:
                if path.exists():
                    os.fchmod(temp.fileno(), path.stat().st_mode & 0o777)
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, path)
            self._sync_directory(path.parent)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def remove_file(self, path):
        """Delete a file, remembering its content so a failed transaction restores it."""
        record = getattr(self._local, "journal", None)
        if record is not None and path not in record:
            record[path] = path.read_bytes()
        path.unlink()

    @staticmethod
    def _sync_directory(directory):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        except OSError:  # pragma: no cover - some filesystems refuse directory sync
            pass
        finally:
            os.close(fd)

    def replace_lines(self, path, lines):
        text = "\n".join(lines) + ("" if not lines or lines[-1] == "" else "\n")
        self.write_bytes(path, text.encode("utf-8"))

    def load(self, table):
        return TableFile(self.open_table_path(table), self.layouts[table])

    # -- reading -------------------------------------------------------------------

    def read(self, table):
        with self.open_table_path(table).open(encoding="utf-8") as stream:
            yield from rows(stream, self.layouts[table])

    def lookup(self, table, key):
        for row in self.read(table):
            if row["id"] == key:
                return row
        raise ValueError(f"No record {key!r} in {table}")

    def exists(self, table, key):
        with self.lock(False):
            return bool(self.load(table).positions(key))

    def related(self, target, ids):
        # Scan once and return results in the order of the stored list.
        if not ids:
            return []
        wanted = set(ids)
        found = {r["id"]: r for r in self.read(target) if r["id"] in wanted}
        for key in ids:
            if key not in found:
                raise ValueError(f"No record {key!r} in {target}")
        return [found[key] for key in ids]

    def follow(self, table, record, parts):
        if not parts:
            return record
        field, *rest = parts
        layout = self.layouts[table]
        if field in record:
            value = record[field]
            if not rest:
                return value
            if field in layout.targets and isinstance(value, str):
                if not value:
                    raise ValueError(f"Cannot traverse empty reference {table}/{field}")
                target = layout.targets[field]
                return self.follow(target, self.lookup(target, value), rest)
            if field not in layout.targets or not isinstance(value, list):
                raise ValueError(f"Cannot traverse {table}/{field}")
            target = layout.targets[field]
            return [self.follow(target, row, rest) for row in self.related(target, value)]

        # Type paths alternate between a related type and one of its member IDs.
        target = self.aliases.get(field)
        column = next((k for k, v in layout.targets.items() if v == target), None)
        if column is None:
            raise ValueError(f"Unknown field or relation {field!r} in {table}")
        ids = record[column]
        if not isinstance(ids, list):
            ids = [ids] if ids else []
        if not rest:
            return self.related(target, ids)
        key, *tail = rest
        if key not in ids:
            raise ValueError(f"{key!r} is not a member of {table}/{record['id']}")
        return self.follow(target, self.lookup(target, key), tail)

    def get(self, table, key, path):
        with self.lock(False):
            return self.follow(table, self.lookup(table, key), path.split(".") if path else [])

    def query(self, path):
        parts = path.split(".")
        if parts.pop(0) != "objects" or "" in parts:
            raise ValueError("Expected objects[.TYPE[.ID[.PATH]]]")
        with self.lock(False):
            if not parts:
                return {name: list(self.read(name)) for name in self.layouts}
            table = self.resolve(parts.pop(0))
            if not parts:
                return list(self.read(table))
            return self.follow(table, self.lookup(table, parts[0]), parts[1:])

    def find(self, table, where=None, order_by=None, limit=None, offset=None,
             fields=None, expand=None):
        """Return matching records. WHERE takes 'field=value' strings, tuples, a dict or callables."""
        layout = self.layouts[table]
        test = build_filter(layout, where)
        with self.lock(False):
            found = order(layout, [row for row in self.read(table) if test(row)], order_by)
            found = window(found, limit, offset)
            if expand:
                found = self._expand(layout, found, expand)
        return project(layout, found, fields)

    def _expand(self, layout, found, names):
        cache = {}
        for name in names:
            if name not in layout.targets:
                raise ValueError(f"Cannot expand {name!r}: not a reference field in {layout.table}")
            cache[name] = {r["id"]: r for r in self.read(layout.targets[name])}
        result = []
        for row in found:
            row = dict(row)
            for name in names:
                value, index = row[name], cache[name]
                keys = value if isinstance(value, list) else [value] if value else []
                for key in keys:
                    if key not in index:
                        raise ValueError(f"No record {key!r} in {layout.targets[name]}")
                if isinstance(value, list):
                    row[name] = [index[key] for key in value]
                else:
                    row[name] = index[value] if value else None
            result.append(row)
        return result

    def count(self, table, where=None):
        return len(self.find(table, where))

    def distinct(self, table, field, where=None):
        if field not in self.layouts[table].fields:
            raise ValueError(f"Unknown field {field!r} in {table}")
        seen = []
        for row in self.find(table, where):
            values = row[field] if isinstance(row[field], list) else [row[field]]
            seen += [v for v in values if not is_empty(v) and v not in seen]
        return seen

    def aggregate(self, table, func, field=None, where=None):
        return aggregate(self.layouts[table], func, field, self.find(table, where))

    # -- writing -------------------------------------------------------------------

    def add(self, table, obj):
        """Insert one record under its own exclusive lock and return it as stored."""
        with self.lock(True):
            return self._write(table, [obj], replace=False)[0]

    def add_many(self, table, objs):
        """Insert several records atomically with one rewrite of the table."""
        with self.transaction():
            return self._write(table, list(objs), replace=False)

    def save_locked(self, table, obj, replace=False):
        """Caller holds the directory lock. Preserve headers and untouched rows."""
        return self._write(table, [obj], replace)[0]

    def upsert(self, table, obj):
        with self.lock(True):
            return self._write(table, [obj], replace=True)[0]

    def upsert_many(self, table, objs):
        with self.transaction():
            return self._write(table, list(objs), replace=True)

    def batch(self, operations):
        """Run add/put/update/delete operations as one atomic transaction."""
        if not isinstance(operations, list):
            raise ValueError("Expected a list of operations")
        results = []
        with self.transaction():
            for number, op in enumerate(operations, 1):
                try:
                    results.append(self._operation(op))
                except (ValueError, KeyError) as exc:
                    raise ValueError(f"operation {number}: {exc}") from exc
        return results

    def _operation(self, op):
        if not isinstance(op, dict) or "table" not in op:
            raise ValueError("Expected an object with op and table")
        table, kind = self.resolve(op["table"]), op.get("op")
        if kind == "add":
            return self.add(table, op["record"])
        if kind == "put":
            return self.upsert(table, op["record"])
        if kind == "update":
            return self.update(table, op["id"], op["changes"])
        if kind == "delete":
            return self.delete(table, op["id"])
        raise ValueError(f"Unknown op {kind!r}. Use add, put, update or delete")

    def _write(self, table, objs, replace):
        tf = self.load(table)
        cache = {}
        stored = [self._store(tf, obj, replace, cache) for obj in objs]
        tf.save(self)
        return stored

    @staticmethod
    def _generate_id(tf):
        if tf.layout.auto_id == "uuid":
            return uuid.uuid4().hex
        numbers = [int(key) for key in tf.index if key.isascii() and key.isdecimal()]
        return str(max(numbers, default=0) + 1)

    def _store(self, tf, obj, replace, cache):
        """Insert or replace one record in memory after checking every constraint."""
        layout = tf.layout
        if isinstance(obj, dict) and not obj.get("id") and layout.auto_id:
            obj = {**obj, "id": self._generate_id(tf)}
        record = layout.decode(layout.encode(obj))
        found = tf.positions(record["id"])
        if found and (len(found) > 1 or not replace):
            raise ValueError(f"Duplicate id {record['id']!r} in {layout.table}")
        self._check_unique(tf, record, found)
        self._check_references(tf, record, cache)
        if found:
            tf.set(found[0], record)
        else:
            tf.add(record)
        return record

    @staticmethod
    def _check_unique(tf, record, ignore):
        skip = set(ignore)
        for group in tf.layout.unique:
            key = [record[name] for name in group]
            if any(is_empty(value) for value in key):
                continue
            for position, (_, other) in enumerate(tf.rows):
                if position not in skip and [other[name] for name in group] == key:
                    raise ValueError(
                        f"Duplicate value for unique field(s) {', '.join(group)} in {tf.layout.table}")

    def _check_references(self, tf, record, cache):
        if not self.enforce:
            return
        for field, target in tf.layout.targets.items():
            value = record[field]
            wanted = value if isinstance(value, list) else [value] if value else []
            if not wanted:
                continue
            if target not in cache:
                cache[target] = {r["id"] for r in self.load(target).records()}
            known = cache[target] | ({record["id"]} if target == tf.layout.table else set())
            for key in wanted:
                if key not in known:
                    raise ValueError(
                        f"No record {key!r} in {target} (referenced by {tf.layout.table}/{field})")

    def update(self, table, key, changes):
        """Merge CHANGES into one existing record and return the result."""
        if not isinstance(changes, dict):
            raise ValueError("Expected an object of field changes")
        if changes.get("id", key) != key:
            raise ValueError("Cannot change a record id")
        with self.lock(True):
            tf = self.load(table)
            found = tf.positions(key)
            if not found:
                raise ValueError(f"No record {key!r} in {table}")
            record = self._store(tf, {**tf.rows[found[0]][1], **changes}, True, {})
            tf.save(self)
            return record

    def update_where(self, table, where, changes):
        """Apply CHANGES to every matching record in one write. Return the count."""
        if not isinstance(changes, dict) or "id" in changes:
            raise ValueError("Expected an object of field changes without an id")
        with self.transaction():
            tf = self.load(table)
            test, cache = build_filter(tf.layout, where), {}
            matched = [record for record in tf.records() if test(record)]
            for record in matched:
                self._store(tf, {**record, **changes}, True, cache)
            if matched:
                tf.save(self)
            return len(matched)

    def delete(self, table, key):
        """Delete one record, applying on_delete rules. Return how many rows went."""
        with self.transaction():
            return self._delete(table, [key], strict=True)

    def delete_where(self, table, where=None):
        with self.transaction():
            test = build_filter(self.layouts[table], where)
            return self._delete(table, [r["id"] for r in self.read(table) if test(r)], strict=False)

    def truncate(self, table):
        return self.delete_where(table)

    def _delete(self, table, keys, strict):
        tf = self.load(table)
        doomed = list(dict.fromkeys(keys))
        missing = [key for key in doomed if not tf.positions(key)]
        if strict and missing:
            raise ValueError(f"No record {missing[0]!r} in {table}")
        doomed = [key for key in doomed if key not in missing]
        if not doomed:
            return 0
        tf.remove([p for key in doomed for p in tf.positions(key)])
        tf.save(self)
        removed = len(doomed)
        for other, layout in self.layouts.items():
            for field, target in layout.targets.items():
                if target == table:
                    removed += self._release(other, field, set(doomed), table)
        return removed

    def _release(self, table, field, gone, target):
        """Apply the on_delete rule for rows of TABLE that point at deleted rows."""
        layout = self.layouts[table]
        policy = layout.on_delete.get(field, "restrict" if self.enforce else "ignore")
        if policy == "ignore":
            return 0
        tf = self.load(table)
        hits = [r for r in tf.records()
                if gone & set(r[field] if isinstance(r[field], list) else [r[field]])]
        if not hits:
            return 0
        if policy == "restrict":
            raise ValueError(f"Cannot delete from {target}: {table}/{hits[0]['id']} references it")
        if policy == "cascade":
            return self._delete(table, [r["id"] for r in hits], strict=False)
        for record in hits:
            value = record[field]
            cleared = [k for k in value if k not in gone] if isinstance(value, list) else ""
            self._store(tf, {**record, field: cleared}, True, {})
        tf.save(self)
        return 0

    # -- integrity -----------------------------------------------------------------

    def check(self):
        """Return a list of problems found in the data. An empty list means healthy."""
        issues, data = [], {}

        def report(table, line, problem):
            issues.append({"table": table, "line": line, "problem": problem})

        with self.lock(False):
            for table, layout in self.layouts.items():
                try:
                    lines = self.open_table_path(table).read_text(encoding="utf-8").split("\n")
                except (OSError, ValueError) as exc:
                    report(table, None, f"Cannot read table: {exc}")
                    continue
                data[table] = good = []
                for number, line in enumerate(lines, 1):
                    if not line.strip() or (number == 1 and line.rstrip("\r\n") == layout.header):
                        continue
                    try:
                        good.append((number, layout.decode(line)))
                    except ValueError as exc:
                        report(table, number, str(exc))
                self._check_table(table, layout, good, report)
            for table, good in data.items():
                for field, target in self.layouts[table].targets.items():
                    if target not in data:
                        continue
                    known = {r["id"] for _, r in data[target]}
                    for number, record in good:
                        value = record[field]
                        for key in value if isinstance(value, list) else [value]:
                            if key and key not in known:
                                report(table, number, f"{field} references missing {target}/{key}")
        return issues

    @staticmethod
    def _check_table(table, layout, good, report):
        seen = {}
        for number, record in good:
            if record["id"] in seen:
                report(table, number, f"Duplicate id {record['id']!r} (first on line {seen[record['id']]})")
            seen.setdefault(record["id"], number)
            for name in layout.required:
                if is_empty(record[name]):
                    report(table, number, f"Missing required field {name}")
        for group in layout.unique:
            owners = {}
            for number, record in good:
                if any(is_empty(record[name]) for name in group):
                    continue
                key = tuple(repr(record[name]) for name in group)
                if key in owners:
                    report(table, number, f"Duplicate value for unique field(s) {', '.join(group)} "
                                          f"(first on line {owners[key]})")
                owners.setdefault(key, number)

    def compact(self, tables=None):
        """Rewrite tables without blank lines. Returns the names of tables rewritten."""
        changed = []
        with self.transaction():
            for table in tables or list(self.layouts):
                tf = self.load(table)
                keep = [line for line in tf.lines if line.strip()]
                if keep != tf.lines:
                    self.replace_lines(tf.path, keep)
                    changed.append(table)
        return changed

    # -- introspection and setup ----------------------------------------------------

    def describe(self, table):
        layout = self.layouts[table]
        return {"table": table,
                "aliases": [a for a, t in self.aliases.items() if t == table],
                "fields": dict(layout.fields), "defaults": dict(layout.defaults),
                "required": list(layout.required), "unique": [list(g) for g in layout.unique],
                "auto_id": layout.auto_id, "header": layout.header,
                "on_delete": dict(layout.on_delete)}

    def tables(self):
        with self.lock(False):
            return [{"table": name, "aliases": [a for a, t in self.aliases.items() if t == name],
                     "rows": len(self.load(name).rows)} for name in self.layouts]

    def initialize(self):
        """Create the data directory and any missing table files. Safe to repeat."""
        for table in self.layouts:
            self.open_table_path(table)
        self.root.mkdir(parents=True, exist_ok=True)
        created = []
        with self.lock(True):
            for table, layout in self.layouts.items():
                try:
                    fd = os.open(self.open_table_path(table), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    if layout.header:
                        stream.write(layout.header + "\n")
                created.append(table)
        return created

    def clone_config(self):
        return copy.deepcopy(self.config)
