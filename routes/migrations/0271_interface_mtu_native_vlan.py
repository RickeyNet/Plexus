"""
Migration 0271: the MTU and the native VLAN of a port.

``interface_inventory`` gains ``mtu`` and ``native_vlan``, read by the
device collection (``netcontrol/routes/inventory_collection.py``) and
compared between the two ends of a link by the design checks
(``netcontrol/design_links.py``). 0: not read, which is what every row
stored before this migration holds until its device is collected again.

Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 271
DESCRIPTION = "The MTU and native VLAN of a port"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- interface_inventory is not in the base SCHEMA (migration 0042)
    await db.execute("ALTER TABLE interface_inventory ADD COLUMN IF NOT EXISTS mtu INTEGER NOT NULL DEFAULT 0")
    # rules: allow migration-column-in-schema -- interface_inventory is not in the base SCHEMA (migration 0042)
    await db.execute("ALTER TABLE interface_inventory ADD COLUMN IF NOT EXISTS native_vlan INTEGER NOT NULL DEFAULT 0")
    await db.commit()
