"""
Migration 0243: the alerts that start a diagnosis runbook.

A runbook saved before this names none, so nothing starts by itself.

Idempotent.
"""

from __future__ import annotations

VERSION = 243
DESCRIPTION = "Add the alerts that start a diagnosis runbook"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE diagnosis_runbooks ADD COLUMN IF NOT EXISTS on_alerts_json TEXT NOT NULL DEFAULT '[]'"
    )
    await db.commit()
