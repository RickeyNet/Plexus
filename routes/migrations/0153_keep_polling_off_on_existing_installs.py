"""
Migration 0153: keep monitoring polling off on an install that never turned
it on.

Polling is on by default from this release (``MONITORING_DEFAULTS`` in
``netcontrol/routes/state.py``). An install that has inventory hosts and no
saved monitoring settings (``auth_settings`` row ``monitoring``) ran with
the old default, off; without this it would start to ping every host after
the upgrade. Such an install gets the row ``{"enabled": false}``; the other
settings keep their defaults.

Nothing is written when a ``monitoring`` row exists (the admin's choice
stands) or when there are no hosts (a new install starts with polling on).
Running it again changes nothing: the row exists by then.
"""

from __future__ import annotations

import json

VERSION = 153
DESCRIPTION = "Keep monitoring polling off where hosts exist and it was never configured"


async def up(db) -> None:
    await db.execute(
        """INSERT INTO auth_settings (key, value, updated_at)
           SELECT 'monitoring', ?, datetime('now')
           WHERE EXISTS (SELECT 1 FROM hosts)
           ON CONFLICT(key) DO NOTHING""",
        (json.dumps({"enabled": False}),),
    )
    await db.commit()
