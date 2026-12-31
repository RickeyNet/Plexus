# Database layer (Postgres via a SQLite-style dialect)

Read this when you write SQL, add a table/column/index, add a `db.<fn>` helper, write a migration,
or touch retention. [../generated/db-tables.md](../generated/db-tables.md) indexes table definitions
and direct SQL references (dynamically composed queries may be absent). Every `routes/db/*.py` module has a one-line
summary in [../generated/backend-files/](../generated/backend-files/README.md). Before changing a table, grep
[../generated/impact/](../generated/impact/README.md): its query functions, their callers, routes, hooks and
candidate tests (for a large table, `python tools/build_agent_index.py --impact <table>`). Ops view: `docs/database-backends.md`.
No `generated/` folder? Run `python tools/build_agent_index.py` first.

## Key files

| File | What it owns |
|---|---|
| `routes/database.py` (~4k lines; `SCHEMA` alone is ~2.6k) | Engine check, dialect translator, `_PostgresConnectionCompat`, pool, `get_db`, `chunked_delete`, `init_db`, `SCHEMA`, star re-exports of `routes/db/*` |
| `routes/db/<domain>.py` (~80 modules) | The actual query functions, one module per domain, each with `__all__` |
| `routes/db/latest_rows.py`, `like.py`, `scalars.py` | Shared SQL building blocks (not re-exported) |
| `routes/db/change_events.py` | `@tracks_changes` object-change events |
| `routes/db/object_scope.py` | Access-group scope rules and group → host/tenant/site keys |
| `routes/migrations/runner.py`, `routes/migrations/<NNNN>_*.py` | Versioned migrations |
| `tools/upgrade_check.py` | CI check: start current code on the previous build's database |
| `netcontrol/db_errors.py` | Map DB errors to 409/422 responses |

Do not read `routes/database.py` whole: grep `^def \|^async def \|^class ` or read by offset.

## The facade: how `db.<fn>` reaches `routes/db/*.py`

- Callers do `import routes.database as db` and call `await db.get_host(...)`.
- The bottom of `routes/database.py` does `from routes.db.<domain> import *` for each domain module; each module's `__all__` decides what lands on the facade.
- Domain modules import the core back: `import routes.database as _dbcore` and `from routes.database import rows_to_list, row_to_dict, _LOGGER, _is_unique_violation` (circular import is fine because the star imports sit at the end of `database.py`). They open connections with `_dbcore.get_db()`.
- **Not** star re-exported (import them explicitly): `latest_rows`, `like`, `scalars`, `change_events`, `object_scope`, `os_cves`, `hyperv`, `server_agents`, `snmp_engine`, `sync`.
- Find where `db.foo` lives: `grep -rn "def foo" routes/db/`.

## Dialect (translated per statement by `_plan_statement`, LRU-cached)

| You write | Runs on Postgres as |
|---|---|
| `?` placeholders | `$1..$N` (`_convert_qmark_to_dollar_params`; skips `?` inside single quotes only) |
| `datetime('now')` | `NOW()::text` |
| `datetime('now', '-7 days')`, `datetime('now', '-' \|\| ? \|\| ' days')`, `datetime(col, '+' \|\| other \|\| ' seconds')` | `(... ::timestamptz - interval)::text` (`_convert_sqlite_datetime_modifiers_to_postgres`); other shapes fall through and error |
| `INSERT OR IGNORE` | `INSERT ... ON CONFLICT DO NOTHING` |
| DDL: `INTEGER PRIMARY KEY AUTOINCREMENT` / `BIGINT PRIMARY KEY AUTOINCREMENT` / `DEFAULT (datetime('now'))` / `BLOB` / `REAL` | `SERIAL` / `BIGSERIAL` / `DEFAULT NOW()` / `BYTEA` / `DOUBLE PRECISION` (`_convert_sqlite_schema_to_postgres`) |

- Postgres-native SQL is fine too (`NOW()`, `::int`, `INTERVAL`, `RETURNING`, `LATERAL`, `ON CONFLICT ... DO UPDATE`, `jsonb`).
- Most legacy timestamp columns are `TEXT` (ISO strings); newer ones are `TIMESTAMPTZ`. Compare a `TIMESTAMPTZ` column with `_dbcore._now_minus_expr("hours")` (one bound int param), not `datetime('now', ...)` (that yields text).
- A `TEXT` time column filled by a `NOW()` default holds `2026-01-02 03:04:05.6+00`, which sorts before an ISO `2026-01-02T...` of the same day: compare it with a Python moment through `_time_compare(col, ">=", moment)` (SQL and two params; compares as times, keeps the column's index usable), not `col >= ?` with ISO text. A route reads that moment from a query parameter with `netcontrol.routes.shared.time_param` (400 when it is no time).
- Other expression helpers in `routes/database.py`: `_minute_bucket_expr(col, n)`, `_minutes_between_expr(a, b)`, `_safe_dynamic_update(table, ["col = ?"...], values, where, val)` (validates column names).

## Connections and transactions

```python
db = await _dbcore.get_db(read_only=True)   # get_db() for writes
try:
    cursor = await db.execute("SELECT ... WHERE id = ?", (x,))
    return rows_to_list(await cursor.fetchall())
finally:
    await db.close()                         # mandatory
```

- `get_db()` returns a `_ConnProxy` over `_PostgresConnectionCompat` from an asyncpg pool (`_get_pg_pool`, sized by `_db_pool_settings`). A nested `get_db()` in the same task (contextvar `_held`) **reuses the same connection** and sees its uncommitted rows; asking for write inside a `read_only=True` section raises.
- sqlite3-style implicit transactions: the first write opens one; `await db.commit()` / `rollback()` end it. A failed statement undoes only itself (savepoint), so try/except upserts work. Releasing with an open transaction rolls it back (warning logged).
- `async with db.atomic():` runs several statements as one unit without per-statement savepoints; do not commit inside it.
- `cursor.lastrowid` is set only for `RETURNING` statements or tables in `_INSERT_ID_TABLES` (auto-appended `RETURNING id`). New tables: write `INSERT ... RETURNING id` and use `fetch_required_scalar`.
- A lock held for longer than a transaction, across processes: `db.SessionLock(space, name)` (`routes/db/session_locks.py`), on a connection outside the pool; ask `held()` before the step it guards.
- `cursor.rowcount` works for UPDATE/DELETE (parsed from the status).
- `row_to_dict` / `rows_to_list` turn `asyncpg.Record` into dicts.
- Postgres errors: `_is_unique_violation(exc)`, `_is_foreign_key_violation(exc)`; routes get 409/422 automatically via `netcontrol.db_errors.client_error_for`.

## Shared query helpers (reuse these)

| Helper | Does |
|---|---|
| `routes.db.latest_rows.latest_row_lateral(table, match_sql, alias, outer=False)` | `CROSS/LEFT JOIN LATERAL (SELECT * ... ORDER BY id DESC LIMIT 1)`: newest row per outer row, index-friendly (vs `GROUP BY`/`MAX(id)`) |
| `routes.db.like.search_clause(columns, search, params)` | Case-insensitive substring match over columns with escaped `LIKE ... ESCAPE '\'`; appends params; `""` when blank |
| `routes.db.like.like_contains(s)` / `like_prefix(p)` | Escaped `LIKE` patterns |
| `routes.db.scalars.fetch_scalar(cursor, default)` / `fetch_required_scalar(cursor, what)` | First column of first row; required form raises `MissingRowError` |
| `_dbcore.chunked_delete(table, where_sql, params)` | Retention delete in 5000-row chunks, one commit per chunk (`ctid = ANY(ARRAY(...))`) |
| `routes.db.jobs.host_ids_json_condition`, `job_scope_condition`, `job_finished_condition` | Job filters, incl. object scope |
| `routes.db.object_scope.get_group_scope_keys(group_ids)` | Host/tenant/site ids reachable from inventory groups |
| `routes.db.change_events.tracks_changes(type, action, id_arg=...)` | Decorate a mutation to emit object-change events (webhooks, change log) |
| `netcontrol.authz_cache.invalidates` | Decorate writes that change users/groups/permissions |
| `netcontrol.secret_fields.seal_secret_paths/open_secret_paths`, `routes.crypto.encrypt/decrypt` | Secrets at rest |

## Schema and migrations

- `init_db()` (called from `lifespan`) runs `_init_postgres` (every `CREATE ... IF NOT EXISTS` of `POSTGRES_SCHEMA`; inline FKs stripped and re-added as `ALTER TABLE` afterwards) and then `run_migrations(db)`.
- `run_migrations`: `pg_advisory_lock`, `schema_migrations` table, `_bootstrap_baseline` (marks 1-32 applied on an existing DB), applies missing versions in order, each `up(db)` then recorded; failure rolls back and stops startup.
- Migration file `routes/migrations/<NNNN>_<snake_name>.py` exposes `VERSION = N`, `DESCRIPTION = "..."`, `async def up(db)`; idempotent (`IF NOT EXISTS`), dialect SQL, ends with `await db.commit()`. Template: `0176_job_template_pin.py`.
- **The rule (AGENTS.md):** the base schema runs before migrations on every start, and on an installed DB `CREATE TABLE IF NOT EXISTS` is a no-op. So:
  - new table → in `SCHEMA` **and** in a migration;
  - new column → in the table in `SCHEMA` **and** `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in a migration;
  - an index/constraint/view that uses a new column → **migration only** (in `SCHEMA` it fails with `UndefinedColumnError` on upgrade). Guarded by `tests/test_schema_index_order.py`. <!-- rules: allow doc-name -- an asyncpg error class -->
- `tools/upgrade_check.py --from-ref <ref>` builds a DB with the old commit's `init_db()`, starts the working tree on it twice, diffs tables/columns against a fresh DB, and fails when a built-in compliance rule stored by the old commit is not rewritten to the tree's. CI runs it against the last green default-branch build. Needs `PLEXUS_TEST_PG_URL`.
- Plugins: `run_plugin_migrations(db, plugin, package, table_prefix)` with `plugin_statement_violations` guarding table names.

## Retention

- Each domain owns `delete_old_*` / `prune_*` / `purge_*` functions (e.g. `routes/db/monitoring.py::delete_old_monitoring_polls`, `routes/db/jobs.py::delete_expired_jobs`) called from the owning background loop (`_job_retention_cleanup_loop` in `netcontrol/app.py`, the monitoring/metrics loops - see `agent-index/backend/monitoring.md`).
- Large tables: use `chunked_delete`; give the timestamp column an index in the migration.

## Recipes: add a table, column or query function

Steps: the `add-db-table-or-query` skill (`.claude/skills/add-db-table-or-query/SKILL.md`).

## Gotchas

- `?` is always a placeholder outside single quotes: Postgres JSONB `?`/`?|` operators and `?` inside comments or double-quoted identifiers break. Use `jsonb_exists()` etc. <!-- rules: allow doc-name -- a Postgres function -->
- Monkeypatching `db.fn` in tests patches the facade attribute only; code in the same domain module calling `fn` directly is not patched.
- `datetime('now', ...)` returns text; comparing it to a `TIMESTAMPTZ` column fails (`timestamptz >= text`).
- Forgetting `await db.close()` leaks a pool connection; forgetting `commit()` silently rolls back at release.
- A read helper called inside a write section shares that connection (sees uncommitted rows); a `read_only=True` outer section cannot host a write helper.
- Migrations 1-32 are the folded v1.0.0 baseline: never edit them; never renumber; one file per version.
- NUL bytes are stripped from parameters (`_strip_nuls_from_params`); `$N::text` params are coerced to `str`.
