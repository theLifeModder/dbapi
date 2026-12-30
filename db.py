#!/usr/bin/env python3
"""Command-line access to fixed-order text tables."""
import json
import sys
from pathlib import Path

import click

if __package__:
    from . import schema_ops, transfer
    from .database import Database
    from .query import FORMATS, FUNCTIONS, render
    from .version import __version__
else:
    import schema_ops
    import transfer
    from database import Database
    from query import FORMATS, FUNCTIONS, render
    from version import __version__

EXAMPLE = Path(__file__).resolve().parent / "example"


def output(value):
    if isinstance(value, str):
        click.echo(value)
    else:
        click.echo(json.dumps(value, ensure_ascii=False, allow_nan=False))


def read_json(argument):
    """Parse JSON from an argument, or from all of stdin when it is omitted."""
    return json.loads(argument if argument is not None else sys.stdin.read())


def read_text(path):
    if path in (None, "-"):
        return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8")


def confirm(yes, action):
    if not yes:
        raise click.UsageError(f"{action} is destructive. Pass --yes to confirm.")


class Group(click.Group):
    """Report data and file errors as one short line with a nonzero status."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (ValueError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc


where_option = click.option("--where", "-w", "where", multiple=True, metavar="FIELD OP VALUE",
                            help="Condition such as 'title~tide'. Operators: = != < <= > >= ~ !~ ^= $=. Repeat to AND.")


@click.group(cls=Group)
@click.version_option(__version__, prog_name="dbapi")
@click.option("--data-dir", type=click.Path(file_okay=False, path_type=Path),
              default=EXAMPLE / "tables", envvar="DBAPI_DATA_DIR",
              help="Directory of tables. Defaults to example/tables. Set DBAPI_DATA_DIR to override.")
@click.option("--schema", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=EXAMPLE / "schema.json", envvar="DBAPI_SCHEMA",
              help="JSON layout file. Defaults to example/schema.json. Set DBAPI_SCHEMA to override.")
@click.option("--lock-timeout", type=click.FloatRange(min=0), envvar="DBAPI_LOCK_TIMEOUT",
              help="Seconds to wait for the database lock. Waits forever by default.")
@click.pass_context
def cli(ctx, data_dir, schema, lock_timeout):
    """Store, query and manage records in fixed-order text tables.

    TABLE accepts a filename or schema alias."""
    if not data_dir.is_dir() and ctx.invoked_subcommand != "init":
        raise click.BadParameter(f"Directory {str(data_dir)!r} does not exist.", param_hint="--data-dir")
    ctx.obj = Database(data_dir, schema)
    ctx.obj.lock_timeout = lock_timeout


@cli.command()
@click.pass_obj
def init(db):
    """Create the data directory and any missing table files. Safe to repeat."""
    for table in db.initialize():
        output(table)


@cli.command()
@click.pass_obj
def tables(db):
    """List tables with their aliases and row counts."""
    for entry in db.tables():
        output(entry)


@cli.command()
@click.argument("table")
@click.pass_obj
def describe(db, table):
    """Show a table's fields, defaults, constraints and aliases."""
    output(db.describe(db.resolve(table)))


@cli.command()
@click.pass_obj
def schema(db):
    """Print the active schema."""
    output(db.config)


@cli.command()
@click.argument("table")
@click.argument("record", required=False)
@click.pass_obj
def add(db, table, record):
    """Append one JSON object from RECORD or stdin. Prints a generated id."""
    obj = read_json(record)
    had_id = isinstance(obj, dict) and bool(obj.get("id"))
    stored = db.add(db.resolve(table), obj)
    if not had_id:
        output(stored["id"])


@cli.command()
@click.argument("table")
@click.argument("record", required=False)
@click.pass_obj
def put(db, table, record):
    """Insert a record or replace the one with the same id."""
    db.upsert(db.resolve(table), read_json(record))


@cli.command("import")
@click.argument("table")
@click.argument("file", required=False)
@click.option("--format", "fmt", type=click.Choice(transfer.IMPORT_FORMATS), default="jsonl", show_default=True)
@click.option("--upsert", is_flag=True, help="Replace records whose ids already exist.")
@click.option("--replace", "replace_all", is_flag=True, help="Delete all existing records first.")
@click.pass_obj
def import_(db, table, file, fmt, upsert, replace_all):
    """Insert many records from FILE or stdin atomically. Prints the count."""
    output(transfer.import_records(db, db.resolve(table), read_text(file), fmt, upsert, replace_all))


def listing(function):
    for option in reversed([
        where_option,
        click.option("--order-by", "-o", "order_by", multiple=True, metavar="FIELD",
                     help="Sort field. Use --order-by=-FIELD for descending. Repeatable."),
        click.option("--limit", type=click.IntRange(min=0), help="Return at most this many records."),
        click.option("--offset", type=click.IntRange(min=0), help="Skip this many records first."),
        click.option("--fields", "-f", help="Comma-separated fields to keep."),
        click.option("--expand", "-e", multiple=True, metavar="FIELD",
                     help="Replace a reference field with the related record(s)."),
        click.option("--format", "fmt", type=click.Choice(FORMATS), default="jsonl", show_default=True),
    ]):
        function = option(function)
    return function


@cli.command()
@click.argument("table")
@listing
@click.pass_obj
def read(db, table, where, order_by, limit, offset, fields, expand, fmt):
    """Print records, optionally filtered, sorted and paged."""
    table = db.resolve(table)
    keep = [name for name in fields.split(",")] if fields else None
    rows = db.find(table, list(where), list(order_by), limit, offset, keep, list(expand))
    text = render(rows, keep or list(db.layouts[table].fields), fmt)
    if text:
        click.echo(text)


@cli.command()
@click.argument("table")
@click.argument("key", metavar="ID")
@click.argument("path", required=False)
@click.pass_obj
def get(db, table, key, path):
    """Print one record or follow a dotted field path."""
    output(db.get(db.resolve(table), key, path))


@cli.command()
@click.argument("path")
@click.pass_obj
def query(db, path):
    """Follow an objects.TYPE.ID path, optionally ending with a field."""
    output(db.query(path))


@cli.command()
@click.argument("table")
@click.argument("key", metavar="ID")
@click.pass_context
def exists(ctx, table, key):
    """Exit with status 0 if the record exists and 1 if it does not."""
    db = ctx.obj
    ctx.exit(0 if db.exists(db.resolve(table), key) else 1)


@cli.command()
@click.argument("table")
@where_option
@click.pass_obj
def count(db, table, where):
    """Count matching records."""
    output(db.count(db.resolve(table), list(where)))


@cli.command()
@click.argument("table")
@click.argument("field")
@where_option
@click.pass_obj
def distinct(db, table, field, where):
    """List the distinct non-empty values of a field."""
    output(db.distinct(db.resolve(table), field, list(where)))


@cli.command()
@click.argument("table")
@click.argument("func", type=click.Choice(FUNCTIONS))
@click.argument("field", required=False)
@where_option
@click.pass_obj
def agg(db, table, func, field, where):
    """Compute count, sum, avg, min or max over a field. Prints null if no values."""
    output(db.aggregate(db.resolve(table), func, field, list(where)))


@cli.command()
@click.argument("table")
@click.argument("key", metavar="ID")
@click.argument("changes", required=False)
@click.pass_obj
def update(db, table, key, changes):
    """Merge a JSON object of field changes into one record."""
    db.update(db.resolve(table), key, read_json(changes))


@cli.command("update-where")
@click.argument("table")
@click.argument("changes", required=False)
@where_option
@click.pass_obj
def update_where(db, table, changes, where):
    """Apply field changes to every matching record. Prints the count."""
    output(db.update_where(db.resolve(table), list(where), read_json(changes)))


@cli.command()
@click.argument("table")
@click.argument("key", metavar="ID")
@click.pass_obj
def delete(db, table, key):
    """Delete one record, honoring on_delete rules."""
    db.delete(db.resolve(table), key)


@cli.command("delete-where")
@click.argument("table")
@where_option
@click.pass_obj
def delete_where(db, table, where):
    """Delete every matching record. Needs at least one --where. Prints the count."""
    if not where:
        raise click.UsageError("delete-where needs a --where condition. Use truncate to remove everything.")
    output(db.delete_where(db.resolve(table), list(where)))


@cli.command()
@click.argument("table")
@click.option("--yes", is_flag=True, help="Confirm.")
@click.pass_obj
def truncate(db, table, yes):
    """Delete every record in a table. Prints the count."""
    confirm(yes, "truncate")
    output(db.truncate(db.resolve(table)))


@cli.command()
@click.argument("file", required=False)
@click.pass_obj
def batch(db, file):
    """Run a JSON array of add/put/update/delete operations atomically."""
    output(len(db.batch(read_json(read_text(file)))))


@cli.command()
@click.pass_obj
def check(db):
    """Report malformed rows, duplicates, constraint violations and dangling references."""
    issues = db.check()
    for issue in issues:
        where = f"{issue['table']}:{issue['line']}" if issue["line"] else issue["table"]
        click.echo(f"{where}: {issue['problem']}")
    if issues:
        raise SystemExit(1)


@cli.command()
@click.argument("tables", nargs=-1)
@click.pass_obj
def compact(db, tables):
    """Remove blank lines from tables. Prints the tables that changed."""
    for name in db.compact([db.resolve(t) for t in tables] or None):
        output(name)


@cli.command()
@click.argument("dest", type=click.Path(path_type=Path))
@click.pass_obj
def backup(db, dest):
    """Copy the schema and tables into a new directory."""
    for name in transfer.backup(db, dest):
        output(name)


@cli.command()
@click.argument("source", type=click.Path(path_type=Path))
@click.option("--yes", is_flag=True, help="Confirm.")
@click.pass_obj
def restore(db, source, yes):
    """Replace tables with those from a backup directory."""
    confirm(yes, "restore")
    for name in transfer.restore(db, source):
        output(name)


@cli.command("create-table")
@click.argument("name")
@click.argument("fields", required=False)
@click.option("--alias", help="Short name for queries.")
@click.option("--header", help="Optional first-line header example.")
@click.pass_obj
def create_table(db, name, fields, alias, header):
    """Add a table. FIELDS is a JSON object of field names to types."""
    schema_ops.create_table(db, name, read_json(fields), alias, header)


@cli.command("drop-table")
@click.argument("table")
@click.option("--yes", is_flag=True, help="Confirm.")
@click.pass_obj
def drop_table(db, table, yes):
    """Remove a table, its file and its schema entries."""
    confirm(yes, "drop-table")
    schema_ops.drop_table(db, table)


@cli.command("rename-table")
@click.argument("table")
@click.argument("new")
@click.pass_obj
def rename_table(db, table, new):
    """Rename a table file and update every reference to it."""
    schema_ops.rename_table(db, table, new)


@cli.command("add-column")
@click.argument("table")
@click.argument("name")
@click.argument("kind", metavar="TYPE")
@click.option("--default", "default", help="JSON default for existing and future records.")
@click.option("--position", type=click.IntRange(min=1), help="Index of the new field in the table (1 places it right after id). Default: append.")
@click.pass_obj
def add_column(db, table, name, kind, default, position):
    """Add a field and fill it in every existing record."""
    schema_ops.add_column(db, table, name, kind, None if default is None else json.loads(default), position)


@cli.command("drop-column")
@click.argument("table")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Confirm.")
@click.pass_obj
def drop_column(db, table, name, yes):
    """Remove a field and its data."""
    confirm(yes, "drop-column")
    schema_ops.drop_column(db, table, name)


@cli.command("rename-column")
@click.argument("table")
@click.argument("name")
@click.argument("new")
@click.pass_obj
def rename_column(db, table, name, new):
    """Rename a field."""
    schema_ops.rename_column(db, table, name, new)


@cli.command("retype-column")
@click.argument("table")
@click.argument("name")
@click.argument("kind", metavar="TYPE")
@click.pass_obj
def retype_column(db, table, name, kind):
    """Change a field's type, converting every record or failing without changes."""
    schema_ops.retype_column(db, table, name, kind)


def main():
    cli()


if __name__ == "__main__":  # pragma: no cover
    main()
