"""
Migration 0264: job schedules, a saved job run once or on a calendar.

``job_schedules``: the saved job, the person it runs as (``creator_id``),
their own credential (by id), the time zone and rule, what the creator
reviewed (the saved job's version, its task and the digest of its
instruction text), the state and the next due instant in UTC.

Existing saved jobs get no schedule. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 264
DESCRIPTION = "Job schedules: a saved job run once or on a calendar, as the person who made the schedule"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS job_schedules (
               id                INTEGER PRIMARY KEY AUTOINCREMENT,
               name              TEXT    NOT NULL,
               creator_id        INTEGER REFERENCES users(id) ON DELETE SET NULL,
               creator_name      TEXT    NOT NULL DEFAULT '',
               saved_job_id      INTEGER REFERENCES saved_jobs(id) ON DELETE SET NULL,
               saved_job_name    TEXT    NOT NULL DEFAULT '',
               saved_job_version INTEGER NOT NULL DEFAULT 0,
               playbook_id       INTEGER,
               template_sha256   TEXT,
               credential_id     INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
               time_zone         TEXT    NOT NULL,
               rule_json         TEXT    NOT NULL DEFAULT '{}',
               state             TEXT    NOT NULL DEFAULT 'enabled',
               reason            TEXT    NOT NULL DEFAULT '',
               revision          INTEGER NOT NULL DEFAULT 1,
               next_due_utc      TEXT,
               last_consumed_utc TEXT,
               created_at        TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at        TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_by        TEXT    NOT NULL DEFAULT ''
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_job_schedules_due
           ON job_schedules (next_due_utc, id) WHERE state = 'enabled'"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_job_schedules_creator ON job_schedules (creator_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_job_schedules_saved_job ON job_schedules (saved_job_id)")
    await db.commit()
