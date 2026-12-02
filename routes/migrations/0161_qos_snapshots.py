"""
Migration 0161: QoS policy monitoring.

Adds ``qos_snapshots`` (``netcontrol.qos_health``, ``routes.db.qos``): one
row per host, the newest read of its class-based QoS statistics (the
classes of every service policy with their rates, as JSON text), for the
device page and the fleet view. The rows go with their host
(``ON DELETE CASCADE``); the per-class history is metric samples and their
rollups, so no history table is added.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 161
DESCRIPTION = "Add qos_snapshots"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS qos_snapshots (
            host_id         INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
            read_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            detail          TEXT    NOT NULL DEFAULT '{}'
        )
        """
    )
