"""
Migration 0231: the way back of an upgraded device that boots an image file.

Adds to ``upgrade_devices``, for classic Cisco IOS:
  - previous_image - the image file that ran before Activate changed the
    boot variable;
  - previous_boot  - the boot variable as it was read then.

Both are written before the first change, so a restart of Plexus cannot lose
them. Existing rows get an empty text. Idempotent.
"""

from __future__ import annotations

VERSION = 231
DESCRIPTION = "Record the previous image and boot variable of an upgrade device"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS previous_image TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS previous_boot TEXT NOT NULL DEFAULT ''")
    await db.commit()
