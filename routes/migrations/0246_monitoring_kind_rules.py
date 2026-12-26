"""
Migration 0246: standing choices not to monitor a kind of inventory device.

Adds ``monitoring_kind_rules``: a device type, a device category, a model or
several of them; every host that has them all is treated as monitoring mode
off (``routes.db.monitoring_kinds``). Starts empty. Idempotent.
"""

from __future__ import annotations

VERSION = 246
DESCRIPTION = "Stop monitoring kinds of inventory devices"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS monitoring_kind_rules (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            device_type     TEXT    NOT NULL DEFAULT '',
            device_category TEXT    NOT NULL DEFAULT '',
            model           TEXT    NOT NULL DEFAULT '',
            enabled         INTEGER NOT NULL DEFAULT 1,
            created_by      TEXT    NOT NULL DEFAULT '',
            created_at      TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.commit()
