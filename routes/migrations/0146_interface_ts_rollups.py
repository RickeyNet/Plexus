"""
Migration 0146: 30-minute rollups of the interface time series.

The 7 d and 30 d interface charts bucketed raw ``interface_ts`` rows on
every request (about 400,000 rows for the 30 d view of a 48-port switch
polled every 5 minutes). ``interface_ts_rollups`` holds one row per host,
interface and 30-minute bucket: the sample count, the highest counter
readings, and the count, average and maximum of each rate, so the 30-minute
and 2-hour chart buckets are derived from it exactly.
``interface_ts_rollup_coverage`` records the span of buckets rolled up for
every host; the chart reads raw rows outside it.

Only the two empty tables and their indexes are created here; no row is
written. The metrics engine fills new buckets as they close and backfills
the stored history in bounded steps after startup (``netcontrol.routes
.metrics_engine.run_interface_rollup``). Every step is idempotent, and a
database created from the current SCHEMA already has both tables.
"""

from __future__ import annotations

VERSION = 146
DESCRIPTION = "Add interface_ts_rollups and interface_ts_rollup_coverage (filled after startup)"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS interface_ts_rollups (
            host_id         INTEGER NOT NULL,
            if_index        INTEGER NOT NULL,
            bucket_start    TIMESTAMPTZ NOT NULL,
            if_name         TEXT    NOT NULL DEFAULT '',
            if_speed_mbps   INTEGER DEFAULT 0,
            in_octets_max   BIGINT  DEFAULT 0,
            out_octets_max  BIGINT  DEFAULT 0,
            sample_count    INTEGER NOT NULL DEFAULT 0,
            in_rate_count   INTEGER NOT NULL DEFAULT 0,
            in_rate_avg     REAL    DEFAULT NULL,
            in_rate_max     REAL    DEFAULT NULL,
            out_rate_count  INTEGER NOT NULL DEFAULT 0,
            out_rate_avg    REAL    DEFAULT NULL,
            out_rate_max    REAL    DEFAULT NULL,
            utilization_count INTEGER NOT NULL DEFAULT 0,
            utilization_avg REAL    DEFAULT NULL,
            utilization_max REAL    DEFAULT NULL,
            PRIMARY KEY (host_id, if_index, bucket_start)
        )"""
    )
    # The foreign key under the name init_db gives it, so the next start's
    # SCHEMA pass finds it and adds no second one.
    await db.execute(
        "DO $$ BEGIN ALTER TABLE interface_ts_rollups ADD CONSTRAINT fk_interface_ts_rollups_host_id_hosts "
        "FOREIGN KEY (host_id) REFERENCES hosts(id) ON DELETE CASCADE; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_interface_ts_rollups_bucket_start ON interface_ts_rollups (bucket_start)"
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS interface_ts_rollup_coverage (
            id              INTEGER PRIMARY KEY,
            covered_from    TIMESTAMPTZ NOT NULL,
            covered_to      TIMESTAMPTZ NOT NULL
        )"""
    )
    await db.commit()
