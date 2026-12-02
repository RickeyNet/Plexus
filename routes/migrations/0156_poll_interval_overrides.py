"""
Migration 0156: per-group and per-host monitoring poll intervals.

Adds:
  - inventory_groups.poll_interval_seconds - the poll interval of the
    group's hosts, or NULL to use the global monitoring interval.
  - hosts.poll_interval_seconds - the host's own poll interval, or NULL to
    use its group's (else the global one).

The effective interval of a host and the admin-set floor are worked out in
``netcontrol.poll_schedule``. Existing rows stay NULL: every host keeps the
global interval until an admin sets an override.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 156
DESCRIPTION = "Add per-group and per-host monitoring poll intervals"


async def up(db) -> None:
    await db.execute("ALTER TABLE inventory_groups ADD COLUMN IF NOT EXISTS poll_interval_seconds INTEGER")
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS poll_interval_seconds INTEGER")
    await db.commit()
