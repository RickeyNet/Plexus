"""
Migration 0259: an OPNsense firewall that can no longer be connected to
(``netcontrol.routes.opnsense_reach``, docs/meraki-alerts.md "Likely outage
cause").

Adds to ``meraki_orgs``:

- ``unreachable_since``: when the first of the failed connections in a row
  was ('' when the last collection did not fail that way);
- ``address_unread``: 1 from a change of the source's address until a
  collection of it works.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 259
DESCRIPTION = "Add when a source's device could no longer be connected to"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- meraki_orgs is not in the base SCHEMA (migration 0064)
    await db.execute("ALTER TABLE meraki_orgs ADD COLUMN IF NOT EXISTS unreachable_since TEXT NOT NULL DEFAULT ''")
    # rules: allow migration-column-in-schema -- meraki_orgs is not in the base SCHEMA (migration 0064)
    await db.execute("ALTER TABLE meraki_orgs ADD COLUMN IF NOT EXISTS address_unread INTEGER NOT NULL DEFAULT 0")
    await db.commit()
