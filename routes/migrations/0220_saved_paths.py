"""
Migration 0220: saved paths.

- ``saved_paths``: a path trace kept under a name, run on a schedule, with
  the run its result is expected to equal (``netcontrol/routes/saved_paths.py``,
  ``routes/db/saved_paths.py``).
- ``saved_path_runs``: its results; a run that said the same as the one
  before counts on that row.

Both are also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 220
DESCRIPTION = "Saved paths"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS saved_paths (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               name             TEXT    NOT NULL,
               source           TEXT    NOT NULL,
               source_node      TEXT    NOT NULL DEFAULT '',
               destination      TEXT    NOT NULL DEFAULT '',
               destination_node TEXT    NOT NULL DEFAULT '',
               destination_app  TEXT    NOT NULL DEFAULT '',
               protocol         TEXT    NOT NULL DEFAULT '',
               port             INTEGER,
               source_user      TEXT    NOT NULL DEFAULT '',
               scheduled        INTEGER NOT NULL DEFAULT 1,
               interval_seconds INTEGER NOT NULL DEFAULT 3600,
               alert_on_change  INTEGER NOT NULL DEFAULT 1,
               status           TEXT    NOT NULL DEFAULT 'unknown',
               verdict          TEXT    NOT NULL DEFAULT '',
               summary          TEXT    NOT NULL DEFAULT '',
               last_run_at      TIMESTAMPTZ,
               last_changed_at  TIMESTAMPTZ,
               last_error       TEXT    NOT NULL DEFAULT '',
               last_run_id      BIGINT,
               expected_run_id  BIGINT,
               alerted          INTEGER NOT NULL DEFAULT 0,
               claimed_at       TIMESTAMPTZ,
               created_by       TEXT    NOT NULL DEFAULT '',
               created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               updated_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_paths_name ON saved_paths (LOWER(name))")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS saved_path_runs (
               id               BIGINT PRIMARY KEY AUTOINCREMENT,
               saved_path_id    INTEGER NOT NULL REFERENCES saved_paths(id) ON DELETE CASCADE,
               started_at       TIMESTAMPTZ NOT NULL,
               last_seen_at     TIMESTAMPTZ NOT NULL,
               run_count        INTEGER NOT NULL DEFAULT 1,
               as_of            TIMESTAMPTZ,
               verdict          TEXT    NOT NULL DEFAULT '',
               summary          TEXT    NOT NULL DEFAULT '',
               changed          INTEGER NOT NULL DEFAULT 0,
               fingerprint      TEXT    NOT NULL DEFAULT '',
               result           TEXT    NOT NULL DEFAULT '{}'
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_saved_path_runs_path ON saved_path_runs (saved_path_id, id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_saved_path_runs_seen ON saved_path_runs (last_seen_at)")
    await db.commit()
