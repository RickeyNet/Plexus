"""
Migration 0230: add the per-source IPAM automatic reconciliation toggle.

Adds:
  - ipam_sources.auto_reconcile (default off)
"""

from __future__ import annotations

VERSION = 230
DESCRIPTION = "Add per-source IPAM automatic reconciliation toggle"


async def up(db) -> None:
    await db.execute(
        """
        ALTER TABLE ipam_sources
        ADD COLUMN IF NOT EXISTS auto_reconcile INTEGER NOT NULL DEFAULT 0
        """
    )
    await db.commit()
