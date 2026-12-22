"""Interface history: the day partitions of ``interface_ts`` and the hourly
and daily tiers.

``interface_ts`` (per-poll interface counters and rates, the detail tier)
is partitioned by ``sampled_at``, one partition per UTC day
(``interface_ts_pYYYYMMDD``) plus ``interface_ts_default`` for a row no day
partition holds (older than the first one, or past the last one). The
retention drops whole day partitions; only the default partition and the
day that holds the cutoff are deleted row by row. Migration 0200 made the
table partitioned; a table that is not (a test that rebuilt it) is pruned
row by row as before.

``interface_ts_tiers`` holds one row per tier (``hourly``, ``daily``),
host, interface and bucket, rolled up from the raw samples once the bucket
closed: per rate the count of samples that had it, the average, the maximum
and the 95th percentile. ``interface_ts_tier_coverage`` records, per tier,
the end of the buckets written; it only moves forward.

Times cross this module as epoch seconds (bucket edges) or ``date``
values (partition days).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

import routes.database as _dbcore
from routes.database import _now_minus_expr, rows_to_list

__all__ = [
    "INTERFACE_TIERS",
    "INTERFACE_TS_DEFAULT_PARTITION",
    "interface_ts_partition_name",
    "interface_ts_is_partitioned",
    "list_interface_ts_partitions",
    "ensure_interface_ts_partitions",
    "drop_old_interface_ts_partitions",
    "interface_ts_heaps_before",
    "get_interface_tier_coverage",
    "rollup_interface_tier",
    "query_interface_tier_series",
    "interface_window_p95",
    "UTILIZATION_TREND_STATS",
    "interface_utilization_trends",
    "delete_old_interface_tier_rows",
]

# Tier name -> bucket width in seconds. The names are the ``tier`` values
# stored; never take one from a request without checking it here.
INTERFACE_TIERS: dict[str, int] = {"hourly": 3600, "daily": 86400}

INTERFACE_TS_DEFAULT_PARTITION = "interface_ts_default"
_PARTITION_PREFIX = "interface_ts_p"
_PARTITION_RE = re.compile(r"^interface_ts_p(\d{8})$")
# A partition is created or dropped under this lock wait at most: the DDL
# locks ``interface_ts`` and the poll's inserts queue behind it, so a busy
# table makes it give up and try again on a later pass.
_PARTITION_LOCK_TIMEOUT = "2s"


def interface_ts_partition_name(day: date) -> str:
    """The partition that holds ``day`` (UTC)."""
    return f"{_PARTITION_PREFIX}{day:%Y%m%d}"


def _day_literal(day: date) -> str:
    """``day`` 00:00 UTC as a SQL timestamptz literal (only digits and
    dashes come from the date, so it is safe in DDL, which takes no bound
    parameters)."""
    return f"'{day:%Y-%m-%d} 00:00:00+00'"


async def interface_ts_is_partitioned() -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT c.relkind::text FROM pg_class c WHERE c.oid = to_regclass(current_schema() || '.interface_ts')"
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    return row is not None and row[0] == "p"


async def list_interface_ts_partitions() -> list[dict]:
    """The partitions of ``interface_ts``: ``name`` and ``day`` (a ``date``;
    ``None`` for the default partition and any other name). Empty when the
    table is not partitioned."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT c.relname AS name FROM pg_inherits i
               JOIN pg_class c ON c.oid = i.inhrelid
               WHERE i.inhparent = to_regclass(current_schema() || '.interface_ts')
               ORDER BY c.relname"""
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()
    out = []
    for row in rows:
        name = str(row["name"])
        m = _PARTITION_RE.match(name)
        day = datetime.strptime(m.group(1), "%Y%m%d").date() if m else None
        out.append({"name": name, "day": day})
    return out


async def _create_day_partition(day: date) -> bool:
    """Create the partition of ``day``. Rows of that day already in the
    default partition (a clock ahead, a raised retention) move into it in
    the same transaction, since PostgreSQL refuses a partition whose rows
    the default one holds. False when the lock was not had in time."""
    name = interface_ts_partition_name(day)
    lo, hi = _day_literal(day), _day_literal(day + timedelta(days=1))
    default = INTERFACE_TS_DEFAULT_PARTITION
    db = await _dbcore.get_db()
    try:
        try:
            async with db.atomic():
                await db.execute(f"SET LOCAL lock_timeout = '{_PARTITION_LOCK_TIMEOUT}'")
                cursor = await db.execute(
                    f"SELECT 1 FROM {default} WHERE sampled_at >= {lo} AND sampled_at < {hi} LIMIT 1"  # nosec B608 - fixed names, date literals
                )
                parked = await cursor.fetchone() is not None
                if parked:
                    await db.execute(f"CREATE TEMP TABLE plexus_parked (LIKE {default}) ON COMMIT DROP")
                    await db.execute(
                        f"""WITH m AS (DELETE FROM {default} WHERE sampled_at >= {lo} AND sampled_at < {hi} RETURNING *)
                            INSERT INTO plexus_parked SELECT * FROM m"""  # nosec B608 - fixed names, date literals
                    )
                await db.execute(
                    f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF interface_ts FOR VALUES FROM ({lo}) TO ({hi})"
                )
                if parked:
                    await db.execute(f"INSERT INTO {name} SELECT * FROM plexus_parked")  # nosec B608 - fixed names
            await db.commit()
        except Exception as exc:
            if _is_lock_timeout(exc):
                _dbcore._LOGGER.info("interface history: partition %s not created yet (table busy)", name)
                return False
            raise
    finally:
        await db.close()
    return True


def _is_lock_timeout(exc: Exception) -> bool:
    return _dbcore.asyncpg is not None and isinstance(exc, _dbcore.asyncpg.LockNotAvailableError)


async def ensure_interface_ts_partitions(first_day: date, last_day: date) -> int:
    """Create every missing day partition from ``first_day`` to
    ``last_day`` (both included) and the default partition. Does nothing
    when ``interface_ts`` is not partitioned. Returns the partitions
    created."""
    if not await interface_ts_is_partitioned():
        return 0
    existing = {p["name"] for p in await list_interface_ts_partitions()}
    created = 0
    if INTERFACE_TS_DEFAULT_PARTITION not in existing:
        db = await _dbcore.get_db()
        try:
            await db.execute(
                f"CREATE TABLE IF NOT EXISTS {INTERFACE_TS_DEFAULT_PARTITION} PARTITION OF interface_ts DEFAULT"
            )
            await db.commit()
        finally:
            await db.close()
        created += 1
    day = first_day
    while day <= last_day:
        if interface_ts_partition_name(day) not in existing and await _create_day_partition(day):
            created += 1
        day += timedelta(days=1)
    return created


def _cutoff_day(retention_days: int, now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now - timedelta(days=int(retention_days))


async def drop_old_interface_ts_partitions(retention_days: int, *, now: datetime | None = None) -> int:
    """Drop the day partitions that end before the retention cutoff
    (``now`` minus ``retention_days``). Returns the partitions dropped; one
    whose lock was not had in time is left to the next pass."""
    cutoff = _cutoff_day(retention_days, now)
    dropped = 0
    for part in await list_interface_ts_partitions():
        day = part["day"]
        if day is None:
            continue
        ends = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
        if ends > cutoff:
            continue
        db = await _dbcore.get_db()
        try:
            try:
                async with db.atomic():
                    await db.execute(f"SET LOCAL lock_timeout = '{_PARTITION_LOCK_TIMEOUT}'")
                    await db.execute(f"DROP TABLE IF EXISTS {part['name']}")
                await db.commit()
                dropped += 1
            except Exception as exc:
                if not _is_lock_timeout(exc):
                    raise
                _dbcore._LOGGER.info("interface history: partition %s not dropped yet (table busy)", part["name"])
        finally:
            await db.close()
    return dropped


async def interface_ts_heaps_before(retention_days: int, *, now: datetime | None = None) -> list[str]:
    """The tables a row-by-row delete of samples older than the cutoff must
    visit: ``interface_ts`` itself when it is not partitioned, otherwise
    the default partition and each day partition that starts before the
    cutoff (after ``drop_old_interface_ts_partitions``, the one that holds
    it). A delete by row address works within one table only."""
    if not await interface_ts_is_partitioned():
        return ["interface_ts"]
    cutoff = _cutoff_day(retention_days, now)
    heaps = []
    for part in await list_interface_ts_partitions():
        day = part["day"]
        if day is None:
            if part["name"] == INTERFACE_TS_DEFAULT_PARTITION:
                heaps.append(part["name"])
            continue
        if datetime(day.year, day.month, day.day, tzinfo=UTC) < cutoff:
            heaps.append(part["name"])
    return heaps


# ── Hourly and daily tiers ───────────────────────────────────────────────────


def _tier_width(tier: str) -> int:
    try:
        return INTERFACE_TIERS[tier]
    except KeyError:
        raise ValueError(f"unknown interface tier: {tier!r}") from None


async def get_interface_tier_coverage(tier: str) -> dict:
    """The database clock and the end of ``tier``'s written buckets, as
    epoch seconds: ``now`` and ``covered_to`` (``None`` before the first
    rollup)."""
    _tier_width(tier)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT extract(epoch FROM NOW()) AS now, extract(epoch FROM c.covered_to) AS covered_to
               FROM (SELECT 1) AS one
               LEFT JOIN interface_ts_tier_coverage c ON c.tier = ?""",
            (tier,),
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    return {key: None if row[key] is None else float(row[key]) for key in ("now", "covered_to")}


async def rollup_interface_tier(tier: str, start: float, end: float) -> int:
    """Roll up the raw samples in [``start``, ``end``) (edges of ``tier``'s
    buckets, epoch seconds) into ``interface_ts_tiers`` and move the tier's
    coverage to ``end``, in one transaction. A bucket that already has a
    row is left as it is and the coverage only moves forward, so two
    servers running it at once write each bucket once. The caller starts
    at the coverage (or, past a gap longer than the detail retention, at
    the oldest samples kept). Returns the rows written."""
    width = _tier_width(tier)
    lo, hi = float(start), float(end)
    rate_cols = []
    for col, name in (("in_rate_bps", "in_rate"), ("out_rate_bps", "out_rate"), ("utilization_pct", "utilization")):
        rate_cols.append(
            f"COUNT(s.{col}), AVG(s.{col}), MAX(s.{col}), percentile_cont(0.95) WITHIN GROUP (ORDER BY s.{col})"
        )
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""INSERT INTO interface_ts_tiers
                   (tier, host_id, if_index, bucket_start, if_name, if_speed_mbps, sample_count,
                    in_rate_count, in_rate_avg, in_rate_max, in_rate_p95,
                    out_rate_count, out_rate_avg, out_rate_max, out_rate_p95,
                    utilization_count, utilization_avg, utilization_max, utilization_p95)
                SELECT ?, s.host_id, s.if_index, to_timestamp(s.bucket * CAST(? AS INTEGER)),
                       MAX(s.if_name), MAX(s.if_speed_mbps), COUNT(*),
                       {", ".join(rate_cols)}
                FROM (
                    SELECT t.*, floor(extract(epoch FROM t.sampled_at) / CAST(? AS INTEGER)) AS bucket
                    FROM interface_ts t
                    WHERE t.sampled_at >= to_timestamp(CAST(? AS DOUBLE PRECISION))
                      AND t.sampled_at < to_timestamp(CAST(? AS DOUBLE PRECISION))
                ) s
                GROUP BY s.host_id, s.if_index, s.bucket
                ON CONFLICT (tier, host_id, if_index, bucket_start) DO NOTHING""",  # nosec B608 - fixed fragments, placeholders only
            (tier, width, width, lo, hi),
        )
        written = cursor.rowcount or 0
        await db.execute(
            """INSERT INTO interface_ts_tier_coverage AS c (tier, covered_to)
               VALUES (?, to_timestamp(CAST(? AS DOUBLE PRECISION)))
               ON CONFLICT (tier) DO UPDATE SET covered_to = EXCLUDED.covered_to
               WHERE c.covered_to < EXCLUDED.covered_to""",
            (tier, hi),
        )
        await db.commit()
        return written
    finally:
        await db.close()


async def query_interface_tier_series(
    host_id: int,
    tier: str,
    start: str,
    *,
    bucket_seconds: int,
    if_index: int | None = None,
) -> list[dict]:
    """A host's interface series since ``start`` from ``tier``'s rows, in
    buckets of ``bucket_seconds`` (a multiple of the tier's width): rates
    averaged over the samples behind them, maxima of maxima, and
    ``*_p95`` the highest p95 of the tier rows in the bucket. Ordered by
    ``if_index`` then time; ``sampled_at`` is the bucket start as naive
    UTC text, like the raw series."""
    _tier_width(tier)
    index_sql, index_params = ("", ()) if if_index is None else (" AND if_index = ?", (int(if_index),))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT host_id, if_index, MAX(if_name) AS if_name, MAX(if_speed_mbps) AS if_speed_mbps,
                       to_char(to_timestamp(b * CAST(? AS INTEGER)) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
                           AS sampled_at,
                       SUM(in_rate_avg * in_rate_count) / NULLIF(SUM(in_rate_count), 0) AS in_rate_bps,
                       SUM(out_rate_avg * out_rate_count) / NULLIF(SUM(out_rate_count), 0) AS out_rate_bps,
                       SUM(utilization_avg * utilization_count) / NULLIF(SUM(utilization_count), 0)
                           AS utilization_pct,
                       MAX(in_rate_max) AS in_rate_max, MAX(out_rate_max) AS out_rate_max,
                       MAX(in_rate_p95) AS in_rate_p95, MAX(out_rate_p95) AS out_rate_p95,
                       SUM(sample_count) AS sample_count
                FROM (
                    SELECT r.*, floor(extract(epoch FROM r.bucket_start) / CAST(? AS INTEGER)) AS b
                    FROM interface_ts_tiers r
                    WHERE r.tier = ? AND r.host_id = ? AND r.bucket_start >= CAST(? AS TIMESTAMPTZ){index_sql}
                ) x
                GROUP BY host_id, if_index, b
                ORDER BY if_index, b""",  # nosec B608 - fixed fragment, placeholders only
            (int(bucket_seconds), int(bucket_seconds), tier, int(host_id), start, *index_params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def interface_window_p95(
    host_id: int,
    start: str,
    *,
    tier: str | None = None,
    if_index: int | None = None,
    end: str | None = None,
) -> dict[int, dict]:
    """The 95th percentile of each interface's in and out rate since
    ``start`` (and before ``end``, when given): of the raw samples when ``tier`` is ``None`` (the detail
    tier), otherwise of the tier's hourly or daily averages. Interface
    index -> ``{"in_rate_bps", "out_rate_bps", "samples"}``."""
    index_sql, index_params = ("", ()) if if_index is None else (" AND if_index = ?", (int(if_index),))
    if end is not None:
        column = "sampled_at" if tier is None else "bucket_start"
        index_sql += f" AND {column} < CAST(? AS TIMESTAMPTZ)"
        index_params = (*index_params, end)
    if tier is None:
        sql = f"""SELECT if_index,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY in_rate_bps) AS in_rate_bps,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY out_rate_bps) AS out_rate_bps,
                         COUNT(*) AS samples
                  FROM interface_ts
                  WHERE host_id = ? AND sampled_at >= CAST(? AS TIMESTAMPTZ){index_sql}
                  GROUP BY if_index"""  # nosec B608 - fixed fragment, placeholders only
        params: tuple = (int(host_id), start, *index_params)
    else:
        _tier_width(tier)
        sql = f"""SELECT if_index,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY in_rate_avg) AS in_rate_bps,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY out_rate_avg) AS out_rate_bps,
                         COUNT(*) AS samples
                  FROM interface_ts_tiers
                  WHERE tier = ? AND host_id = ? AND bucket_start >= CAST(? AS TIMESTAMPTZ){index_sql}
                  GROUP BY if_index"""  # nosec B608 - fixed fragment, placeholders only
        params = (tier, int(host_id), start, *index_params)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
    finally:
        await db.close()
    return {
        int(r["if_index"]): {
            "in_rate_bps": r["in_rate_bps"],
            "out_rate_bps": r["out_rate_bps"],
            "samples": int(r["samples"]),
        }
        for r in rows
    }


# The daily statistic of utilization an interface's capacity trend is fitted
# over: name -> column of ``interface_ts_tiers``. Never take a column from a
# request without checking it here.
UTILIZATION_TREND_STATS: dict[str, str] = {
    "p95": "utilization_p95",
    "avg": "utilization_avg",
    "max": "utilization_max",
}


async def interface_utilization_trends(
    start: str,
    *,
    stat: str = "p95",
    host_ids: list[int] | None = None,
) -> list[dict]:
    """The least-squares line through each interface's daily utilization
    (``stat`` of the daily tier: ``p95``, ``avg`` or ``max``) since
    ``start``, fitted in the database: one row per host and interface with
    at least two days, ``slope`` in percent per day and ``intercept`` at
    day 0 of the epoch (``x`` is days since 1970-01-01 UTC), ``days``,
    ``latest`` (the newest day's value), ``latest_day`` and ``peak``.
    ``host_ids`` narrows to those hosts (an empty list: all)."""
    try:
        column = UTILIZATION_TREND_STATS[stat]
    except KeyError:
        raise ValueError(f"unknown utilization statistic: {stat!r}") from None
    host_sql, host_params = "", ()
    if host_ids:
        host_sql = f" AND r.host_id IN ({','.join('?' for _ in host_ids)})"
        host_params = tuple(int(h) for h in host_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT t.host_id, h.hostname, t.if_index, MAX(t.if_name) AS if_name,
                       MAX(t.if_speed_mbps) AS if_speed_mbps, COUNT(*) AS days,
                       regr_slope(t.val, t.x) AS slope, regr_intercept(t.val, t.x) AS intercept,
                       MAX(t.val) AS peak,
                       (array_agg(t.val ORDER BY t.bucket_start DESC))[1] AS latest,
                       to_char(MAX(t.bucket_start) AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS latest_day
                FROM (
                    SELECT r.host_id, r.if_index, r.if_name, r.if_speed_mbps, r.bucket_start,
                           r.{column} AS val, extract(epoch FROM r.bucket_start) / 86400.0 AS x
                    FROM interface_ts_tiers r
                    WHERE r.tier = 'daily' AND r.bucket_start >= CAST(? AS TIMESTAMPTZ)
                      AND r.utilization_count > 0 AND r.{column} IS NOT NULL{host_sql}
                ) t
                JOIN hosts h ON h.id = t.host_id
                GROUP BY t.host_id, h.hostname, t.if_index
                HAVING COUNT(*) >= 2""",  # nosec B608 - column from UTILIZATION_TREND_STATS, placeholders only
            (start, *host_params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        for key in ("slope", "intercept", "peak", "latest"):
            if row[key] is not None:
                row[key] = float(row[key])
        row["days"] = int(row["days"])
    return rows


async def delete_old_interface_tier_rows(tier: str, retention_days: int) -> int:
    """Delete ``tier``'s rows whose bucket started more than
    ``retention_days`` ago."""
    _tier_width(tier)
    return await _dbcore.chunked_delete(
        "interface_ts_tiers",
        f"tier = ? AND bucket_start < {_now_minus_expr('days')}",
        (tier, int(retention_days)),
    )
