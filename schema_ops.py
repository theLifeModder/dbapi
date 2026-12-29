"""Schema changes that keep the schema file and every table file consistent."""
import json

if __package__:
    from .query import cell_text
    from .storage import Layout, base_of, validate_config
else:
    from query import cell_text
    from storage import Layout, base_of, validate_config


def _apply(db, mutate, convert=None, act=None):
    """Validate the changed schema, then rewrite tables and schema as one transaction."""
    with db.transaction():
        config = db.clone_config()
        mutate(config)
        validate_config(config)
        layouts = {name: Layout(config, name) for name in config["tables"]}
        plans = {table: _convert(db, table, layouts[table], fn) for table, fn in (convert or {}).items()}
        if act:
            act()
        for table, lines in plans.items():
            db.replace_lines(db.open_table_path(table), lines)
        text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
        db.write_bytes(db.schema_path, text.encode("utf-8"))
        db.configure(config)


def _convert(db, table, layout, fn):
    old = db.load(table)
    lines = list(old.lines)
    for number, record in old.rows:
        try:
            lines[number] = layout.encode(fn(record))
        except ValueError as exc:
            raise ValueError(f"{old.path}:{number + 1}: {exc}") from exc
    return lines


def _field(db, table, name=None, exists=True):
    table = db.resolve(table)
    if name is not None and (name in db.layouts[table].fields) != exists:
        state = "does not exist" if exists else "already exists"
        raise ValueError(f"Field {name!r} {state} in {table}")
    return table


def _prune(config, table, name):
    """Remove every schema reference to one field of one table."""
    config.get("defaults", {}).get(table, {}).pop(name, None)
    config.get("on_delete", {}).get(table, {}).pop(name, None)
    required = config.get("required", {})
    if table in required:
        required[table] = [n for n in required[table] if n != name]
    unique = config.get("unique", {})
    if table in unique:
        unique[table] = [g for g in unique[table]
                         if name not in ([g] if isinstance(g, str) else g)]


def create_table(db, name, fields, alias=None, header=None):
    if name in db.layouts:
        raise ValueError(f"Table {name!r} already exists")
    path = db.open_table_path(name)

    def mutate(config):
        config["tables"][name] = fields
        if alias:
            config.setdefault("aliases", {})[alias] = name
        if header is not None:
            config.setdefault("headers", {})[name] = header

    def create():
        db.write_bytes(path, (header + "\n" if header else "").encode("utf-8"))

    _apply(db, mutate, act=create)


def drop_table(db, table):
    table = db.resolve(table)
    for other, layout in db.layouts.items():
        for field, target in layout.targets.items():
            if target == table and other != table:
                raise ValueError(f"Cannot drop {table}: {other}/{field} references it")
    path = db.open_table_path(table)

    def mutate(config):
        del config["tables"][table]
        config["aliases"] = {a: t for a, t in config.get("aliases", {}).items() if t != table}
        for section in ("defaults", "headers", "required", "unique", "auto_id", "on_delete"):
            config.get(section, {}).pop(table, None)

    _apply(db, mutate, act=lambda: db.remove_file(path) if path.exists() else None)


def rename_table(db, table, new):
    table = db.resolve(table)
    if new in db.layouts:
        raise ValueError(f"Table {new!r} already exists")
    old_path, new_path = db.open_table_path(table), db.open_table_path(new)

    def rename(mapping):
        return {(new if key == table else key): value for key, value in mapping.items()}

    def mutate(config):
        tables = {}
        for name, fields in config["tables"].items():
            tables[new if name == table else name] = {
                field: kind.replace(f":{table}", f":{new}") if kind.endswith(f":{table}") else kind
                for field, kind in fields.items()}
        config["tables"] = tables
        config["aliases"] = {a: new if t == table else t for a, t in config.get("aliases", {}).items()}
        for section in ("defaults", "headers", "required", "unique", "auto_id", "on_delete"):
            if section in config:
                config[section] = rename(config[section])

    def move():
        if old_path.exists():
            db.write_bytes(new_path, old_path.read_bytes())
            db.remove_file(old_path)

    _apply(db, mutate, act=move)


def add_column(db, table, name, kind, default=None, position=None):
    table = _field(db, table, name, exists=False)

    def mutate(config):
        items = list(config["tables"][table].items())
        items.insert(len(items) if position is None else position, (name, kind))
        config["tables"][table] = dict(items)
        if default is not None:
            config.setdefault("defaults", {}).setdefault(table, {})[name] = default

    _apply(db, mutate, convert={table: lambda record: record})


def drop_column(db, table, name):
    table = _field(db, table, name)
    if name == "id":
        raise ValueError("Cannot drop the id field")

    def mutate(config):
        del config["tables"][table][name]
        _prune(config, table, name)

    _apply(db, mutate, convert={table: lambda record: {k: v for k, v in record.items() if k != name}})


def rename_column(db, table, name, new):
    table = _field(db, table, name)
    _field(db, table, new, exists=False)
    if name == "id":
        raise ValueError("Cannot rename the id field")

    def mutate(config):
        config["tables"][table] = {(new if k == name else k): v for k, v in config["tables"][table].items()}
        for section in ("defaults", "on_delete"):
            fields = config.get(section, {}).get(table)
            if fields and name in fields:
                config[section][table] = {(new if k == name else k): v for k, v in fields.items()}
        required = config.get("required", {})
        if table in required:
            required[table] = [new if n == name else n for n in required[table]]
        unique = config.get("unique", {})
        if table in unique:
            unique[table] = [new if g == name else [new if n == name else n for n in g] if isinstance(g, list) else g
                             for g in unique[table]]

    _apply(db, mutate, convert={table: lambda record: {(new if k == name else k): v for k, v in record.items()}})


def retype_column(db, table, name, kind):
    table = _field(db, table, name)
    if name == "id":
        raise ValueError("Cannot change the type of the id field")

    def mutate(config):
        config["tables"][table][name] = kind
        defaults = config.get("defaults", {}).get(table, {})
        value = defaults.get(name)
        if value is not None and base_of(kind) in ("text", "prose") and not isinstance(value, (str, list)):
            defaults[name] = cell_text(value)

    def convert(record):
        value = record[name]
        if base_of(kind) in ("text", "prose") and not isinstance(value, (str, list)):
            value = cell_text(value)
        return {**record, name: value}

    _apply(db, mutate, convert={table: convert})
