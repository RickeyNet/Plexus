"""
Migration 0248: which Plexus server works on a diagnosis run.

``diagnosis_runs.server`` is the name of that server's lock
(``netcontrol/diagnosis_runner.py``, ``ServerSign``), so a start can tell the
runs of a server that died. Runs stored before have none and are closed only
once they are stale, as before.

Idempotent.
"""

from __future__ import annotations

VERSION = 248
DESCRIPTION = "Record which server works on a diagnosis run"


async def up(db) -> None:
    await db.execute("ALTER TABLE diagnosis_runs ADD COLUMN IF NOT EXISTS server TEXT NOT NULL DEFAULT ''")
    await db.commit()
