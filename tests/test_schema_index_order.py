"""The base schema runs before the migrations on every startup.

``CREATE TABLE IF NOT EXISTS`` leaves an existing table as it is, so a column
a later migration adds is missing when the base schema runs on an upgraded
database. An index in the base schema that names such a column fails there
(``UndefinedColumnError``) and stops startup before the migration that adds
the column can run. Those indexes belong in their migration only.
"""

from __future__ import annotations

import re
from pathlib import Path

import routes.database as db_module

MIGRATIONS = Path(db_module.__file__).resolve().parent / "migrations"
# Migrations 1-32 are the v1.0.0 baseline, folded into the base schema and
# marked applied without running (routes/migrations/runner.py).
BASELINE_LAST = 32

_ADD_COLUMN = re.compile(r"ALTER TABLE\s+(\w+)\s+ADD COLUMN(?:\s+IF NOT EXISTS)?\s+(\w+)", re.I)
_INDEX = re.compile(r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS\s+(\w+)\s+ON\s+(\w+)\s*([^;]*);", re.I | re.S)


def _columns_added_by_migrations() -> dict[tuple[str, str], int]:
    added: dict[tuple[str, str], int] = {}
    for path in sorted(MIGRATIONS.glob("[0-9]*.py")):
        version = int(path.name.split("_", 1)[0])
        if version <= BASELINE_LAST:
            continue
        for table, column in _ADD_COLUMN.findall(path.read_text(encoding="utf-8")):
            added.setdefault((table.lower(), column.lower()), version)
    return added


def test_base_schema_indexes_no_column_a_migration_adds():
    added = _columns_added_by_migrations()
    problems = []
    for name, table, body in _INDEX.findall(db_module.SCHEMA):
        for (t, column), version in added.items():
            if t == table.lower() and re.search(rf"\b{column}\b", body, re.I):
                problems.append(f"{name}: {table}.{column} (added by migration {version:04d})")
    assert problems == [], "create these indexes in their migration only: " + "; ".join(problems)
