"""
Migration 0232: how many stack members reload with an upgrade device.

Adds ``upgrade_devices.stack_members``, read from classic Cisco IOS devices:
1 for a standalone switch or a router. Existing rows get 0, not read yet; the
next step run on the device fills it in. Idempotent.
"""

from __future__ import annotations

VERSION = 232
DESCRIPTION = "Record the number of stack members of an upgrade device"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS stack_members INTEGER NOT NULL DEFAULT 0")
    await db.commit()
