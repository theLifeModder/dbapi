import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from database import Database  # noqa: E402


@pytest.fixture
def root():
    return ROOT


@pytest.fixture
def lib(tmp_path):
    """A writable copy of the example library: (data_dir, schema_path)."""
    data = tmp_path / "tables"
    shutil.copytree(ROOT / "example" / "tables", data)
    schema = tmp_path / "schema.json"
    shutil.copy(ROOT / "example" / "schema.json", schema)
    return data, schema


@pytest.fixture
def db(lib):
    return Database(*lib)


def make_schema(tmp_path, tables, **extra):
    """Write a schema and empty tables, returning a Database."""
    config = {"delimiter": " | ", "tables": tables, **extra}
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps(config))
    for name in tables:
        (data / name).touch()
    return Database(data, schema)


@pytest.fixture
def make(tmp_path):
    return lambda tables, **extra: make_schema(tmp_path, tables, **extra)
