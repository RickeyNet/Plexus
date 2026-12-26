"""
Migration 0242: the built-in "not monitored" rule for dormant Meraki devices.

Meraki calls a device dormant when it has not checked in for a week or more,
mostly old or shelved hardware. The rule is added turned on to a new install
(no users yet: the first one is made after the migrations) and turned off to
an installed one, so an update hides nothing by itself. It is an ordinary
rule afterwards: it can be turned on or off, changed or deleted, and is not
added again.

Idempotent.
"""

from __future__ import annotations

VERSION = 242
DESCRIPTION = "Add the built-in not monitored rule for dormant Meraki devices"


async def up(db) -> None:
    cursor = await db.execute("SELECT 1 FROM users LIMIT 1")
    enabled = 0 if await cursor.fetchone() else 1
    await db.execute(
        """
        INSERT INTO topology_monitoring_rules
            (provider, entity_type, raw_status, enabled, reason, created_by, created_at, updated_at)
        SELECT 'meraki', 'device', 'dormant', ?,
               'Built-in: Meraki calls a device dormant when it has not checked in for a week or more',
               'Plexus', datetime('now'), datetime('now')
        WHERE NOT EXISTS (
            SELECT 1 FROM topology_monitoring_rules
            WHERE created_by = 'Plexus' AND provider = 'meraki' AND raw_status = 'dormant'
        )
        """,
        (enabled,),
    )
    await db.commit()
