#!/usr/bin/env bash
# Smoke-test the public interface without any application's files or settings.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
export DBAPI_SCHEMA="$root/example/schema.json"
export DBAPI_DATA_DIR="$work/test tables"
mkdir "$DBAPI_DATA_DIR"
cp "$root"/example/tables/*.db "$DBAPI_DATA_DIR/"
cd "$work"

dbapi() { python3 "$root/db.py" "$@"; }
reject() {
    if dbapi "$@" >out.log 2>error.log; then
        printf 'Unexpected success for %s\n' "$*" >&2
        exit 1
    fi
    grep -q '^Error:' error.log
}

[[ $(dbapi get books b1 author.name) == 'Sam Lee' ]]
[[ $(dbapi query objects.shelves.s1.items.author.name) == '["Sam Lee"]' ]]
[[ $(dbapi query objects.shelves.s1.books.b1.authors.a1.name) == 'Sam Lee' ]]
dbapi add authors '{"name":"A. Kim","id":"a2"}'
printf '%s\n' '{"id":"b2","author":"a2","title":"Dunes","topics":["sand","wind"],"notes":"A\nB <:_:> C"}' |
    dbapi add books
dbapi add shelves '{"id":"s2","items":["b2","b1"]}'
[[ $(dbapi query objects.shelves.s2.items.author.name) == '["A. Kim", "Sam Lee"]' ]]
[[ $(dbapi get books.db b2 notes) == $'A\nB <:_:> C' ]]
[[ $(dbapi read authors | wc -l) -eq 2 ]]
[[ $(wc -l < "$DBAPI_DATA_DIR/books.db") -eq 2 ]]
grep -Fq 'b2 <:_:> Dunes <:_:> a2 <:_:> :sand::wind:' "$DBAPI_DATA_DIR/books.db"
reject add authors '{"id":"a1"}'
reject add authors '{"id":"a3","year":2026}'
reject add books '{"id":"bad","topics":["first::second"]}'
reject get authors absent
reject query objects.books.b1.authors.a2.name
reject read ../authors.db

# Check the Python interface with a second, unrelated schema and delimiter.
python3 - "$root" <<'PY'
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from database import Database

schema = Path("notes.json")
schema.write_text(json.dumps({"delimiter": " | ", "tables": {
    "notes.txt": {"id": "text", "message": "text"}}, "aliases": {"notes": "notes.txt"}}))
table = Path("notes.txt")
table.touch()
db = Database(Path.cwd(), schema)
db.add(db.resolve("notes"), {"id": "n1", "message": "hello"})
assert table.read_text() == "n1 | hello\n"
with db.lock(True):
    db.save_locked("notes.txt", {"id": "n1", "message": "updated"}, replace=True)
with db.lock(False):
    assert db.query("objects.notes.n1.message") == "updated"

# A consumer with a port field should never inherit application defaults.
device_schema = Path("devices.json")
device_schema.write_text(json.dumps({"delimiter": " | ", "tables": {
    "devices.db": {"id": "text", "port": "port"}}}))
Path("devices.db").touch()
devices = Database(Path.cwd(), device_schema)
try:
    devices.add("devices.db", {"id": "server"})
except ValueError as exc:
    assert "port" in str(exc)
else:
    raise AssertionError("An omitted port must not be assigned automatically")
devices.add("devices.db", {"id": "server", "port": 4321})
assert devices.get("devices.db", "server", "port") == "4321"
PY
[[ $(dbapi --data-dir . --schema notes.json get notes n1 message) == updated ]]
echo PASS
