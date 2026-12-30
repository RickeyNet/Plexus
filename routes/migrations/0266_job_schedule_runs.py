"""
Migration 0266: what a job schedule decided for each start that came due.

``job_schedule_runs``: one row per schedule and start, for good: the job
that was made, or why there is none (missed, skipped, refused). The unique
key on ``(schedule_id, due_utc)`` is what lets two servers that share the
database make one job for a start between them.

``job_schedules.active_run_id``: the run whose job has not ended yet, so no
other start is made meanwhile. ``last_release_utc``: when the last such job
ended.

Existing schedules get no rows. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 266
DESCRIPTION = "Job schedule runs: the job each due start made, or why none was made"


async def up(db) -> None:
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS active_run_id INTEGER")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS last_release_utc TEXT")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS job_schedule_runs (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               schedule_id     INTEGER NOT NULL REFERENCES job_schedules(id) ON DELETE CASCADE,
               due_utc         TEXT    NOT NULL,
               local_time      TEXT    NOT NULL DEFAULT '',
               utc_offset      TEXT    NOT NULL DEFAULT '',
               revision        INTEGER NOT NULL DEFAULT 0,
               decided_at      TEXT    NOT NULL,
               missed_from_utc TEXT,
               missed_to_utc   TEXT,
               deadline_utc    TEXT,
               outcome         TEXT    NOT NULL,
               reason          TEXT    NOT NULL DEFAULT '',
               job_id          INTEGER UNIQUE REFERENCES jobs(id) ON DELETE SET NULL,
               job_status      TEXT    NOT NULL DEFAULT '',
               closed_at       TEXT,
               UNIQUE (schedule_id, due_utc)
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_job_schedule_runs_open
           ON job_schedule_runs (deadline_utc) WHERE closed_at IS NULL"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_job_schedules_active_run
           ON job_schedules (active_run_id) WHERE active_run_id IS NOT NULL"""
    )
    await db.commit()
