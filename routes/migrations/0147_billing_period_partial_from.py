"""
Migration 0147: mark a billing period whose samples begin after it does.

Adds:
  - billing_periods.partial_from - when the interface's stored samples
    began after the period's start, the time they began (UTC,
    ``YYYY-MM-DDTHH:MM:SS``); ``''`` when the period is covered from its
    start. Interface samples are kept a fixed number of days
    (``netcontrol.routes.metrics_engine.INTERFACE_TS_RETENTION_DAYS``), so
    a period generated long after it ended is computed from the part of it
    that is still stored; a circuit newer than its first period has the
    same gap. The 95th percentile of such a period covers only that part.

Existing rows keep ``''``: whether they were partial was not recorded.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 147
DESCRIPTION = "Record where a billing period's samples begin when that is after its start"


async def up(db) -> None:
    await db.execute("ALTER TABLE billing_periods ADD COLUMN IF NOT EXISTS partial_from TEXT NOT NULL DEFAULT ''")
    await db.commit()
