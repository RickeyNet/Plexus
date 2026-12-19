"""
Migration 0228: keep each time an alert cleared and came back.

An alert that auto-resolves and is raised again inside the cooldown reuses
its row (cleared time emptied, raised time unchanged), so the device charts
showed only the first raise. ``monitoring_alert_reopens`` keeps the clear and
the return of each such reopening, removed with its alert. Reopenings before
this migration were not kept and stay lost. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 228
DESCRIPTION = "Add monitoring_alert_reopens so chart marks keep an alert's earlier clears and returns"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_alert_reopens (
               id          BIGINT PRIMARY KEY AUTOINCREMENT,
               alert_id    BIGINT NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
               cleared_at  TEXT   NOT NULL,
               reopened_at TEXT   NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alert_reopens_alert
           ON monitoring_alert_reopens (alert_id, id)"""
    )
    await db.commit()
