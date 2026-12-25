"""
Migration 0239: what a restart of Plexus needs to know about a cut-off Activate.

Adds ``upgrade_devices.restart_note``: ``reload_sent`` once Activate sends the
reload, ``told`` once a start has written its warning. No backfill. Idempotent.
"""

from __future__ import annotations

VERSION = 239
DESCRIPTION = "Upgrade devices: reload sent, and restart warning written"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS restart_note TEXT NOT NULL DEFAULT ''")
    await db.commit()
