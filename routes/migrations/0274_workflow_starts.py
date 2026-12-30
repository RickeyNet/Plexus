"""
Migration 0274: a workflow started by a schedule or from chat
(``netcontrol/job_schedule_dispatch.py``, ``netcontrol/chatops/commands.py``).

Adds to ``job_schedules``:
  - target_kind - what the schedule starts: ``saved_job`` (every schedule
    from before this migration) or ``workflow``.
  - workflow_id, workflow_name, workflow_version - the workflow, its name
    for display and the version the creator reviewed.
  - workflow_commits - whether a step of it committed when it was reviewed.

Adds to ``job_schedule_runs``:
  - workflow_run_id - the workflow run a start made. NULL for a saved job's
    schedule and for a start that made none.

Adds to ``workflow_runs``:
  - started_via - ``''`` (by hand, every run from before this migration),
    ``schedule`` or ``chat``.

Adds to ``chatops_job_presets``:
  - workflow_id - the workflow a preset starts. NULL for every preset from
    before this migration.

The ids are kept without a foreign key: a workflow or a run that was deleted
is one its id no longer finds. The first three tables are also in the base
schema (``routes.database.SCHEMA``), which runs first. Running it again
changes nothing.
"""

from __future__ import annotations

VERSION = 274
DESCRIPTION = "Workflows: started by a schedule or from chat"


async def up(db) -> None:
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS target_kind TEXT NOT NULL DEFAULT 'saved_job'")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS workflow_id INTEGER")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS workflow_name TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS workflow_version INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE job_schedules ADD COLUMN IF NOT EXISTS workflow_commits INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE job_schedule_runs ADD COLUMN IF NOT EXISTS workflow_run_id INTEGER")
    await db.execute("ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS started_via TEXT NOT NULL DEFAULT ''")
    # rules: allow migration-column-in-schema -- migration 0105 creates chatops_job_presets
    await db.execute("ALTER TABLE chatops_job_presets ADD COLUMN IF NOT EXISTS workflow_id INTEGER")
    await db.commit()
