"""
Migration 0271: when the notice that an approval step of a workflow run
waits was settled (``netcontrol/workflow_notices.py``).

Adds to ``workflow_run_steps``:
  - notified_at - set in the transaction that stores the notice in the
    notification outbox, so two servers or a restart send it once. NULL: not
    settled yet. A step that waited before this migration gets its notice
    at the next pass.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 271
DESCRIPTION = "Workflow runs: when the notice of a waiting approval step was settled"


async def up(db) -> None:
    await db.execute("ALTER TABLE workflow_run_steps ADD COLUMN IF NOT EXISTS notified_at TEXT")
    await db.commit()
