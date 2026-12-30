"""
Migration 0273: what a job hands to the steps after it in a workflow
(``netcontrol/workflow_engine.py``).

Adds to ``jobs``:
  - outputs_json - the values the task declared and emitted, and the ids of
    the devices that finished and that failed, written with the job's final
    status. NULL: a job that ended before this migration, or one whose end
    no runner reported. Such a job hands on no value, and a step that would
    run only on its devices is held.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 273
DESCRIPTION = "Jobs: the values and device lists a job hands to a workflow"


async def up(db) -> None:
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS outputs_json TEXT")
    await db.commit()
