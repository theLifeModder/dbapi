#!/usr/bin/env python3
"""Command-line access to fixed-order text tables."""
import json
import sys
from pathlib import Path

import click

if __package__:
    from .database import Database
else:
    from database import Database

EXAMPLE = Path(__file__).resolve().parent / "example"


def output(value):
    if isinstance(value, str):
        click.echo(value)
    else:
        click.echo(json.dumps(value, ensure_ascii=False, allow_nan=False))


@click.group()
@click.option("--data-dir", type=click.Path(exists=True, file_okay=False, path_type=Path),
              default=EXAMPLE / "tables", envvar="DBAPI_DATA_DIR",
              help="Existing directory of tables. Defaults to example/tables. Set DBAPI_DATA_DIR to override.")
@click.option("--schema", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=EXAMPLE / "schema.json", envvar="DBAPI_SCHEMA",
              help="JSON layout file. Defaults to example/schema.json. Set DBAPI_SCHEMA to override.")
@click.pass_context
def cli(ctx, data_dir, schema):
    """Read and append records. TABLE accepts a filename or schema alias."""
    ctx.obj = Database(data_dir, schema)


@cli.command()
@click.argument("table")
@click.argument("record", required=False)
@click.pass_obj
def add(db, table, record):
    """Append one JSON object from RECORD or stdin."""
    raw = record if record is not None else sys.stdin.read()
    db.add(db.resolve(table), json.loads(raw))


@cli.command()
@click.argument("table")
@click.pass_obj
def read(db, table):
    """Print all records as JSON Lines."""
    for row in db.read(db.resolve(table)):
        output(row)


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


if __name__ == "__main__":
    try:
        cli()
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Error: {exc}") from None
