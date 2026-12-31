"""
Migration 0278: the measured values of topology (API-collected) entities.

A source that reads how much of something an entity uses (a VMware vSphere
host's CPU, memory, storage, disk latency and network traffic, a virtual
machine's, a datastore's space) stores it by metric name, apart from the
latency / jitter / loss columns of ``topology_entity_metrics``, which are
for link quality.

Adds:

  - topology_entity_values - one raw row per tracked entity, metric and
    collection. ``value`` is NULL when the collection did not read the
    metric: the history then shows a gap there, not a 0 and not a line
    drawn across it. Purged with the monitoring retention.
  - topology_entity_value_daily - one row per entity, UTC day and metric
    with the count, sum, lowest and highest of the values read that day,
    added to as each collection is recorded. Purged with the SLA retention,
    so a window longer than the raw retention still has a value per day.

Values are double precision: a datastore's size in bytes does not fit a
single-precision number. Timestamps are written by Plexus as UTC
``YYYY-MM-DD HH:MM:SS`` text. Every step is idempotent.
"""

from __future__ import annotations

VERSION = 278
DESCRIPTION = "Add the measured values of topology entities and their daily rollups"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS topology_entity_values (
            id           BIGSERIAL PRIMARY KEY,
            provider     TEXT    NOT NULL,
            org_ref      INTEGER NOT NULL DEFAULT 0,
            entity_type  TEXT    NOT NULL,
            entity_id    TEXT    NOT NULL,
            metric       TEXT    NOT NULL,
            sampled_at   TEXT    NOT NULL DEFAULT '',
            value        DOUBLE PRECISION
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_topo_entity_values_entity "
        "ON topology_entity_values (provider, org_ref, entity_type, entity_id, sampled_at)"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_topo_entity_values_at ON topology_entity_values (sampled_at)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS topology_entity_value_daily (
            id           BIGSERIAL PRIMARY KEY,
            provider     TEXT    NOT NULL,
            org_ref      INTEGER NOT NULL DEFAULT 0,
            entity_type  TEXT    NOT NULL,
            entity_id    TEXT    NOT NULL,
            day          TEXT    NOT NULL,
            metric       TEXT    NOT NULL,
            sample_count INTEGER NOT NULL DEFAULT 0,
            sum_value    DOUBLE PRECISION NOT NULL DEFAULT 0,
            min_value    DOUBLE PRECISION,
            max_value    DOUBLE PRECISION,
            UNIQUE (provider, org_ref, entity_type, entity_id, day, metric)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_topo_entity_value_daily_day ON topology_entity_value_daily (day)")
    await db.commit()
