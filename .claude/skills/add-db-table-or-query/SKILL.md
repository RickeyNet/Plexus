---
name: add-db-table-or-query
description: Use when adding a Plexus database table, column, index or migration, or a query function in routes/db/ - anything that changes routes/database.py SCHEMA or routes/migrations/.
---

# Add a table, column or query function

## Inputs

- `agent-index/backend/database.md`: "The facade", "Dialect", "Connections and
  transactions", "Shared query helpers", "Schema and migrations"
  (line ranges: `agent-index/generated/sections/backend-database.md`).
- Folder rules: `routes/migrations/CLAUDE.md`, `routes/db/CLAUDE.md`.
- Map: `agent-index/generated/db-tables.md`. Code: `SCHEMA` in `routes/database.py`
  (outline it), the `routes/db/<domain>.py` module you extend.

## What a change breaks

`python tools/build_agent_index.py --impact <table>` prints its query functions,
callers, routes, hooks and candidate tests (pipe a large one to grep);
`agent-index/generated/impact/` has only its counts. For one column:

1. Grep it in `routes/db/`: query functions and their callers there; add each
   `SELECT *` of the table.
2. Grep those names in the printed entry.
3. Grep it in `netcontrol/`, `routes/`, `templates/`, frontend `src/`: code
   reading it.

## A table or column

1. Grep `agent-index/generated/db-tables.md`: it may already exist.
2. Add `CREATE TABLE IF NOT EXISTS` (or the column) to `SCHEMA` in
   `routes/database.py`. High-volume tables use `BIGINT PRIMARY KEY AUTOINCREMENT`
   (see migration `0177_bigint_event_keys.py`). A main table also gets a line in
   the module docstring's `Tables:` list. Migration-only table: column in the
   migration alone.
3. Add `routes/migrations/<next>_<name>.py` with the same DDL (`ADD COLUMN IF NOT
   EXISTS` for columns) plus indexes and constraints. An index, constraint or view
   on a new column goes in the migration only: the base schema runs first on an
   installed database whose table lacks the column.
4. If the table must report `lastrowid` without `RETURNING`, add it to
   `_INSERT_ID_TABLES` (prefer `RETURNING id`).
5. Run `tests/test_schema_index_order.py`, the domain test file, and
   `python tools/upgrade_check.py --from-ref HEAD` (needs Postgres; otherwise say
   CI covers it).

## A query function

1. Grep `routes/db/` for an existing one; extend it with a parameter rather than copy.
2. Put it in `routes/db/<domain>.py`. A new domain is a new module with a
   docstring, `__all__`, and a `from routes.db.<domain> import *` line at the end
   of `routes/database.py` (alphabetical).
3. Add the name to `__all__`; `_dbcore.get_db(read_only=True)` for reads,
   try/finally `close()`, `commit()` after writes; bind every value with `?`;
   build dynamic fragments only from trusted constants (`# nosec B608` with a reason).
4. Object scope: take `group_ids: Iterable[int] | None`, filter in SQL
   (see `get_monitoring_summary`, `job_scope_condition`).
5. Tests in `tests/test_<domain>*.py`; they run on Postgres (`PLEXUS_TEST_PG_URL`,
   see `agent-index/testing-and-ci.md`).

Finish: `python tools/verify.py` (it rebuilds the agent index).
