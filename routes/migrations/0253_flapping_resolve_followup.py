"""
Migration 0253: which resolves of flapping alerts have been followed up.

After a person resolves the flapping alert of a collected device, link or
tunnel, the next flapping check raises the down alert of one that is still
down. ``monitoring_alerts.resolve_followed_up`` is that alert's
``resolved_at`` once the check has done so, so it happens once, also across a
restart. The index keeps the check, run every minute, off the other alerts.

Idempotent.
"""

from __future__ import annotations

VERSION = 253
DESCRIPTION = "Keep which resolved flapping alerts were followed up"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS resolve_followed_up TEXT")
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_topology_flapping
           ON monitoring_alerts (dedup_key, id) WHERE metric = 'topology flapping'"""
    )
    await db.commit()
