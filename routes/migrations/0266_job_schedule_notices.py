"""
Migration 0266: a job schedule can tell notification channels how a run ended.

``job_schedules.notify_channel_ids``: the notification channels (a JSON
list of ids) its creator chose to hear when a run fails, ends partly done
or cannot start. ``notify_on_success``: also when it succeeds.

``job_schedule_runs.notified_at``: when the run's notice was settled:
stored in the notification outbox for each chosen channel, or found to be
owed to none. It is set in the transaction that stores the outbox rows, so
a run's notice is stored once.

Existing schedules choose no channel. The runs that are already over are
marked settled, so a channel chosen later hears nothing about them. Running
it again changes nothing for a run that has a notice or is still open.
"""

from __future__ import annotations

VERSION = 266
DESCRIPTION = "Job schedules: the notification channels that hear how a run ended"


async def up(db) -> None:
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS notify_channel_ids TEXT NOT NULL DEFAULT '[]'")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS notify_on_success INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE job_schedule_runs ADD COLUMN IF NOT EXISTS notified_at TEXT")
    await db.execute(
        "UPDATE job_schedule_runs SET notified_at = closed_at WHERE notified_at IS NULL AND closed_at IS NOT NULL"
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_job_schedule_runs_unnotified
           ON job_schedule_runs (id) WHERE notified_at IS NULL"""
    )
    await db.commit()
