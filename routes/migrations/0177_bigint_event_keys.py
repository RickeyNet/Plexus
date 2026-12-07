"""
Migration 0177: 64-bit keys for the tables that grow with every poll or event.

A SERIAL key stops at 2,147,483,647 and deleted rows do not give values
back, so a table that takes a row per poll or per received event runs out
in its lifetime on a busy install. ``netcontrol.key_widening`` holds the
list of tables and does the work: here, the ones small enough to rewrite
within the upgrade's startup budget, smallest first; the rest are widened
in the background after startup. A table that is 64-bit already (a fresh
database, whose SCHEMA has BIGINT keys, or a second run) is left alone.
"""

from __future__ import annotations

from netcontrol.key_widening import widen_in_migration

VERSION = 177
DESCRIPTION = "BIGINT keys for per-poll and per-event tables (large tables follow in the background)"


async def up(db) -> None:
    await widen_in_migration(db)
    await db.commit()
