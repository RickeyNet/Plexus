"""
Migration 0241: turning a not monitored rule off without deleting it.

Adds ``topology_monitoring_rules.enabled``; a rule already stored stays on.
Idempotent.
"""

from __future__ import annotations

VERSION = 241
DESCRIPTION = "Not monitored rules can be turned off"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE topology_monitoring_rules ADD COLUMN IF NOT EXISTS enabled INTEGER NOT NULL DEFAULT 1"
    )
    await db.commit()
