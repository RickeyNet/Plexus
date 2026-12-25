"""
Migration 0245: a new install counts only the links between network devices.

``interface_down_alert_scope`` (**Interface down alerts** in Settings >
Monitoring) starts on ``network_links`` on a new install (no users yet: the
first one is made after the migrations). An installed one keeps its choice:
its stored one, or ``all`` when it never stored one, which stays the value
of a missing setting (``MONITORING_DEFAULTS``). So nothing is written there.

Idempotent: a stored ``monitoring`` row is never changed.
"""

from __future__ import annotations

import json

VERSION = 245
DESCRIPTION = "Interface down alerts: links between network devices on a new install"


async def up(db) -> None:
    await db.execute(
        """INSERT INTO auth_settings (key, value, updated_at)
           SELECT 'monitoring', ?, datetime('now')
           WHERE NOT EXISTS (SELECT 1 FROM users) AND NOT EXISTS (SELECT 1 FROM hosts)
           ON CONFLICT(key) DO NOTHING""",
        (json.dumps({"interface_down_alert_scope": "network_links"}),),
    )
    await db.commit()
