"""
Migration 0208: the tickets ticketing channels open for alerts.

``alert_external_tickets`` keeps, per alert and notification channel, the
ServiceNow incident or Jira issue the channel opened
(``netcontrol/alert_tickets.py``): later notices of the alert add to it and
close it, and the inbound acknowledge / resolve route finds the alert by it.
New table and indexes only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 208
DESCRIPTION = "Keep the ServiceNow incident or Jira issue a notification channel opened for an alert"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS alert_external_tickets (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
               channel_id      TEXT    NOT NULL,
               provider        TEXT    NOT NULL,
               external_id     TEXT    NOT NULL DEFAULT '',
               external_key    TEXT    NOT NULL DEFAULT '',
               status          TEXT    NOT NULL DEFAULT 'open',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_external_tickets_alert_channel
           ON alert_external_tickets (alert_id, channel_id)"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_alert_external_tickets_external
           ON alert_external_tickets (provider, external_id)"""
    )
    await db.commit()
