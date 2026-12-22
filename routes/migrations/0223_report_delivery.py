"""
Migration 0223: a scheduled report run keeps how its delivery went.

- ``report_runs.delivery_status``: ``''`` (the report names no channel),
  ``sent`` or ``failed``; ``delivery_channel``: the notification channel's
  name; ``delivery_error``: why a delivery failed (secrets removed).

The columns are also in the base schema (``routes.database.SCHEMA``), which
runs first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 223
DESCRIPTION = "Report run delivery result"


async def up(db) -> None:
    for column in ("delivery_status", "delivery_channel", "delivery_error"):
        await db.execute(f"ALTER TABLE report_runs ADD COLUMN IF NOT EXISTS {column} TEXT NOT NULL DEFAULT ''")
    await db.commit()
