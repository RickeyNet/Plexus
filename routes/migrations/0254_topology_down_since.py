"""
Migration 0254: since when a collected entity has been down.

``state_since`` restarts at every state change, a collection that reads the
entity as ``unknown`` included, so a rule's "down for more than N days" could
not use it. ``topology_entity_state.down_since`` is kept from the first
``down`` reading until the entity is ``up`` or ``degraded`` again; '' when it
is not in such a period.

A stored entity that is down or unknown gets it from its history: the first
change to ``down`` since it was last up or degraded (history from before the
row was first seen belongs to a removed one). A down one with no history left
gets its ``state_since``.

Idempotent.
"""

from __future__ import annotations

VERSION = 254
DESCRIPTION = "Keep since when an integration entity has been down"

_SAME_ENTITY = """t.provider = topology_entity_state.provider AND t.org_ref = topology_entity_state.org_ref
    AND t.entity_type = topology_entity_state.entity_type AND t.entity_id = topology_entity_state.entity_id
    AND t.transition_at >= topology_entity_state.first_seen"""


async def up(db) -> None:
    # topology_entity_state is created by migration 0075, not the base SCHEMA, so
    # its columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- topology_entity_state is not in the base SCHEMA (migration 0075)
    await db.execute("ALTER TABLE topology_entity_state ADD COLUMN IF NOT EXISTS down_since TEXT NOT NULL DEFAULT ''")
    await db.execute(
        f"""UPDATE topology_entity_state
            SET down_since = COALESCE(
                (SELECT MIN(t.transition_at) FROM topology_availability_transitions t
                 WHERE {_SAME_ENTITY} AND t.new_state = 'down'
                   AND t.transition_at > COALESCE(
                       (SELECT MAX(t.transition_at) FROM topology_availability_transitions t
                        WHERE {_SAME_ENTITY} AND t.new_state IN ('up', 'degraded')), '')),
                CASE WHEN state = 'down' THEN state_since ELSE '' END)
            WHERE state IN ('down', 'unknown') AND down_since = ''"""  # nosec B608 - fixed text only
    )
    await db.commit()
