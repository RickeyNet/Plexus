"""
Migration 0169: route table monitoring (``netcontrol.route_monitor``,
``routes.db.route_history``, docs/monitoring.md "Route table monitoring").

Adds:

- ``route_changes``: one row per prefix that was added, withdrawn or
  changed (next hops, protocol, distance or metric) between two route table
  reads of a host, with the time, the VRF, and the route before and after.
  The current table stays the host's newest ``route_snapshots`` row (no
  copy per poll); the rows go with their host (``ON DELETE CASCADE``) and
  are pruned at the monitoring ``retention_days``.
- ``route_watches``: the prefixes an operator expects in the table of one
  host, or of every host of one inventory group (exactly one of the two
  set), with an optional expected next hop. A watched prefix that is
  missing, or whose next hop changes, raises an alert.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 169
DESCRIPTION = "Add route_changes and route_watches"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS route_changes (
            id                  BIGSERIAL PRIMARY KEY,
            host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            changed_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            vrf                 TEXT    NOT NULL DEFAULT '',
            prefix              TEXT    NOT NULL,
            change              TEXT    NOT NULL,
            protocol_before     TEXT    NOT NULL DEFAULT '',
            protocol_after      TEXT    NOT NULL DEFAULT '',
            next_hops_before    TEXT    NOT NULL DEFAULT '',
            next_hops_after     TEXT    NOT NULL DEFAULT '',
            distance_before     INTEGER,
            distance_after      INTEGER,
            metric_before       BIGINT,
            metric_after        BIGINT
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_route_changes_host_time ON route_changes (host_id, changed_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_route_changes_host_prefix ON route_changes (host_id, prefix)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_route_changes_changed_at ON route_changes (changed_at)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS route_watches (
            id                  SERIAL PRIMARY KEY,
            group_id            INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
            host_id             INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
            vrf                 TEXT    NOT NULL DEFAULT '',
            prefix              TEXT    NOT NULL,
            expected_next_hop   TEXT    NOT NULL DEFAULT '',
            note                TEXT    NOT NULL DEFAULT '',
            created_by          TEXT    NOT NULL DEFAULT '',
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CHECK ((group_id IS NULL) <> (host_id IS NULL))
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_route_watches_host ON route_watches (host_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_route_watches_group ON route_watches (group_id)")
    await db.commit()
