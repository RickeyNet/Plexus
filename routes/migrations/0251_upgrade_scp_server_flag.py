"""
Migration 0251: remember that Plexus turned a switch's SCP server on.

``upgrade_devices.scp_server_enabled`` is set before the upgrade tool turns the
server on to push an image, and cleared once it is off again, so that a run cut
off by a restart turns it off on the next Transfer.

Idempotent.
"""

from __future__ import annotations

VERSION = 251
DESCRIPTION = "Record an SCP server turned on for an upgrade"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS scp_server_enabled INTEGER NOT NULL DEFAULT 0"
    )
    await db.commit()
