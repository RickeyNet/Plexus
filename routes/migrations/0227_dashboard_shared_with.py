"""
Migration 0227: share a custom dashboard by role.

``dashboards.shared_with`` is a JSON rule ``{"roles": [...], "groups": [...]}``
naming the user roles and access group ids that may view the dashboard. Empty
(the default) shares it with nobody, so every existing dashboard stays its
owner's only. Changing a dashboard stays with its owner and admins.
"""

from __future__ import annotations

VERSION = 227
DESCRIPTION = "Add dashboards.shared_with to share a custom dashboard by role"


async def up(db) -> None:
    await db.execute("ALTER TABLE dashboards ADD COLUMN IF NOT EXISTS shared_with TEXT NOT NULL DEFAULT ''")
    await db.commit()
