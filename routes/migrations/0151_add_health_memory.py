"""
Migration 0151: the polled health checks' per-host memory survives a restart.

Adds ``health_memory`` (``netcontrol.health_memory``, ``routes.db.health_memory``):
one row per remembered item of a host, keyed by ``(host_id, scope,
item_key)``. ``scope`` names the memory and its part (``bgp_peer:<peer
table>``, ``ospf_neighbor:seen``, ``ha:<table>:role``, ...), ``value`` is
JSON, ``seen_at`` the time the item was last seen healthy (for the rows
without one, the time the row was written). Rows go with their host.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 151
DESCRIPTION = "Add health_memory, the health checks' per-host memory"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS health_memory (
            host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            scope TEXT NOT NULL,
            item_key TEXT NOT NULL,
            value TEXT NOT NULL DEFAULT 'null',
            seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (host_id, scope, item_key)
        )
        """
    )
    await db.commit()
