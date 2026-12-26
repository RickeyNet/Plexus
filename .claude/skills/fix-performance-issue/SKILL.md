---
name: fix-performance-issue
description: Use when a Plexus page, query, poll loop or endpoint is slow, when working a TODO.md "Performance Audit" item, or when making a perf change (N+1 queries, missing index, event-loop stall, big payload, slow frontend load).
---

# Fix a performance issue

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/database.md`: "Connections and transactions", "Shared
  query helpers", "Schema and migrations", "Retention", "Gotchas"
  (`agent-index/generated/sections/backend-database.md`).
- `agent-index/backend/monitoring.md`: "Retention: raw vs rollups", "Gotchas".
- Folder rules: `routes/db/CLAUDE.md`, `routes/migrations/CLAUDE.md`,
  `netcontrol/static/frontend/CLAUDE.md`.
- Backlog: `TODO.md`, "Performance Audit". Index mechanics: the
  `add-db-table-or-query` skill.

## Steps

1. Measure first: time the slow call on a test database before and after, and
   count statements with the shared `count_queries` fixture (`tests/conftest.py`)
   or `tests/query_counter.py` (`count_statements`, `statements_counted`).
   Dev box timings are ratios.
2. Remember the cause: one event loop and one asyncpg pool serve polls and
   requests, so sync work in an `async def` stalls every user.
3. Queries: replace per-row queries with one set-based statement; newest row
   per host via `latest_row_lateral`; `executemany` or one `INSERT ... SELECT`
   for batches; `get_db(read_only=True)` for reads; page and scope in SQL;
   drop unread columns from lists.
4. Indexes: `CREATE INDEX IF NOT EXISTS` in a new migration (model
   `0142_add_perf_indexes_drop_unused_flow_indexes.py`); drop unused indexes on
   hot insert tables. A big rewrite or backfill runs in bounded background
   steps (`0146_interface_ts_rollups.py`, `netcontrol/key_widening.py`).
5. Retention: delete through `chunked_delete`; give the timestamp column an
   index; prune every growing table and update `DATA_RETENTION.md`.
6. Off the loop: CPU or disk work goes to `asyncio.to_thread`,
   `run_long_blocking` or `run_in_process` (`netcontrol/executors.py`), or
   `mask_off_loop`. Reuse one SNMP engine per host (`device_snmp_engine`).
7. Repeat reads: cache through `PayloadCache` and `json_response` in
   `netcontrol/payload_cache.py`; drop the entry on every write. Annotate
   handler returns for the direct JSON path. Subnet matching uses `PrefixIndex`.
8. Frontend: lazy tabs with `lazyNamed`; mount modals only while open; pass the
   abort signal; set `staleTime` and slow polls; long lists use `useShowMore`.
9. Keep behaviour: a test pins the old results and the bounded query count
   (`tests/test_offloop_cpu_work.py`, `tests/test_payload_cache.py`).
10. Record: tick the TODO item with a "Done" note and follow-ups; move a
    finished audit to `DONE.md`. A change operators notice gets a CHANGELOG
    `Performance:` entry with the measured before and after.

Finish: `python tools/verify.py` (it rebuilds the agent index).
