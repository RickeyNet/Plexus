"""
Migration 0193: who read each interface's stored counters.

``interface_stats.counter_source`` names the writer of a row's octet
counters: the monitoring poll (``poll``, 64-bit counters) or topology
discovery (``topology_hc`` / ``topology_32``). A rate is taken only between
two reads of the same writer, so their counters never share a baseline. Rows
written before have ``''``: the next read of each starts a new baseline. New
column only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 193
DESCRIPTION = "Record which reader wrote each interface's stored counters"


async def up(db) -> None:
    await db.execute("ALTER TABLE interface_stats ADD COLUMN IF NOT EXISTS counter_source TEXT NOT NULL DEFAULT ''")
    await db.commit()
