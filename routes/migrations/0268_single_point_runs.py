"""
Migration 0268: single point of failure runs
(``netcontrol/routes/single_points.py``, ``routes/db/single_points.py``).

``single_point_runs`` holds one row per run of the check that lists the
devices, links and circuits whose loss alone cuts something off: who started
it, its progress, whether someone asked to cancel it and, once it ends, the
list as JSON. A unique index lets one row be ``running`` at a time.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 268
DESCRIPTION = "Add single_point_runs"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS single_point_runs (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               status           TEXT    NOT NULL DEFAULT 'running',
               started_by       TEXT    NOT NULL DEFAULT '',
               started_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               finished_at      TIMESTAMPTZ,
               claimed_at       TIMESTAMPTZ,
               cancel_requested INTEGER NOT NULL DEFAULT 0,
               done             INTEGER NOT NULL DEFAULT 0,
               total            INTEGER NOT NULL DEFAULT 0,
               phase            TEXT    NOT NULL DEFAULT '',
               error            TEXT    NOT NULL DEFAULT '',
               result           TEXT    NOT NULL DEFAULT ''
           )"""
    )
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_single_point_runs_running "
        "ON single_point_runs (status) WHERE status = 'running'"
    )
    await db.commit()
