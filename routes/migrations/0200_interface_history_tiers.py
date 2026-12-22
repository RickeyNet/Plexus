"""
Migration 0200: interface history in tiers, ``interface_ts`` partitioned by day.

``interface_ts`` (the detail tier) becomes a table partitioned by
``sampled_at``, one partition per UTC day plus a default one, so the
retention drops a day's partition instead of deleting its rows one by one
(``routes/db/interface_history.py``). A partitioned table's key must hold
the partition column: it is ``(id, sampled_at)``.

Rewriting a big table at startup takes longer than the container health
check allows, so the table is swapped, catalog-only, as migration 0144
did: the old one becomes ``interface_ts_pre0144`` (its sequence and
primary key renamed with it, its other indexes dropped, the swap time in
its comment) and ``netcontrol.sample_history`` moves its rows into the new
table in the background, newest first. If a ``interface_ts_pre0144`` from
migration 0144 still exists, the current table's rows (none when both
migrations run in one start) are added to it and its swap time moved to
now. The new sequence starts above every id handed out; moved rows keep
theirs. An old table without rows is dropped here. A table that is
already partitioned is left alone.

The day partitions from the detail retention's first day to three days
ahead are created here; the downsampling loop creates later ones.

Also adds ``interface_ts_tiers`` and ``interface_ts_tier_coverage`` (the
hourly and daily tiers, filled after startup).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

VERSION = 200
DESCRIPTION = "Partition interface_ts by day (history moves later); add the hourly and daily interface tiers"

OLD = "interface_ts_pre0144"
# The detail retention's default (state.MONITORING_DEFAULTS
# interface_detail_retention_days) and the days created ahead.
DETAIL_DAYS = 35
AHEAD_DAYS = 3
COLUMNS = (
    "id, host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets, "
    "in_rate_bps, out_rate_bps, utilization_pct, sampled_at"
)


async def _fetchval(db, sql: str, params: tuple = ()):
    cursor = await db.execute(sql, params)
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def _relkind(db, name: str):
    return await _fetchval(
        db,
        "SELECT relkind::text FROM pg_class WHERE oid = to_regclass(current_schema() || '.' || ?)",
        (name,),
    )


def _day(day: date) -> str:
    return f"'{day:%Y-%m-%d} 00:00:00+00'"


async def _create_partitioned(db, start_id: int) -> None:
    await db.execute("CREATE SEQUENCE IF NOT EXISTS interface_ts_id_seq AS BIGINT")
    await db.execute(
        """CREATE TABLE interface_ts (
               id              BIGINT  NOT NULL DEFAULT nextval('interface_ts_id_seq'),
               host_id         INTEGER NOT NULL,
               if_index        INTEGER NOT NULL,
               if_name         TEXT    NOT NULL DEFAULT '',
               if_speed_mbps   INTEGER DEFAULT 0,
               in_octets       BIGINT  DEFAULT 0,
               out_octets      BIGINT  DEFAULT 0,
               in_rate_bps     DOUBLE PRECISION DEFAULT NULL,
               out_rate_bps    DOUBLE PRECISION DEFAULT NULL,
               utilization_pct DOUBLE PRECISION DEFAULT NULL,
               sampled_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
               CONSTRAINT interface_ts_pkey PRIMARY KEY (id, sampled_at)
           ) PARTITION BY RANGE (sampled_at)"""
    )
    await db.execute("ALTER SEQUENCE interface_ts_id_seq OWNED BY interface_ts.id")
    if start_id > 0:
        await db.execute(f"SELECT setval('interface_ts_id_seq', {int(start_id)})")
    await db.execute(
        "ALTER TABLE interface_ts ADD CONSTRAINT fk_interface_ts_host_id_hosts "
        "FOREIGN KEY (host_id) REFERENCES hosts(id) ON DELETE CASCADE"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_interface_ts_lookup ON interface_ts (host_id, if_index, sampled_at)"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_interface_ts_sampled_at ON interface_ts (sampled_at)")


async def _create_partitions(db, today: date) -> None:
    await db.execute("CREATE TABLE IF NOT EXISTS interface_ts_default PARTITION OF interface_ts DEFAULT")
    day = today - timedelta(days=DETAIL_DAYS)
    while day <= today + timedelta(days=AHEAD_DAYS):
        nxt = day + timedelta(days=1)
        exists = await _relkind(db, f"interface_ts_p{day:%Y%m%d}")
        # Rows the default partition holds for the day stop its creation;
        # none are there unless a second run follows a crash, and then the
        # downsampling loop's partition upkeep moves them.
        parked = await _fetchval(
            db,
            f"SELECT 1 FROM interface_ts_default WHERE sampled_at >= {_day(day)} AND sampled_at < {_day(nxt)} LIMIT 1",  # nosec B608 - date literals
        )
        if exists is None and parked is None:
            await db.execute(
                f"CREATE TABLE interface_ts_p{day:%Y%m%d} PARTITION OF interface_ts "
                f"FOR VALUES FROM ({_day(day)}) TO ({_day(nxt)})"
            )
        day = nxt


async def _swap(db) -> None:
    sequence = await _fetchval(db, "SELECT pg_get_serial_sequence('interface_ts', 'id')")
    highest = await _fetchval(db, "SELECT MAX(id) FROM interface_ts")
    issued = await _fetchval(db, f"SELECT last_value FROM {sequence}") if sequence else None  # nosec B608 - catalog name
    start = max(int(highest or 0), int(issued or 0))

    if await _relkind(db, OLD) is not None:
        # The 0144 move is still running: queue this table's rows behind it.
        old_highest = await _fetchval(db, f"SELECT MAX(id) FROM {OLD}")  # nosec B608 - fixed name
        old_seq = await _fetchval(db, f"SELECT pg_get_serial_sequence('{OLD}', 'id')")
        old_issued = await _fetchval(db, f"SELECT last_value FROM {old_seq}") if old_seq else None  # nosec B608
        start = max(start, int(old_highest or 0), int(old_issued or 0))
        if highest is not None:
            await db.execute(
                f"""INSERT INTO {OLD} ({COLUMNS})
                    SELECT id, host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets,
                           in_rate_bps, out_rate_bps, utilization_pct, sampled_at::text
                    FROM interface_ts"""  # nosec B608 - fixed names
            )
            await db.execute(
                "DO $$ BEGIN EXECUTE format('COMMENT ON TABLE %I IS %L', "
                f"'{OLD}', 'plexus-0144 swapped_at=' || NOW()::text); END $$"
            )
        await db.execute("DROP TABLE interface_ts")
    elif highest is None:
        await db.execute("DROP TABLE interface_ts")
    else:
        primary_key = await _fetchval(
            db,
            "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass('interface_ts') AND contype = 'p'",
        )
        cursor = await db.execute(
            """SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
               WHERE i.indrelid = to_regclass('interface_ts') AND NOT i.indisprimary
               ORDER BY c.relname"""
        )
        # Fixed table names, or names read from the catalog of this table,
        # quoted; nothing from outside reaches the SQL.
        for row in await cursor.fetchall():
            await db.execute(f'DROP INDEX IF EXISTS "{row[0]}"')
        await db.execute(f"ALTER TABLE interface_ts RENAME TO {OLD}")
        if sequence:
            await db.execute(f"ALTER SEQUENCE {sequence} RENAME TO {OLD}_id_seq")
        if primary_key:
            await db.execute(f'ALTER TABLE {OLD} RENAME CONSTRAINT "{primary_key}" TO {OLD}_pkey')
        await db.execute(
            "DO $$ BEGIN EXECUTE format('COMMENT ON TABLE %I IS %L', "
            f"'{OLD}', 'plexus-0144 swapped_at=' || NOW()::text); END $$"
        )
    await _create_partitioned(db, start)


async def up(db) -> None:
    if await _relkind(db, "interface_ts") == "r":
        await _swap(db)
    if await _relkind(db, "interface_ts") == "p":
        await _create_partitions(db, datetime.now(UTC).date())
    await db.execute(
        """CREATE TABLE IF NOT EXISTS interface_ts_tiers (
               tier            TEXT    NOT NULL,
               host_id         INTEGER NOT NULL,
               if_index        INTEGER NOT NULL,
               bucket_start    TIMESTAMPTZ NOT NULL,
               if_name         TEXT    NOT NULL DEFAULT '',
               if_speed_mbps   INTEGER DEFAULT 0,
               sample_count    INTEGER NOT NULL DEFAULT 0,
               in_rate_count   INTEGER NOT NULL DEFAULT 0,
               in_rate_avg     DOUBLE PRECISION DEFAULT NULL,
               in_rate_max     DOUBLE PRECISION DEFAULT NULL,
               in_rate_p95     DOUBLE PRECISION DEFAULT NULL,
               out_rate_count  INTEGER NOT NULL DEFAULT 0,
               out_rate_avg    DOUBLE PRECISION DEFAULT NULL,
               out_rate_max    DOUBLE PRECISION DEFAULT NULL,
               out_rate_p95    DOUBLE PRECISION DEFAULT NULL,
               utilization_count INTEGER NOT NULL DEFAULT 0,
               utilization_avg DOUBLE PRECISION DEFAULT NULL,
               utilization_max DOUBLE PRECISION DEFAULT NULL,
               utilization_p95 DOUBLE PRECISION DEFAULT NULL,
               PRIMARY KEY (tier, host_id, if_index, bucket_start)
           )"""
    )
    await db.execute(
        "DO $$ BEGIN ALTER TABLE interface_ts_tiers ADD CONSTRAINT fk_interface_ts_tiers_host_id_hosts "
        "FOREIGN KEY (host_id) REFERENCES hosts(id) ON DELETE CASCADE; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_interface_ts_tiers_bucket_start ON interface_ts_tiers (tier, bucket_start)"
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS interface_ts_tier_coverage (
               tier            TEXT    PRIMARY KEY,
               covered_to      TIMESTAMPTZ NOT NULL
           )"""
    )
    await db.commit()
