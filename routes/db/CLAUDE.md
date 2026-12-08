# Query modules: rules for this folder

Guide: `agent-index/backend/database.md`. Steps: the `add-db-table-or-query` skill.

- Callers use `routes.database` (`db.<fn>`), never these modules directly: each
  module lists its functions in `__all__`, and `routes/database.py` re-exports
  them with a `from routes.db.<domain> import *` line.
- Grep this folder before writing a query; extend an existing function with a
  parameter rather than adding a near copy.
- Bind every value with `?`. Build a dynamic fragment (column list, `IN (?, ?)`)
  only from trusted constants and mark it `# nosec B608` with the reason.
- Reads use `get_db(read_only=True)`; always close in `finally`; `commit()` after
  writes. Large deletes use `chunked_delete`.
- Lists that users see filter by object scope in SQL (`group_ids`; see
  `job_scope_condition`), not in Python after the fetch.
- Tests run on a real Postgres (`PLEXUS_TEST_PG_URL`); a mocked database proves
  nothing about the dialect translation.
