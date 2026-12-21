"""
Migration 0226: saved map views.

``topology_saved_views`` keeps each user's named views of the topology map
(group, layout and overlays) as JSON. The shared node layout is untouched.
New table only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 226
DESCRIPTION = "Keep each user's named views of the topology map"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS topology_saved_views (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               name            TEXT    NOT NULL,
               state           TEXT    NOT NULL DEFAULT '{}',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               UNIQUE(user_id, name)
           )"""
    )
    await db.commit()
