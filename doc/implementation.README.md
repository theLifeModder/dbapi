# dbapi implementation guide

Everything a developer needs to become an expert on dbapi 0.3.0. The user
manual is [../README.md](../README.md); the history, constraints and release
notes of the extraction from the parent project (MLC) are in
[HANDOFF.md](HANDOFF.md). Read both, then this file.

## 1. Purpose and design constraints

dbapi is a reusable file-based DBMS: one text file per table, one line per
record, fixed field order, a JSON schema, a Click CLI and a Python engine. It
began inside MLC (a model launcher, `theLifeModder/mlc`) and was extracted as
`theLifeModder/dbapi` (tag `v-0.2.0-independence` marks the separation and must
never move). Rules that hold for every change:

* Reusability first: no consumer-specific behavior in shared code. Consumer code
  lives in the consumer (`project/bin/`, `project/scripts/` ship empty with `.gitkeep`).
* The format stays inspectable with ordinary tools: fixed order, one line per record.
* Never execute code from schemas or rows; there is no plugin scanner.
* Engine (`database.py` and friends) is separate from CLI parsing (`db.py`).
* Engine uses only the standard library; the CLI adds Click 8 (`requirements.txt`).
* No license has been added: ask the owner before assigning one.
* Keep consumer-specific edits and shared changes in separate commits; push regularly.
* Roadmap (not started): SQL script interface, opt-in encryption, other-language
  bindings, GUI/TUI tools, Windows locking, installer wrapper / `pyproject.toml`
  (the handoff says `pip install .` is out of scope for now), secondary indexes.

## 2. Architecture

```text
                      +---------------------------+
   shell / scripts -> |  db.py  (Click CLI)       |   parsing, JSON I/O, errors -> exit codes
                      +-------------+-------------+
                                    | uses
          +-------------------------+--------------------------+
          |                         |                          |
   +------v------+           +------v-------+           +------v-------+
   | schema_ops  |           |   transfer   |           |   database   |  Database: locks,
   | migrations  |           | import/backup|           |   (engine)   |  transactions, CRUD,
   +------+------+           +------+-------+           +------+-------+  relations, checks
          |  every op uses db.transaction()                    |
          +----------------------------------------------------+
                                    |
              +---------------------+----------------------+
       +------v------+       +------v------+        +------v------+
       |  table.py   |       |  query.py   |        |  storage.py |
       |  TableFile  |       | where/order |        |  Layout:    |
       | in-memory   |       | aggregate / |        |  schema     |
       | rows+index  |       | render      |        |  validation,|
       +-------------+       +-------------+        |  encode/    |
                                                    |  decode     |
                                                    +------+------+
                                                           |
                                            schema.json + tables/*.db (text files)
```

Layering: `storage` (pure format + validation) ← `table`, `query` ← `database`
← `schema_ops`, `transfer` ← `db`. Lower layers never import upper layers.

### Module responsibilities

| Module | Responsibility |
| --- | --- |
| `storage.py` | `parse_schema`, `load_schema`, `validate_config`; `Layout` (one table): field validation, defaults, `pack`/`unpack` per type, `encode`/`decode` of rows, header, required/unique/auto_id/on_delete settings. |
| `table.py` | `TableFile`: a table loaded in memory as `lines`, `rows` (position, record) and an id → positions `index`; `add`, `set`, `remove`, `save`. |
| `query.py` | `parse_where`/`Condition`/`build_filter`, `order`, `window`, `project`, `aggregate`, `cell_text`, `render` (json/jsonl/csv/tsv/table). |
| `database.py` | `Database`: path safety, re-entrant locking, journaled transactions, atomic writes, reads, writes, constraints, references and delete rules, `batch`, `check`, `compact`, `describe`, `tables`, `initialize`, `clone_config`. |
| `schema_ops.py` | Migrations: create/drop/rename table; add/drop/rename/retype column. |
| `transfer.py` | `import_records`, `backup`, `restore`. |
| `db.py` | Click group and commands; global options; maps `ValueError`/`OSError` to `ClickException`. |
| `version.py` | `__version__` (currently `0.3.0`). |
| `__main__.py` | `python -m dbapi` entry (imports `.db.main`). |
| `__init__.py` | Empty; marks the package. |

### Dual-import pattern

Every module does `if __package__: from .x import …` `else: from x import …`
so the code runs both as a script/module from the checkout (`python3 db.py`,
`python3 -m db`) and as the package `dbapi` (`python3 -m dbapi`, `from
dbapi.database import Database`). Keep both branches in sync when adding imports.
The package branch is exercised by `test_packaging`-style subprocess tests
(`test/pytest/test_cli.py`, which symlinks the checkout as `dbapi`).

## 3. File system map

```text
dbapi/
├── db.py, database.py, storage.py, table.py, query.py,
│   schema_ops.py, transfer.py, version.py, __main__.py, __init__.py   engine + CLI (top level)
├── requirements.txt          runtime: click>=8,<9
├── requirements-dev.txt      + pytest, pytest-cov
├── pytest.ini                testpaths = test/pytest
├── .coveragerc               source ., omit tests, fail_under 95
├── test.sh                   Bash smoke test (isolated temp copy of example/)
├── example/                  schema.json + tables/{authors,books,shelves}.db  (default data; never edit)
├── project/bin/, project/scripts/   consumer areas; empty with .gitkeep
├── test/pytest/              the pytest suite (conftest.py + test_*.py)
├── test/testish/             reserved for the future testish framework suite
├── doc/                      README.md (index), HANDOFF.md, implementation.README.md (this file)
├── .github/workflows/ci.yml  CI: every push/tag/PR, Linux containers, Python 3.9-3.13
├── README.md                 complete user manual
└── AGENTS.md                 short instructions for AI agents
```

Defaults: with no options the CLI uses `example/schema.json` and
`example/tables/` beside `db.py`. Environment: `DBAPI_SCHEMA`, `DBAPI_DATA_DIR`,
`DBAPI_LOCK_TIMEOUT`. Legacy MLC variables are **not** read here.

Tests: `test/pytest/conftest.py` provides `root`, `lib` (a writable copy of the
example **including its own copy of the schema**, so schema-changing tests never
touch the repo), `db`, `make`, and `make_schema(tmp_path, tables, **extra)`.
Modules: `test_storage.py`, `test_database.py`, `test_query.py`,
`test_schema_ops.py`, `test_cli.py`. Coverage is ~99%; the only uncovered lines
are the package-mode import branches (executed in subprocesses, which coverage
does not trace).

## 4. Internal features

### 4.1 Schema loading and validation (`storage.py`)

`load_schema(path)` parses JSON rejecting duplicate keys, prefixes errors with
the source name, then `validate_config` checks the cross-table parts: delimiter,
tables, table-name regex `[A-Za-z0-9_][A-Za-z0-9_.-]*`, aliases (no dots, known
target, no clash), `enforce_references` bool, section keys naming known tables
(`defaults headers required unique auto_id on_delete`), headers, and `on_delete`
(must name a ref/list-ref field; policy in `restrict cascade set_null`).
`Layout(config, table)` validates one table: text `id`, field names without
dots, types (`text list port prose int float bool date datetime`, `ref:T`,
`list:T` with `T` a table), defaults packable to their type, required/unique
names, `auto_id` in `uuid increment`.

### 4.2 Row codec

A row is `value1<delim>value2…` in schema order. `pack` converts a JSON value to
cell text (validating), `unpack` converts back. Empty cells of typed fields
(`int float bool date datetime port`) decode to `None`. Lists encode `:a::b:`
(empty `::`). `prose` is `json.dumps(value)[1:-1]`; to keep the delimiter out of
the cell, the first character of the delimiter's stripped “core” is written as
a `\uXXXX` escape wherever the core occurs (`<:_:>` → `\u003c:_:>`, identical to
the pre-0.3 form). Decoding is plain JSON unescape, so it is unchanged. A core
beginning with `\` or `"` cannot be escaped and is rejected. Headers are skipped
on read and written by `init`.

### 4.3 In-memory table (`table.py`)

`TableFile` loads a table once per operation: raw `lines` (kept verbatim so
blank lines and headers survive until `compact`), `rows` of `(line index,
record)` and `index` (id → positions; more than one position means a duplicate).
Mutations edit `lines`; `save` joins them and writes atomically.

### 4.4 Locking

`Database.lock(write, timeout=None)` takes `flock` on a file descriptor opened
on the **data directory** (a stable inode, since table files are replaced
atomically). Shared for readers, exclusive for writers, across processes.
Re-entrant per thread via `threading.local`: a nested compatible request just
yields; shared → exclusive upgrade raises `ValueError`. With a timeout it polls
`LOCK_NB` every 10 ms and raises `TimeoutError`. `lock_timeout` on the instance
is the default.

### 4.5 Atomic writes and transactions

`write_bytes(path, data)` writes a temp file in the same directory, fsyncs,
`os.replace`s it onto the target, then fsyncs the directory. `remove_file`
unlinks and syncs. `transaction()` takes the exclusive lock and, if outermost,
starts a journal (`path → original bytes or None`) recorded by `write_bytes` and
`remove_file` the first time each path is touched. On any exception (including
`KeyboardInterrupt`) `_rollback` restores or removes every journaled path. Nested
`transaction()` calls join the outer one. Each public write method opens a
transaction, so each CLI write is atomic and multi-table (cascades, migrations,
batches, imports) is all-or-nothing. A hard crash mid-way can still leave a
partial multi-file state; single-file replaces are always atomic.

### 4.6 Constraints and references

`_store` (used by add/upsert/update) fills defaults and auto ids
(`uuid4().hex` or `max numeric id + 1`), checks `required`, `unique` (single
and composite groups, ignoring the record being replaced) and, when
`enforce_references` is true, that every reference exists (`_check_references`
with a per-call table cache). `_delete` collects ids, then for each table/field
referencing the target applies `_release`: `restrict` raises, `cascade` deletes
referrers recursively, `set_null` clears the ref or removes ids from the list.
Policy default: `restrict` when enforcement is on, otherwise `ignore`.
Known edge: deleting a row when a referring table's file is missing raises
`FileNotFoundError` (run `init`/`check` first).

### 4.7 Path following (`follow`)

`get TABLE ID a.b.c` and `query` use `Database.follow(table, record, parts)`:
a field name returns the value (or traverses a ref, mapping over list refs); if
the name is not a field it is treated as a related table alias (the field that
targets that table is located) and may be followed by a member ID. Errors name
the table and field. Traversing an empty reference is a clear `ValueError`.

### 4.8 Query engine (`query.py`)

`parse_where("title~tide")` → `Condition(field, op, value)`; operators
`= != < <= > >= ~ !~ ^= $=`. Values are coerced to the field's type; list
fields match by member (`=`) or substring (`~`); empty/`None` never satisfies
ordered comparisons. `build_filter` ANDs conditions (strings, tuples, dicts or
callables). `order` is stable with empty values last and `-field` for
descending; `window` applies offset/limit; `project` keeps fields; `aggregate`
implements count/sum/avg/min/max; `render` formats results.

### 4.9 Migrations (`schema_ops.py`)

Every operation: validate arguments → build the new config (deep copy) → validate
it with `Layout`/`validate_config` → inside `db.transaction()` rewrite affected
table files with a row-conversion function, write the schema JSON (`indent=2`,
`ensure_ascii=False`), then `db.configure(new_config)` to refresh layouts and
aliases. `drop_table` refuses to drop the last table (schema needs one) or a table other tables reference;
`rename_table` rewrites reference types in every other table, aliases and all
sections; column renames update defaults, required, unique and on_delete;
`retype_column` converts every row (and a text default) or fails with no change.

### 4.10 Transfer (`transfer.py`)

`parse_records` handles jsonl/json/csv (csv: empty cells omitted; list cells are
a JSON array or `;`-separated). `import_records` runs in a transaction
(optionally `truncate` first, then `add_many` or `upsert_many`). `backup`
copies `schema.json` and existing tables into a new/empty directory outside the
data dir. `restore` copies the backup's tables (the backup's `schema.json` is not
loaded; the active schema governs), inside a transaction, then refuses and rolls
back if `check()` reports problems.

### 4.11 Integrity and maintenance

`check()` returns issue dicts (`table`, `line`, `problem`) for unreadable
tables, undecodable rows, duplicate ids, required/unique violations and dangling
references. `compact` drops blank lines. `initialize()` validates names, creates
the data directory and missing tables (with headers, `O_EXCL`), idempotently,
returning the created names. `clone_config` returns a deep copy of the schema.

### 4.12 CLI error model (`db.py`)

`Group.invoke` catches `ValueError`, `OSError` (including `TimeoutError`,
`KeyError` via ValueError paths) and re-raises `click.ClickException` →
`Error: message`, exit 1. The data-dir existence check is manual so `init` can
create it. Usage errors from Click exit 2. `main()` wraps `cli(standalone_mode)`.

## 5. Program flow

General CLI lifecycle for **every** command:

```text
shell ─ argv ─> Click parses global options (+ env DBAPI_*)
              ─> Group callback builds ctx: schema path, data dir, lock timeout
              ─> (not init) verify data dir exists  ── missing ─> usage error, exit 2
              ─> command function:
                   Database(root, schema)      load_schema -> validate_config -> Layout per table
                   db.resolve(TABLE)           alias -> filename (unknown -> ValueError)
                   engine call (takes lock)    see flows below
                   print result to stdout
              ─> ValueError/OSError -> "Error: …" on stderr, exit 1
```

`Database.__init__` loads the schema once (via `configure`): builds `layouts`
(table → `Layout`) and `aliases`, `open_table_path` checks each table name and
refuses symlinks or non-files.

### 5.1 `init`

```text
db.py init
 └─ Database(…)             (data dir may not exist yet)
     └─ initialize()
         ├─ validate every table name / path stays inside root
         ├─ mkdir -p data dir
         ├─ for each table not present: open(O_CREAT|O_EXCL), write header+newline if any
         └─ return created names -> printed one per line
```

### 5.2 `add` / `put` / `import` / `batch` (create paths)

```text
db.py add TABLE [RECORD]            put => upsert     import => add_many/upsert_many
 ├─ RECORD from argv or stdin -> json.loads (error -> "Error")
 ├─ db.resolve(TABLE)
 └─ with db.transaction():                          # exclusive flock + journal
      ├─ tf = load(table)                           # TableFile from file lines
      ├─ _generate_id if missing and auto_id set
      ├─ layout.pack each field                     # type validation, defaults filled
      ├─ required / unique checks (tf.index, rows)
      ├─ enforce_references? -> _check_references   # reads target tables (cache)
      ├─ tf.add(record) (put: tf.set if id exists)
      └─ write_bytes(table, joined lines)           # tmp file -> fsync -> rename -> fsync dir
    any error -> _rollback() restores journaled files -> Error, exit 1
 └─ prints the id only if it was generated
```

`import` parses the whole input first (`parse_records`), then loops inside one
transaction (so a bad record fails the whole import); `--replace` truncates first.
`batch` loops `_operation` (add/put/update/delete) in one transaction; errors
are re-raised as `operation N: …`.

### 5.3 `read` / `count` / `distinct` / `agg` / `exists` (list reads)

```text
db.py read TABLE -w … -o … --limit … -f … -e … --format …
 ├─ parse each -w via parse_where (unknown field -> Error)
 └─ with db.lock(shared):
      ├─ load table, iterate rows (file order)
      ├─ build_filter(conditions)  -> keep matching
      ├─ order(sort keys)          -> stable sort
      ├─ window(offset, limit)
      ├─ _expand(ref fields)       -> lookup target rows via index
      ├─ project(fields)
      └─ render(format) -> stdout
```

`count`, `distinct` and `agg` reuse the filter then reduce; `exists` calls
`lookup` and exits 0/1 with no output.

### 5.4 `get` / `query` (graph reads)

```text
db.py get TABLE ID PATH         db.py query objects[.TYPE[.ID[.PATH]]]
 └─ with db.lock(shared):
      ├─ record = lookup(table, id)                    # tf.index; missing -> ValueError
      └─ follow(table, record, path.split("."))
           field? -> value | ref -> recurse into target | list ref -> map over related rows
           relation alias? -> locate ref column -> optional member id -> recurse
 └─ str -> raw print; list/dict/other -> JSON
```

`query` with no path returns every table keyed by filename; with a type, all
rows; with an id, `follow` on that record.

### 5.5 `update` / `update-where` / `delete` / `delete-where` / `truncate`

```text
db.py update TABLE ID CHANGES
 └─ transaction:
      ├─ lookup row; merged = {**row, **changes} (id immutable)
      ├─ _store(replace=True): pack, required, unique(ignore self), references
      └─ write_bytes

db.py delete TABLE ID                      (delete-where / truncate: many ids)
 └─ transaction:
      ├─ _delete(table, ids, strict)
      │    ├─ for every (other table, ref field) pointing here and matching ids:
      │    │    policy restrict -> ValueError (rolled back)
      │    │    cascade         -> _delete(other, referrers)   (recursion)
      │    │    set_null        -> edit referrer rows, write
      │    └─ tf.remove(ids); write_bytes
      └─ commit or rollback
```

`delete-where` requires a condition; `truncate` requires `--yes`.

### 5.6 Schema migrations (`create-table`, `drop-table`, `rename-table`, `add/drop/rename/retype-column`)

```text
db.py add-column TABLE NAME TYPE --default J --position N
 └─ schema_ops.add_column(db, …)
      ├─ copy config; mutate (insert field at position, add default)
      ├─ validate: validate_config + Layout for every table
      └─ with db.transaction():
           ├─ for each affected table: load old layout rows, convert each record,
           │    encode with NEW layout, write_bytes
           ├─ write_bytes(schema.json, json.dumps(new, indent=2))
           └─ db.configure(new)       # refresh layouts/aliases in memory
         any failure -> rollback of every file, memory config unchanged
```

`create-table` also creates the empty file (with header); `drop-table` removes
file (`remove_file`) and strips aliases/sections (refuses if other tables
reference it); `rename-table` renames the file and rewrites every `ref:`/`list:`
type, alias and section key; `drop-column` refuses `id` and prunes the field from defaults/required/unique/on_delete; `retype-column` converts values.

### 5.7 `backup` / `restore`

```text
db.py backup DEST                       db.py restore SRC --yes
 └─ with db.lock(shared)                 └─ transaction:
      ├─ DEST must not exist or be empty      ├─ SRC must exist and hold >=1 schema table
      │   and not be inside the data dir      ├─ write_bytes each SRC table into data dir
      ├─ copy schema.json                      ├─ check() -> issues? raise -> rollback
      └─ copy each existing table              └─ prints restored names
         prints the copied names
```

### 5.8 `check` / `compact` / `tables` / `describe` / `schema`

```text
check:    lock shared -> per table: decode every line (undecodable -> issue),
          _check_table (duplicates, required, unique), references exist -> print
          "table:line: problem"; exit 1 if any
compact:  transaction -> per table drop blank lines, write if changed -> print changed
tables:   shared lock -> one JSON line {table, aliases, rows}
describe: Layout summary as JSON       schema: pretty-print active config
```

### 5.9 Python-API flow

Code importing `dbapi.database.Database` skips Click entirely:
`Database(root, schema)` → `resolve` → method call. The same methods the CLI uses
run under the same locks and journals; wrap multiple calls in
`with db.transaction():` for atomicity.

## 6. Testing, CI and release

* `python3 -m pytest --cov=. --cov-report=term-missing` (config in `pytest.ini`,
  `.coveragerc`, fails under 95%); `bash test.sh` for the isolated Bash smoke test.
* CI (`.github/workflows/ci.yml`) runs both on every push to any branch or tag and
  every pull request, in `python:X-slim` containers on `ubuntu-latest` for 3.9–3.13.
* `test/testish/` is reserved: the owner will port the suite to their own
  `testish` framework once it is extracted from the parent, after which it
  becomes the main test facility and pytest remains for the interim.
* Release: bump `version.py` (middle number up, last number 0), commit, annotate
  the tag `v-<version>-devonly`, push branch and tag. Never move
  `v-0.2.0-independence`. Releases to date: 0.2.0 (independence), 0.3.0 (full
  DBMS feature set).

## 7. Gotchas

* A header must not parse as a valid row, or reads will treat it as data on load.
* A list field defaults to `[]`; typed fields default to `None`;
  a `port` without a default is a hard error.
* Schema-changing commands reformat the schema JSON.
* Dropping the last table is rejected (the schema needs one).
* `where` matching is case-sensitive.
* Engine methods need resolved filenames; aliases are resolved by `db.resolve`.
* Unix only (`fcntl`).
