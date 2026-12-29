# AGENTS.md

dbapi is a file-based DBMS (Python 3.9+, Click 8, Unix `fcntl`). Read
[README.md](README.md) (user manual) and
[doc/implementation.README.md](doc/implementation.README.md) (internals,
program flow) first; [doc/HANDOFF.md](doc/HANDOFF.md) has history and constraints.

## Commands

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest --cov=. --cov-report=term-missing   # must stay >= 95%
bash test.sh                                          # Bash smoke test
python3 db.py --help
```

## Rules

* Engine/format code is in top-level modules (`storage`, `table`, `query`, `database`,
  `schema_ops`, `transfer`); CLI parsing only in `db.py`. Keep the dual-import
  pattern (`if __package__: from .x … else: from x …`).
* Every write goes through `db.transaction()`; never write table files directly.
* Never execute code from schemas or rows. Keep consumer-specific code out of
  dbapi (`project/bin/` and `project/scripts/` stay empty `.gitkeep` directories).
* Tests go in `test/pytest/` (use the `lib` fixture; never touch `example/`).
  `test/testish/` is reserved for the future testish suite.
* Update README.md and doc/implementation.README.md with every behavior change.
* Do not add a license without asking the owner. Never move tag `v-0.2.0-independence`.
* Release: bump `version.py` (middle number, last number 0), commit, annotated tag
  `v-<version>-devonly`, push branch and tag.
