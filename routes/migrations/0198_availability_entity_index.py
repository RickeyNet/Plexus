"""
Migration 0198: Index availability transitions by entity, newest last.

``availability_transitions(host_id, entity_type, entity_id, id)`` serves the
two hot reads of the newest state per entity:

  - ``get_down_host_states`` (every host-down evaluation): its per-host
    ``ORDER BY id DESC LIMIT 1`` read every host transition of every host
    (the old index is ordered by time, not id); it now reads the newest
    index entries only.
  - ``get_last_availability_states`` (twice per host per poll): its
    ``MAX(id) GROUP BY entity_id`` read every transition row of the host
    over the 400-day SLA retention; it is now an index-only scan.

Idempotent.
"""

from __future__ import annotations

VERSION = 198
DESCRIPTION = "Index availability transitions by entity for the newest state"


async def up(db) -> None:
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_avail_transitions_entity "
        "ON availability_transitions (host_id, entity_type, entity_id, id)"
    )
    await db.commit()
