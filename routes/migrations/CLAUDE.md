# Migrations: rules for this folder

Guide: `agent-index/backend/database.md`. Steps: the `add-db-table-or-query` skill.

- **Base schema and migration both.** `routes.database.SCHEMA` runs before the
  migrations on every start, and on an installed database
  `CREATE TABLE IF NOT EXISTS` does nothing. A new table goes in `SCHEMA` and in
  a migration; a new column goes in the table in `SCHEMA` and in a migration as
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. A table only a migration creates
  (`agent-index/generated/db-tables.md` names no base schema for it) takes the
  column in a migration alone, under a `# rules: allow
  migration-column-in-schema -- <why>` comment (`0188_meraki_client_ip6.py`).
- **Indexes, constraints and views on a new column go in the migration only.**
  In `SCHEMA` they fail with `UndefinedColumnError` on upgrade <!-- rules: allow doc-name -- an asyncpg error class -->
  (`tests/test_schema_index_order.py` guards this).
- **A foreign key on a new column:** inline in `SCHEMA`; the migration adds the
  bare column, then the constraint by init's name (as `0206` does).
- **File shape:** `<NNNN>_<snake_name>.py` with the next free number, `VERSION = N`,
  `DESCRIPTION = "..."`, `async def up(db)` that is idempotent and ends with
  `await db.commit()`. Template: `0176_job_template_pin.py`.
- **Never edit or renumber a shipped migration.** Installed databases have
  recorded it as applied; fix forward with a new one.
- **Portable dialect:** `?` placeholders, `datetime('now', ...)`,
  `INSERT OR IGNORE`; `routes/database.py` translates them for Postgres.
- **A slow migration blocks startup.** Rewriting a big table belongs in a
  background job (see `0177_bigint_event_keys.py` and `netcontrol/key_widening.py`).
- **Verify:** `tests/test_schema_index_order.py`, the domain tests, and
  `python tools/upgrade_check.py --from-ref HEAD` (needs `PLEXUS_TEST_PG_URL`;
  CI runs it against the last published build). Then
  `python tools/build_agent_index.py` (the table map reads migrations).
