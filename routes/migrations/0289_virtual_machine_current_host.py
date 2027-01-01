"""Migration 0289: the host name last reported for a virtual machine.

An ESXi host need not be an inventory device. Existing machines have no
host name until the next vSphere sync can resolve their placement.
"""

from __future__ import annotations

VERSION = 289
DESCRIPTION = "Store the host name reported for a virtual machine"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- virtual_machines is created by migration 0100 only
    await db.execute("ALTER TABLE virtual_machines ADD COLUMN IF NOT EXISTS current_host TEXT")
    await db.commit()
