"""
Migration 0192: the notices each alert's notification channels were sent.

``monitoring_alert_notifications`` keeps one row per channel and notice of
an alert (``event`` ``raised`` or ``resolved``): whether it was delivered
(``ok``), after how many attempts and, when the channel gave up, the error
text without the channel's secrets. The alert page's timeline reads it
(``GET /api/monitoring/alerts/{id}``). A row goes with its alert (retention,
host removal). New table and index only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 192
DESCRIPTION = "Record the notices each alert's notification channels were sent"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_alert_notifications (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
               channel_id      TEXT    NOT NULL DEFAULT '',
               channel_name    TEXT    NOT NULL DEFAULT '',
               channel_type    TEXT    NOT NULL DEFAULT '',
               event           TEXT    NOT NULL DEFAULT 'raised',
               ok              INTEGER NOT NULL DEFAULT 1,
               attempts        INTEGER NOT NULL DEFAULT 1,
               error           TEXT    NOT NULL DEFAULT '',
               sent_at         TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alert_notifications_alert
           ON monitoring_alert_notifications (alert_id, id)"""
    )
    await db.commit()
