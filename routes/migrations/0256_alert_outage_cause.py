"""
Migration 0256: the likely cause of an outage on its alert.

Adds ``monitoring_alerts.outage_cause``, the JSON object (cause, confidence,
evidence) of an availability alert for a site or uplink that is down
(``netcontrol.alert_outage_cause``). No backfill: NULL means no cause, as on
every alert raised before. Idempotent.
"""

from __future__ import annotations

VERSION = 256
DESCRIPTION = "Alerts: likely outage cause"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS outage_cause TEXT")
    await db.commit()
