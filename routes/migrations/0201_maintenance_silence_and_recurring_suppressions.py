"""
Migration 0201: maintenance windows that silence alerts and are left out of
SLA; recurring alert suppressions.

Adds to ``maintenance_windows``:
  - silence_alerts - 1: while the window is in force the alerts of the
    hosts of its groups (every host when it covers none) are suppressed.
  - exclude_from_sla - 1: the window's time is left out of those hosts'
    SLA and availability uptime.

Adds to ``alert_suppressions``:
  - recurrence - ``none`` (one shot, as before), ``daily``, ``weekly`` or
    ``monthly``: ``starts_at``..``ends_at`` is the first occurrence.
  - weekday_mask - the weekdays of a weekly suppression (bit 0 = Monday).

Existing rows keep the old behaviour (0 / ``none``). Idempotent.
"""

from __future__ import annotations

VERSION = 201
DESCRIPTION = "Maintenance windows that silence alerts and leave SLA; recurring alert suppressions"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE maintenance_windows ADD COLUMN IF NOT EXISTS silence_alerts INTEGER NOT NULL DEFAULT 0"
    )
    await db.execute(
        "ALTER TABLE maintenance_windows ADD COLUMN IF NOT EXISTS exclude_from_sla INTEGER NOT NULL DEFAULT 0"
    )
    await db.execute("ALTER TABLE alert_suppressions ADD COLUMN IF NOT EXISTS recurrence TEXT NOT NULL DEFAULT 'none'")
    await db.execute("ALTER TABLE alert_suppressions ADD COLUMN IF NOT EXISTS weekday_mask INTEGER NOT NULL DEFAULT 0")
    await db.commit()
