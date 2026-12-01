"""
Migration 0150: when an alert's condition cleared, for the alert lifecycle.

``monitoring_alerts.cleared_at`` (UTC text, NULL = not cleared): the time
the source saw the condition gone (``resolve_monitoring_alerts``).
``monitoring_alerts.auto_clear`` (0/1): the source resolves the alert
itself when the condition clears (the poll's alerts). An operator's
acknowledgement of such an alert holds it until it clears: a poll that
still sees the condition counts on it instead of opening a new alert
(``create_monitoring_alert`` with ``hold_acknowledged``).

The alerts acknowledged before the upgrade count as cleared when they were
acknowledged, so none of them is held. Two indexes: the newest closed
alert of a key (the hold and cooldown lookup), and the alerts of a host
an operator acknowledged that have not cleared yet (the keys a poll may
resolve). Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 150
DESCRIPTION = "Add monitoring_alerts.cleared_at and auto_clear for the alert lifecycle"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS cleared_at TEXT")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS auto_clear INTEGER NOT NULL DEFAULT 0")
    await db.execute(
        """UPDATE monitoring_alerts SET cleared_at = COALESCE(acknowledged_at, created_at)
           WHERE acknowledged = 1 AND cleared_at IS NULL"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_closed_dedup
           ON monitoring_alerts (dedup_key, id) WHERE acknowledged = 1"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_held_host
           ON monitoring_alerts (host_id) WHERE acknowledged = 1 AND auto_clear = 1 AND cleared_at IS NULL"""
    )
    await db.commit()
