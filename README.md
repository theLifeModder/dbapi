# dbapi

dbapi is a small, file-based database for scripts and Python programs. Each
table is one UTF-8 text file with one line per record. You choose the field
order, field delimiter, types, defaults, constraints and relationships in a
JSON schema. It ships a Bash-friendly CLI (`db.py`) and a Python engine
(`database.py`). The text files stay easy to inspect with `cat`, `grep` and
`diff`. It requires Python 3.9+ and runs on Linux and macOS (locking uses
Unix `fcntl`). The CLI needs Click 8; the engine uses only the standard
library.

> Version **0.3.0** (`v-0.3.0-devonly`). Development-only: the interface may
> still change. Developer documentation: [doc/implementation.README.md](doc/implementation.README.md).

## Contents

1. [Quick start](#quick-start)
2. [Concepts](#concepts)
3. [Schema reference](#schema-reference)
4. [Field types and the file format](#field-types-and-the-file-format)
5. [CLI reference](#cli-reference)
6. [Queries, filters and output formats](#queries-filters-and-output-formats)
7. [Relationships and delete rules](#relationships-and-delete-rules)
8. [Transactions, batches and concurrency](#transactions-batches-and-concurrency)
9. [Schema changes (migrations)](#schema-changes-migrations)
10. [Import, backup and restore](#import-backup-and-restore)
11. [Integrity checks and maintenance](#integrity-checks-and-maintenance)
12. [Python API](#python-api)
13. [Where your own code belongs](#where-your-own-code-belongs)
14. [Feature checklist](#feature-checklist)
15. [Troubleshooting](#troubleshooting)
16. [Development and testing](#development-and-testing)

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
python3 -m pip install -r requirements.txt        # installs Click
python3 db.py --schema example/schema.json --data-dir example/tables \
    query objects.shelves.s1.books.b1.authors.a1.name      # prints: Sam Lee
```

Run it as `python3 db.py`, `./db.py`, `python3 -m db` (from the checkout) or
`python3 -m dbapi` (from the directory containing a checkout named `dbapi`).
Nothing is installed system-wide. `bash test.sh` runs an isolated smoke test.

Start a brand-new database in a disposable directory:

```bash
work=$(mktemp -d)
cat > "$work/schema.json" <<'JSON'
{
  "delimiter": " <:_:> ",
  "tables": {
    "notes.db": {"id": "text", "title": "text", "tags": "list", "body": "prose"}
  },
  "aliases": {"notes": "notes.db"},
  "defaults": {"notes.db": {"title": "Untitled"}}
}
JSON
export DBAPI_SCHEMA="$work/schema.json" DBAPI_DATA_DIR="$work/tables"
python3 db.py init                        # creates tables/ and notes.db; prints notes.db
python3 db.py add notes '{"id":"n1","tags":["draft","ideas"],"body":"First\nSecond"}'
python3 db.py get notes n1 body           # two lines
cat "$DBAPI_DATA_DIR/notes.db"            # one physical line:
# n1 <:_:> Untitled <:_:> :draft::ideas: <:_:> First\nSecond
```

## Concepts

* **Schema** – one JSON file: the delimiter, the tables and their ordered
  fields and types, plus optional aliases, defaults, constraints and rules.
* **Data directory** – a flat directory of table files. `db.py init` creates it.
* **Table** – one file; the name is a plain filename such as `books.db`
  (letters, digits or `_`, then also `.` and `-`; no directories or symlinks).
  Every table needs an `id` field of type `text`. IDs are unique per table.
* **Alias** – a short name for a table (`books` for `books.db`). Every command
  that takes `TABLE` accepts either. Use aliases in dotted queries.
* **Record** – a JSON object. Missing fields take the schema default, an empty
  list, an empty string, or `null` for typed (number/date/bool) fields.

Select paths with the global options or environment variables. Flags beat
variables, and variables beat the defaults (`example/` beside the program).
Always point both at your own data so the example is never edited.

```text
python3 db.py [--data-dir DIR] [--schema FILE] [--lock-timeout SECONDS] COMMAND ...
```

| Option | Variable | Meaning |
| --- | --- | --- |
| `--data-dir` | `DBAPI_DATA_DIR` | Directory of table files (must exist, except for `init`). |
| `--schema` | `DBAPI_SCHEMA` | Schema JSON file. |
| `--lock-timeout` | `DBAPI_LOCK_TIMEOUT` | Seconds to wait for the lock; default waits forever. |
| `--version` | | Print the version. |

Exit status: `0` success, `1` data or engine error (message `Error: …` on
stderr), `2` usage error. `exists` and `check` use status `1` as a result.

## Schema reference

```json
{
  "delimiter": " <:_:> ",
  "enforce_references": true,
  "tables": {
    "authors.db": {"id": "text", "name": "text"},
    "books.db": {"id": "text", "title": "text", "author": "ref:authors.db",
                 "topics": "list", "pages": "int", "notes": "prose"}
  },
  "aliases": {"authors": "authors.db", "books": "books.db"},
  "defaults": {"books.db": {"topics": [], "pages": 0}},
  "headers": {"books.db": "HEADER"},
  "required": {"books.db": ["title"]},
  "unique": {"books.db": ["title", ["author", "pages"]]},
  "auto_id": {"books.db": "uuid"},
  "on_delete": {"books.db": {"author": "restrict"}}
}
```

(`on_delete` is attached to the table holding the reference field.)

| Key | Meaning |
| --- | --- |
| `delimiter` (required) | Nonempty field separator, no line breaks. Include spaces exactly. |
| `tables` (required) | Filename → ordered object of field → type. Must contain at least one table. |
| `aliases` | Short name → filename. No dots; must not clash with another table's filename. |
| `defaults` | Table → field → default value (validated against the field type). |
| `headers` | Table → exact first-line text that is skipped when reading and written by `init`. A header must not itself parse as a valid row. |
| `required` | Table → fields that must be non-empty. |
| `unique` | Table → field names or lists of field names (composite) that must be unique. |
| `auto_id` | Table → `uuid` or `increment`; used when a record has no `id`. |
| `enforce_references` | `true` makes writes reject references to missing rows and applies delete rules (default `false`). |
| `on_delete` | Table → reference field → `restrict`, `cascade` or `set_null`. Default is `restrict` when enforcement is on, otherwise nothing happens. |

The schema is fully validated on load; errors name the file and the offending key.
Duplicate JSON keys are rejected. Schema-changing commands rewrite the schema
JSON (2-space indent), which reformats hand-written files.

## Field types and the file format

| Type | JSON value | Stored as |
| --- | --- | --- |
| `text` | string with no line break or delimiter | as-is |
| `prose` | any string, may span lines | JSON-escaped so it stays on one line; the delimiter's first character is `\u`-escaped wherever the delimiter's core appears |
| `list` | array of nonempty strings | `:a::b:`; empty list is `::` |
| `ref:TABLE` | ID string (`""` = no link) | the ID |
| `list:TABLE` | array of IDs | `:id1::id2:` |
| `int`, `float` | number | decimal text; empty cell = `null` |
| `bool` | `true`/`false` | `true`/`false` |
| `date` | `YYYY-MM-DD` | ISO text |
| `datetime` | ISO-8601 timestamp | ISO text |
| `port` | integer 1–65535 | decimal text |

List items cannot contain `::`, begin or end with `:`, or violate the text rules.
Field names must not contain dots. Rows are `field1<delimiter>field2…` in schema
order; a wrong field count is an error naming the line. Blank lines are ignored
(removed by `compact`). If you change the delimiter, order or types of existing
data, migrate it with the schema commands below rather than by hand.

## CLI reference

`TABLE` is a filename or alias. `RECORD`/`CHANGES` are JSON objects given as an
argument or on stdin. Writes are silent on success unless noted.

### Setup and inspection

| Command | Behavior |
| --- | --- |
| `init` | Create the data directory and any missing table files (with headers). Idempotent; prints the files it created. |
| `tables` | One JSON line per table: `table`, `aliases`, `rows`. |
| `describe TABLE` | Fields, defaults, constraints, header and aliases of a table as JSON. |
| `schema` | Print the active schema. |

### Reading

| Command | Behavior |
| --- | --- |
| `read TABLE [options]` | Print records. Options: `-w/--where`, `-o/--order-by`, `--limit`, `--offset`, `-f/--fields`, `-e/--expand`, `--format`. |
| `get TABLE ID [PATH]` | Record, field, or dotted path through references. IDs may contain dots. |
| `query objects[.TYPE[.ID[.PATH]]]` | All tables, one table, one record, or a projection through related records. |
| `exists TABLE ID` | No output; exit `0` if present, `1` if not. |
| `count TABLE [-w …]` | Number of matching records. |
| `distinct TABLE FIELD [-w …]` | JSON array of distinct non-empty values (list fields are flattened). |
| `agg TABLE FUNC [FIELD] [-w …]` | `count`, `sum`, `avg`, `min` or `max`; `null` when nothing matches. |

### Writing

| Command | Behavior |
| --- | --- |
| `add TABLE [RECORD]` | Insert one record; fails on a duplicate ID. Prints the ID only when it was generated. |
| `put TABLE [RECORD]` | Insert, or replace the record with the same ID (upsert). |
| `update TABLE ID [CHANGES]` | Merge field changes into one record. |
| `update-where TABLE [CHANGES] -w …` | Apply changes to all matches; prints the count. |
| `delete TABLE ID` | Delete a record, honoring `on_delete`. |
| `delete-where TABLE -w …` | Delete all matches (a condition is required); prints the count. |
| `truncate TABLE --yes` | Delete every record; prints the count. |
| `import TABLE [FILE] [--format jsonl\|json\|csv] [--upsert] [--replace]` | Atomic bulk insert from a file or stdin; prints the count. |
| `batch [FILE]` | Run a JSON array of operations atomically (see below); prints the count. |

### Schema, backup and maintenance

| Command | Behavior |
| --- | --- |
| `create-table NAME [FIELDS] [--alias A] [--header H]` | Add a table (`FIELDS` is a JSON object, argument or stdin). |
| `drop-table TABLE --yes` | Remove the table, its file and schema entries. |
| `rename-table TABLE NEW` | Rename the file and update every reference to it. |
| `add-column TABLE NAME TYPE [--default JSON] [--position N]` | Add a field and fill existing rows. `--position 1` places it after the first field. |
| `drop-column TABLE NAME --yes` | Remove a field and its data. |
| `rename-column TABLE OLD NEW` | Rename a field everywhere. |
| `retype-column TABLE NAME TYPE` | Convert a field's type, converting every row (fails with no change if a value cannot convert). |
| `backup DEST` | Copy schema and tables to a new or empty directory outside the data dir; prints the files. |
| `restore SRC --yes` | Validate a backup and replace the tables atomically. |
| `check` | Report malformed rows, duplicates, constraint and reference problems; exit `1` if any. |
| `compact [TABLE]` | Remove blank lines; prints the tables that changed. |

Destructive commands (`truncate`, `drop-table`, `drop-column`, `restore`)
refuse to run without `--yes`.

## Queries, filters and output formats

`--where "FIELD OP VALUE"` (repeatable, ANDed). Operators:

| Op | Meaning | Op | Meaning |
| --- | --- | --- | --- |
| `=` `!=` | equal / not equal | `~` `!~` | contains / does not contain (case-sensitive) |
| `<` `<=` `>` `>=` | ordered compare (numbers, dates, text) | `^=` `$=` | starts / ends with |

On list fields, `=` matches a member and `~` a substring of a member. `--order-by`
is stable, puts empty values last and takes `-FIELD` for descending (write
`--order-by=-title`). `--fields id,title` projects; `--expand author` replaces a
reference (or list of references) with the related record(s).

`--format` is `jsonl` (default, one object per line), `json` (array), `csv`,
`tsv` or `table`. Strings print raw; lists and records print as JSON.

Dotted paths follow references: `get books b1 author.name` returns the author's
name; `query objects.shelves.s2.items.author.name` returns one name per item
(each list reference adds an array level). A related alias may be followed by
one of its member IDs: `objects.books.b1.authors.a1.name`. A field wins over a
relation alias of the same name.

## Relationships and delete rules

A reference is only an ID. By default it is checked when followed. With
`enforce_references: true`, `add`/`put`/`update`/imports/batches reject IDs that
do not exist, and `delete` applies the `on_delete` policy of each reference
pointing at the deleted row: `restrict` (refuse), `cascade` (delete the
referrers) or `set_null` (clear the reference or remove the ID from the list).
Cascades and `set_null` run in the same transaction as the delete.

## Transactions, batches and concurrency

* Every write command is atomic: all files change together or not at all.
  Writes go to a temporary file that is fsynced and atomically renamed; the
  directory is synced too.
* `batch` input: `[{"op":"add","table":"books","record":{…}}, {"op":"put",…},
  {"op":"update","table":"books","id":"b1","changes":{…}}, {"op":"delete","table":"books","id":"b1"}]`.
  If any operation fails nothing is applied and the error names the operation number.
* A directory-level `flock` allows many concurrent readers or one writer across
  processes. Use `--lock-timeout` to fail instead of waiting.

## Schema changes (migrations)

The schema commands rewrite the affected tables and the schema JSON inside one
transaction, after validating the new schema. A failure leaves everything
untouched. `drop-table`, `drop-column` and `rename-*` also update aliases,
defaults, headers, constraints, rules and references to the changed names.

## Import, backup and restore

`import` reads JSON Lines (default), a JSON array, or CSV with a header row.
It is atomic, rejects duplicate IDs unless `--upsert`, and `--replace` first
empties the table. In CSV, empty cells are omitted (so defaults apply) and list
cells are a JSON array or `;`-separated items. `backup DEST` copies `schema.json`
and every table; `restore` checks the backup against the schema, applies it
transactionally, and refuses if `check` would report problems.

## Integrity checks and maintenance

`check` reports, per issue, the table, line and problem for malformed rows,
wrong field counts, duplicate IDs, unique/required violations and dangling
references. Run it in CI or cron; it exits `1` when it finds anything.
`compact` removes blank lines.

## Python API

Run from the parent directory of a checkout named `dbapi` (or add the checkout
to `sys.path`). Engine methods take a **resolved** table filename; call
`db.resolve(alias_or_name)` first.

```python
import os
from pathlib import Path
from dbapi.database import Database

db = Database(Path(os.environ["DBAPI_DATA_DIR"]), Path(os.environ["DBAPI_SCHEMA"]))
db.initialize()
notes = db.resolve("notes")
db.add(notes, {"id": "n2", "title": "Second", "tags": ["draft"]})
rows = db.find(notes, where=["title~Sec"], order_by=["-title"], limit=10)
print(db.get(notes, "n2", "title"), db.count(notes), db.aggregate(notes, "count"))
with db.transaction():                       # all-or-nothing across tables
    db.update(notes, "n2", {"title": "Edited"})
    db.upsert(notes, {"id": "n3", "title": "Third"})
```

`where` accepts strings (`"title~Sec"`), `(field, op, value)` tuples, a dict of
equalities, or callables taking a record. Main methods:

| Area | Methods |
| --- | --- |
| Read | `find`, `get`, `query`, `read`, `lookup`, `exists`, `count`, `distinct`, `aggregate` |
| Write | `add`, `add_many`, `upsert`, `upsert_many`, `update`, `update_where`, `delete`, `delete_where`, `truncate`, `batch` |
| Control | `lock(write, timeout)`, `transaction()`, `initialize`, `check`, `compact`, `describe`, `tables`, `resolve` |
| Modules | `schema_ops` (`create_table`, `drop_table`, `rename_table`, `add_column`, `drop_column`, `rename_column`, `retype_column`), `transfer` (`import_records`, `backup`, `restore`) |

Locks are re-entrant: calling a method inside `with db.lock(...)` or
`db.transaction()` just joins it. A shared lock cannot be upgraded to an
exclusive one (`ValueError`). Methods take their own lock, so read-then-write
sequences that must be consistent belong in `db.transaction()`.

## Where your own code belongs

`project/bin/` is for your project's helper programs and modules and
`project/scripts/` for its scripts. Both ship empty (`.gitkeep`). Nothing in
them is auto-discovered or executed; call them explicitly. dbapi never executes
code from schemas or rows. Keep consumer-specific code out of dbapi itself.

## Feature checklist

- [x] Typed fields: text, prose, list, ref, list-ref, int, float, bool, date, datetime, port
- [x] Defaults, required, unique (single and composite), auto IDs (uuid, increment)
- [x] Filtering, sorting, paging, projection, reference expansion, five output formats
- [x] Aggregates (count/sum/avg/min/max), distinct, count, exists
- [x] Create, read, update, upsert, delete, bulk update/delete, truncate
- [x] Referential integrity with restrict/cascade/set_null
- [x] Atomic transactions with rollback, batches, shared/exclusive locking with timeouts
- [x] Schema validation and migrations (create/drop/rename table, add/drop/rename/retype column)
- [x] Import (JSONL/JSON/CSV), backup, restore, integrity check, compaction
- [x] Introspection (`tables`, `describe`, `schema`), initialization, clear errors and exit codes
- [x] Automated test suite (≥95% coverage) and CI
- [ ] Secondary indexes / query planner – deferred; scans are linear and fine at the intended scale
- [ ] SQL interface – roadmap
- [ ] Encryption at rest – roadmap (opt-in, reviewed libraries)
- [ ] Bindings for other languages, GUI/TUI management tools – roadmap
- [ ] Windows support (needs another locking backend) and a pip/installer wrapper – out of scope for now

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Error about `--data-dir` / missing directory | Point both paths at your project; run `init` once. |
| Unknown table or relation | Check filename, alias, case; use `get` for dotted IDs. |
| Wrong number of fields | Compare the reported line with the schema order and delimiter. |
| Timed out waiting for the database lock | Another process holds the lock; retry or raise `--lock-timeout`. |
| `restrict` refuses a delete | Delete or re-point the referring rows, or choose `cascade`/`set_null`. |
| Import failure | Use the interpreter that has Click installed. |

## Development and testing

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest --cov=. --cov-report=term-missing   # fails under 95%
bash test.sh
```

Tests live in `test/pytest/` (`test/testish/` is reserved for the future
testish suite). GitHub Actions (`.github/workflows/ci.yml`) runs both on every
push, tag and pull request in Linux containers for Python 3.9–3.13. Read
[doc/implementation.README.md](doc/implementation.README.md) and
[doc/HANDOFF.md](doc/HANDOFF.md) before changing the internals.
