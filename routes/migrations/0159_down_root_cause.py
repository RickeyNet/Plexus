"""
Migration 0159: down root cause beyond the neighbor links.

Adds:

  - host_dependencies - the manual "depends on" parents of an inventory host
    (``routes.db.host_dependencies``): a parent is one more way in to the
    host for the host down root cause (``netcontrol.host_reachability``).
    Both ends go with their host.
  - group_dependencies - the parents of every host of an inventory group
    that has none of its own (a remote site behind one WAN router). The
    rows go with their group or their parent host.
  - topology_entity_state.behind_json - for an API-collected entity that is
    down behind another one (or behind a down inventory host), what it is
    behind (``netcontrol.routes.entity_root_cause``); '' otherwise.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 159
DESCRIPTION = "Add host and group dependencies and the entity behind state"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS host_dependencies (
            host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            parent_host_id  INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (host_id, parent_host_id),
            CHECK (host_id <> parent_host_id)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_host_dependencies_parent ON host_dependencies (parent_host_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS group_dependencies (
            group_id        INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
            parent_host_id  INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (group_id, parent_host_id)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_group_dependencies_parent ON group_dependencies (parent_host_id)")
    await db.execute("ALTER TABLE topology_entity_state ADD COLUMN IF NOT EXISTS behind_json TEXT NOT NULL DEFAULT ''")
