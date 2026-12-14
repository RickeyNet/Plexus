"""
Migration 0197: notices wait for their notification channel in a stored outbox.

``notification_outbox`` keeps one row per notice and channel until the channel
has sent it or given up (``netcontrol/routes/notification_channels.py``), so a
restart or a channel edit loses none. A sender claims rows with a lease
(``claimed_by``, ``claimed_until``), highest ``severity_rank`` first; a retry
waits for ``next_attempt_at``. New table and index only; running it again
changes nothing.
"""

from __future__ import annotations

VERSION = 197
DESCRIPTION = "Store the notices waiting for each notification channel"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS notification_outbox (
               id               BIGINT PRIMARY KEY AUTOINCREMENT,
               channel_id       TEXT        NOT NULL,
               severity_rank    INTEGER     NOT NULL DEFAULT 1,
               payload          TEXT        NOT NULL DEFAULT '{}',
               attempts         INTEGER     NOT NULL DEFAULT 0,
               last_error       TEXT        NOT NULL DEFAULT '',
               next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               claimed_by       TEXT        NOT NULL DEFAULT '',
               claimed_until    TIMESTAMPTZ,
               created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_notification_outbox_channel
           ON notification_outbox (channel_id, severity_rank DESC, id)"""
    )
    await db.commit()
