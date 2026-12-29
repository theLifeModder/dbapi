"""Bulk import, backup and restore."""
import csv
import io
import json
import shutil
from pathlib import Path

if __package__:
    from .storage import base_of
    from .table import TableFile
else:
    from storage import base_of
    from table import TableFile

IMPORT_FORMATS = ("jsonl", "json", "csv")


def parse_records(db, table, text, fmt):
    """Turn input text into a list of record dictionaries."""
    layout = db.layouts[table]
    if fmt == "jsonl":
        records = []
        for number, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except ValueError as exc:
                    raise ValueError(f"line {number}: {exc}") from exc
        return records
    if fmt == "json":
        records = json.loads(text)
        if not isinstance(records, list):
            raise ValueError("Expected a JSON array of records")
        return records
    if fmt == "csv":
        records = []
        for row in csv.DictReader(io.StringIO(text, newline="")):
            record = {}
            for name, cell in row.items():
                if cell in ("", None):
                    continue
                if name in layout.fields and base_of(layout.fields[name]) == "list":
                    cell = json.loads(cell) if cell.startswith("[") else cell.split(";")
                record[name] = cell
            records.append(record)
        return records
    raise ValueError(f"Unknown format {fmt!r}. Use one of {', '.join(IMPORT_FORMATS)}")


def import_records(db, table, text, fmt="jsonl", upsert=False, replace_all=False):
    """Insert every record or none. Returns the number of records stored."""
    records = parse_records(db, table, text, fmt)
    with db.transaction():
        if replace_all:
            db.truncate(table)
        return len(db.upsert_many(table, records) if upsert else db.add_many(table, records))


def backup(db, dest):
    """Copy the schema and every existing table into a new or empty directory."""
    dest = Path(dest)
    if dest.resolve().is_relative_to(db.root.resolve()):
        raise ValueError("Backup destination cannot be inside the data directory")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError(f"Backup destination {dest} must be a new or empty directory")
    copied = []
    with db.lock(False):
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(db.schema_path, dest / "schema.json")
        for table in db.layouts:
            source = db.open_table_path(table)
            if source.exists():
                shutil.copyfile(source, dest / table)
                copied.append(table)
    return copied


def restore(db, source):
    """Replace tables with copies from SOURCE after validating them. All or nothing."""
    source = Path(source)
    if not source.is_dir():
        raise ValueError(f"Backup directory {source} does not exist")
    restored = []
    with db.transaction():
        for table, layout in db.layouts.items():
            path = source / table
            if not path.is_file() or path.is_symlink():
                continue
            TableFile(path, layout)
            db.write_bytes(db.open_table_path(table), path.read_bytes())
            restored.append(table)
        if not restored:
            raise ValueError(f"No tables from the schema were found in {source}")
        issues = db.check()
        if issues:
            raise ValueError(f"Backup is inconsistent: {issues[0]['table']}: {issues[0]['problem']}")
    return restored
