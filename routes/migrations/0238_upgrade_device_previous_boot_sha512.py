"""
Migration 0238: the SHA-512 of the image a device ran before Activate.

Adds ``upgrade_devices.previous_boot_sha512``. A switch can rewrite an image
when it reloads, so a rollback campaign accepts this value beside the server's.
No backfill: '' until the next Activate. Idempotent.
"""

from __future__ import annotations

VERSION = 238
DESCRIPTION = "Upgrade devices: SHA-512 of the image that ran before Activate"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS previous_boot_sha512 TEXT NOT NULL DEFAULT ''"
    )
    await db.commit()
