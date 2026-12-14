"""
Migration 0209: saved searches of the event viewer.

``event_saved_searches`` keeps each user's named searches of Monitoring >
Events (the received syslog messages and SNMP traps): the filters as JSON.
New table only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 209
DESCRIPTION = "Keep each user's named searches of the received syslog messages and traps"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS event_saved_searches (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               name            TEXT    NOT NULL,
               filters         TEXT    NOT NULL DEFAULT '{}',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               UNIQUE(user_id, name)
           )"""
    )
    await db.commit()
