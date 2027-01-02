"""Metrics persistence helpers.

Split out of routes/database.py; star re-exported there so the
``routes.database`` facade keeps its full public surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from netcontrol.integrations.traffic import parse_time, store_time

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _now_minus_expr,
    _safe_dynamic_update,
    _time_compare,
    row_to_dict,
    rows_to_list,
)
from routes.db.inventory import group_ids_condition
from routes.db.latest_rows import latest_row_lateral
from routes.db.like import like_prefix, search_clause
from routes.db.maintenance import host_maintenance_spans
from routes.db.monitoring_modes import POLLED_HOST_SQL

__all__ = [
    "create_metric_sample",
    "create_metric_samples_batch",
    "query_metric_samples",
    "delete_old_metric_samples",
    "create_metric_rollup",
    "create_metric_rollups_batch",
    "query_metric_rollups",
    "rollup_metric_samples",
    "get_metric_hours",
    "delete_old_metric_rollups",
    "create_interface_ts_sample",
    "create_interface_ts_batch",
    "get_top_interfaces_by_bandwidth",
    "query_interface_ts",
    "query_interface_ts_series",
    "query_interface_ts_multi",
    "delete_old_interface_ts",
    "INTERFACE_ROLLUP_SECONDS",
    "get_interface_rollup_coverage",
    "newest_interface_ts_before",
    "rollup_interface_ts",
    "delete_old_interface_ts_rollups",
    "SAMPLE_TABLE_MOVES",
    "get_sample_move_swapped_at",
    "move_sample_batch",
    "drop_sample_move_table",
    "INTERFACE_ERROR_COUNTERS",
    "INTERFACE_CORE_ERROR_FIELDS",
    "get_all_interface_settings",
    "get_interface_settings",
    "list_down_interface_rows",
    "get_interface_down_since",
    "apply_interface_choices",
    "set_interface_setting",
    "get_host_skipped_interfaces",
    "set_host_skipped_interfaces",
    "INTERFACE_COUNTER_BITS",
    "INTERFACE_ERROR_RATE_METRICS",
    "get_interface_error_stats_for_host",
    "upsert_interface_error_stat",
    "upsert_interface_error_stats_batch",
    "forget_interface_counter_baselines",
    "create_interface_error_event",
    "get_interface_error_events",
    "get_interface_error_event",
    "acknowledge_interface_error_event",
    "resolve_interface_error_event",
    "get_interface_error_summary",
    "get_interface_error_trending",
    "get_top_interfaces_by_errors",
    "get_top_interfaces_by_utilization",
    "delete_old_interface_error_events",
    "get_trap_syslog_events_in_range",
    "get_topology_changes_in_range",
    "get_vendor_oid_entries",
    "get_vendor_oid_for_host",
    "upsert_vendor_oid",
    "delete_vendor_oid",
    "create_trap_syslog_event",
    "create_trap_syslog_events_batch",
    "get_trap_syslog_events",
    "count_trap_syslog_events",
    "get_trap_syslog_event_volume",
    "delete_old_trap_syslog_events",
    "EVENT_SAVED_SEARCHES_MAX",
    "list_event_saved_searches",
    "save_event_saved_search",
    "delete_event_saved_search",
    "list_dashboards",
    "get_dashboard",
    "create_dashboard",
    "import_dashboard",
    "update_dashboard",
    "delete_dashboard",
    "create_dashboard_panel",
    "update_dashboard_panel",
    "delete_dashboard_panel",
    "get_annotations_in_range",
    "get_config_drift_events_in_range",
    "get_monitoring_alerts_in_range",
    "get_deployments_for_host_in_range",
    "get_audit_events_for_deployment",
    "record_availability_transition",
    "get_last_availability_state",
    "get_last_availability_states",
    "get_down_host_states",
    "record_availability_transitions_batch",
    "get_availability_transitions",
    "get_availability_summary",
    "get_host_uptime",
    "time_weighted_uptime",
    "get_outage_history",
    "get_interface_utilization_summary",
    "get_port_detail_ts",
    "get_custom_oid_profiles",
    "get_custom_oid_profile",
    "create_custom_oid_profile",
    "update_custom_oid_profile",
    "delete_custom_oid_profile",
    "list_snmp_mibs",
    "save_snmp_mib",
    "delete_snmp_mib",
    "get_snmp_mib_objects",
    "search_snmp_mib_objects",
    "replace_custom_oid_values",
    "get_custom_oid_values",
    "prune_custom_oid_values",
    "list_rest_pollers",
    "get_rest_poller",
    "create_rest_poller",
    "update_rest_poller",
    "delete_rest_poller",
]

# ═════════════════════════════════════════════════════════════════════════════
# Metric Samples  (Prometheus-style flexible metric storage)
# ═════════════════════════════════════════════════════════════════════════════


async def create_metric_sample(
    host_id: int,
    metric_name: str,
    value: float,
    labels_json: str = "{}",
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO metric_samples (host_id, metric_name, labels_json, value)
               VALUES (?, ?, ?, ?)""",
            (host_id, metric_name, labels_json, value),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def create_metric_samples_batch(rows: list[tuple], *, sampled_at: str | None = None) -> int:
    """Insert many metric samples at once.  Each tuple:
    (host_id, metric_name, labels_json, value). ``sampled_at``: the samples'
    time as text (a poll read earlier than it is stored); now when not given.
    """
    if not rows:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at)
               VALUES (?, ?, ?, ?, CAST(COALESCE(CAST(? AS TEXT), datetime('now')) AS TIMESTAMPTZ))""",
            [(*row, sampled_at) for row in rows],
        )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


def _epoch_bucket_sql(column: str) -> str:
    """SQL for the UTC-aligned bucket number of a time ``column`` (a fixed
    identifier: a ``timestamptz``, or naive-UTC timestamp text); takes one
    parameter, the width in seconds. ``_bucket_start_sql`` turns the number
    back into stored text."""
    return f"floor(extract(epoch FROM {column}::timestamptz) / CAST(? AS INTEGER))"


def _bucket_start_sql(bucket: str) -> str:
    """SQL for the start of bucket number ``bucket`` (a fixed expression) as
    naive UTC text like the stored samples; takes the width parameter."""
    return f"to_char(to_timestamp({bucket} * CAST(? AS INTEGER)) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"


async def query_metric_samples(
    metric_name: str,
    host_ids: list[int] | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 5000,
    *,
    bucket_seconds: int = 0,
) -> list[dict]:
    """Samples of ``metric_name``, newest first. ``bucket_seconds`` > 0
    groups each series (host and labels) into UTC-aligned buckets of that
    width: ``sampled_at`` and ``period_start`` are the bucket start,
    ``value`` and ``val_avg`` the mean, ``val_min``/``val_max`` the extremes
    and ``sample_count`` the samples behind the point; rows are ordered by
    bucket (newest first), host and labels. ``limit`` caps the rows."""
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["metric_name = ?"]
        params: list = [metric_name]
        if host_ids:
            placeholders = ",".join("?" for _ in host_ids)
            clauses.append(f"host_id IN ({placeholders})")
            params.extend(host_ids)
        if start:
            clauses.append("sampled_at >= ?")
            params.append(start)
        if end:
            clauses.append("sampled_at <= ?")
            params.append(end)
        where = " AND ".join(clauses)
        if bucket_seconds <= 0:
            params.append(limit)
            cursor = await db.execute(
                f"""SELECT ms.*, h.hostname, h.ip_address
                    FROM metric_samples ms
                    JOIN hosts h ON h.id = ms.host_id
                    WHERE {where}
                    ORDER BY ms.sampled_at DESC LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
                tuple(params),
            )
            return rows_to_list(await cursor.fetchall())
        width = int(bucket_seconds)
        cursor = await db.execute(
            f"""SELECT b.host_id, b.metric_name, b.labels_json,
                       {_bucket_start_sql("b.bucket")} AS sampled_at,
                       b.val_avg AS value, b.val_min, b.val_avg, b.val_max, b.sample_count,
                       h.hostname, h.ip_address
                FROM (
                    SELECT host_id, metric_name, labels_json,
                           {_epoch_bucket_sql("sampled_at")} AS bucket,
                           MIN(value) AS val_min, AVG(value) AS val_avg, MAX(value) AS val_max,
                           COUNT(*) AS sample_count
                    FROM metric_samples
                    WHERE {where}
                    GROUP BY host_id, metric_name, labels_json, 4
                ) b
                JOIN hosts h ON h.id = b.host_id
                ORDER BY b.bucket DESC, b.host_id, b.labels_json
                LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
            (width, width, *params, limit),
        )
        rows = rows_to_list(await cursor.fetchall())
        for row in rows:
            row["period_start"] = row["sampled_at"]
        return rows
    finally:
        await db.close()


async def delete_old_metric_samples(hours: int = 48) -> int:
    return await _dbcore.chunked_delete(
        "metric_samples",
        f"sampled_at < {_now_minus_expr('hours')}",
        (hours,),
    )


# ═════════════════════════════════════════════════════════════════════════════
# Metric Rollups  (downsampled aggregates: hourly / daily)
# ═════════════════════════════════════════════════════════════════════════════


async def create_metric_rollup(
    host_id: int,
    metric_name: str,
    time_window: str,
    period_start: str,
    period_end: str,
    val_min: float,
    val_avg: float,
    val_max: float,
    val_p95: float,
    sample_count: int,
    labels_json: str = "{}",
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO metric_rollups
               (host_id, metric_name, labels_json, time_window,
                period_start, period_end,
                val_min, val_avg, val_max, val_p95, sample_count)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                host_id,
                metric_name,
                labels_json,
                time_window,
                period_start,
                period_end,
                val_min,
                val_avg,
                val_max,
                val_p95,
                sample_count,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def create_metric_rollups_batch(rows: list[tuple]) -> int:
    """Insert many rollup rows in one transaction.

    ``rows`` are 11-tuples matching create_metric_rollup's column order:
    (host_id, metric_name, labels_json, time_window, period_start,
    period_end, val_min, val_avg, val_max, val_p95, sample_count).
    The downsampling engine produces one row per (host, metric, labels) per
    window - batching them avoids one commit (and writer-lock acquisition)
    per row.
    """
    if not rows:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO metric_rollups
               (host_id, metric_name, labels_json, time_window,
                period_start, period_end,
                val_min, val_avg, val_max, val_p95, sample_count)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


async def query_metric_rollups(
    metric_name: str,
    time_window: str = "hourly",
    host_ids: list[int] | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 5000,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["metric_name = ?", "time_window = ?"]
        params: list = [metric_name, time_window]
        if host_ids:
            placeholders = ",".join("?" for _ in host_ids)
            clauses.append(f"host_id IN ({placeholders})")
            params.extend(host_ids)
        if start:
            clauses.append("period_start >= ?")
            params.append(start)
        if end:
            clauses.append("period_end <= ?")
            params.append(end)
        where = " AND ".join(clauses)
        params.append(limit)
        cursor = await db.execute(
            f"""SELECT mr.*, h.hostname, h.ip_address
                FROM metric_rollups mr
                JOIN hosts h ON h.id = mr.host_id
                WHERE {where}
                ORDER BY mr.period_start DESC LIMIT ?""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def rollup_metric_samples(
    metric_names: Iterable[str],
    time_window: str,
    period_start: str,
    period_end: str,
    *,
    name_prefix: str = "",
) -> int:
    """Write one ``metric_rollups`` row per (host, metric, labels) from the
    raw samples in ``[period_start, period_end)``, in one statement, for
    the metrics ``metric_names`` and every metric that starts with
    ``name_prefix`` (when given).

    ``val_p95`` is ``percentile_cont(0.95)``, the linear interpolation
    between the two nearest ranks the Python rollup used; ``val_stddev``
    the population standard deviation (baselines pool it). Idempotent: a
    (host, metric, labels, window, period_start) that already has a row is
    skipped, so re-running a window neither duplicates nor changes rows.
    Returns the number of rows written.
    """
    names = list(dict.fromkeys(metric_names))
    if not names and not name_prefix:
        return 0
    conditions = []
    name_params: list[str] = []
    if names:
        conditions.append(f"s.metric_name IN ({','.join('?' for _ in names)})")
        name_params.extend(names)
    if name_prefix:
        conditions.append("s.metric_name LIKE ? ESCAPE '\\'")
        name_params.append(like_prefix(name_prefix))
    name_condition = " OR ".join(conditions)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""INSERT INTO metric_rollups
                   (host_id, metric_name, labels_json, time_window,
                    period_start, period_end,
                    val_min, val_avg, val_max, val_p95, sample_count, val_stddev)
               SELECT a.host_id, a.metric_name, a.labels_json, ?, ?, ?,
                      a.val_min, a.val_avg, a.val_max, a.val_p95, a.sample_count,
                      a.val_stddev
               FROM (
                   SELECT s.host_id, s.metric_name, s.labels_json,
                          MIN(s.value) AS val_min,
                          AVG(s.value) AS val_avg,
                          MAX(s.value) AS val_max,
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY s.value) AS val_p95,
                          COUNT(*) AS sample_count,
                          stddev_pop(s.value) AS val_stddev
                   FROM metric_samples s
                   WHERE ({name_condition})
                     AND s.sampled_at >= ? AND s.sampled_at < ?
                   GROUP BY s.host_id, s.metric_name, s.labels_json
               ) a
               WHERE NOT EXISTS (
                   SELECT 1 FROM metric_rollups r
                   WHERE r.host_id = a.host_id AND r.metric_name = a.metric_name
                     AND r.time_window = ? AND r.period_start = ?
                     AND r.labels_json = a.labels_json
               )""",  # nosec B608 - placeholders only; every value is bound
            (
                time_window,
                period_start,
                period_end,
                *name_params,
                period_start,
                period_end,
                time_window,
                period_start,
            ),
        )
        await db.commit()
        return cursor.rowcount
    finally:
        await db.close()


async def get_metric_hours(host_id: int, metric_name: str, since: datetime) -> list[dict]:
    """One summary per hour of one host's metric from ``since``: the hourly
    rollups, and for an hour no rollup covers (the hours not rolled up yet,
    a metric the rollup does not keep) its raw samples summarised the same
    way. Every label set of the metric is one row of its own. Rows:
    ``period_start`` (``YYYY-MM-DD HH:MM:SS`` UTC), ``sample_count``,
    ``val_avg``, ``val_stddev`` (None on rollups written before migration
    0194), ``val_min``, ``val_max``, ``val_p95``; oldest first."""
    start = since.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT period_start, sample_count, val_avg, val_stddev, val_min, val_max, val_p95
               FROM metric_rollups
               WHERE host_id = ? AND metric_name = ? AND time_window = 'hourly'
                 AND period_start >= ?
               UNION ALL
               SELECT raw.period_start, raw.sample_count, raw.val_avg, raw.val_stddev,
                      raw.val_min, raw.val_max, raw.val_p95
               FROM (
                   SELECT to_char(date_trunc('hour', s.sampled_at AT TIME ZONE 'UTC'),
                                  'YYYY-MM-DD HH24:MI:SS') AS period_start,
                          COUNT(*) AS sample_count,
                          AVG(s.value) AS val_avg,
                          stddev_pop(s.value) AS val_stddev,
                          MIN(s.value) AS val_min,
                          MAX(s.value) AS val_max,
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY s.value) AS val_p95
                   FROM metric_samples s
                   WHERE s.host_id = ? AND s.metric_name = ? AND s.sampled_at >= ?
                   GROUP BY 1, s.labels_json
               ) raw
               WHERE raw.period_start >= ? AND NOT EXISTS (
                   SELECT 1 FROM metric_rollups r
                   WHERE r.host_id = ? AND r.metric_name = ? AND r.time_window = 'hourly'
                     AND r.period_start = raw.period_start
               )
               ORDER BY period_start""",
            (
                host_id,
                metric_name,
                start,
                host_id,
                metric_name,
                since.astimezone(UTC).isoformat(),
                start,
                host_id,
                metric_name,
            ),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_old_metric_rollups(time_window: str, retention_days: int) -> int:
    return await _dbcore.chunked_delete(
        "metric_rollups",
        "time_window = ? AND period_start < datetime('now', '-' || ? || ' days')",
        (time_window, retention_days),
    )


# ═════════════════════════════════════════════════════════════════════════════
# Interface Time-Series
# ═════════════════════════════════════════════════════════════════════════════


async def create_interface_ts_sample(
    host_id: int,
    if_index: int,
    if_name: str,
    if_speed_mbps: int,
    in_octets: int,
    out_octets: int,
    in_rate_bps: float | None = None,
    out_rate_bps: float | None = None,
    utilization_pct: float | None = None,
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO interface_ts
               (host_id, if_index, if_name, if_speed_mbps,
                in_octets, out_octets, in_rate_bps, out_rate_bps, utilization_pct)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                host_id,
                if_index,
                if_name,
                if_speed_mbps,
                in_octets,
                out_octets,
                in_rate_bps,
                out_rate_bps,
                utilization_pct,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def create_interface_ts_batch(rows: list[tuple], *, sampled_at: str | None = None) -> int:
    """Batch insert interface time-series samples.  Each tuple:
    (host_id, if_index, if_name, if_speed_mbps,
     in_octets, out_octets, in_rate_bps, out_rate_bps, utilization_pct).
    ``sampled_at``: their time as text (a poll read earlier than it is
    stored); now when not given.
    """
    if not rows:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO interface_ts
               (host_id, if_index, if_name, if_speed_mbps,
                in_octets, out_octets, in_rate_bps, out_rate_bps, utilization_pct, sampled_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CAST(COALESCE(CAST(? AS TEXT), datetime('now')) AS TIMESTAMPTZ))""",
            [(*row, sampled_at) for row in rows],
        )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


async def get_top_interfaces_by_bandwidth(
    start: str,
    limit: int = 5,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Return top-N interfaces network-wide by peak bandwidth over [start, now).

    Used by the dashboard bandwidth-trend panel to pick which interfaces to chart.
    ``group_ids`` keeps the hosts of those inventory groups (object scope).

    A window the rollups cover for more than a day ranks by the rollup
    maxima (with raw rows before and after the covered span); the name and
    speed of the chosen interfaces still come from their raw samples that
    have a rate, which the rollups cannot single out.
    """
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        span = await _interface_rollup_window(db, start)
        if span is not None:
            return await _top_interfaces_from_rollups(db, start, span, limit, scope_where, scope_params)
        cursor = await db.execute(
            f"""SELECT t.host_id,
                      t.if_index,
                      MAX(t.if_name) AS if_name,
                      MAX(t.if_speed_mbps) AS if_speed_mbps,
                      MAX(h.hostname) AS hostname,
                      -- CASE instead of GREATEST(): SQLite has no GREATEST
                      -- and Postgres has no two-argument scalar MAX.
                      MAX(CASE WHEN COALESCE(t.in_rate_bps, 0) >= COALESCE(t.out_rate_bps, 0)
                               THEN COALESCE(t.in_rate_bps, 0)
                               ELSE COALESCE(t.out_rate_bps, 0) END) AS peak_bps
               FROM interface_ts t
               JOIN hosts h ON h.id = t.host_id
               WHERE t.sampled_at >= ?
                 AND (t.in_rate_bps IS NOT NULL OR t.out_rate_bps IS NOT NULL){scope_where}
               GROUP BY t.host_id, t.if_index
               ORDER BY peak_bps DESC, t.host_id, t.if_index
               LIMIT ?""",
            (start, *scope_params, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _top_interfaces_from_rollups(
    db,
    start: str,
    span: tuple[float, float],
    limit: int,
    scope_where: str,
    scope_params: tuple,
) -> list[dict]:
    """``get_top_interfaces_by_bandwidth`` from the rollups in ``span``.
    The peak of the larger rate is the larger of the two rate maxima, over
    the parts that have a rate; rates are never negative, so a part's
    missing rate standing for 0 matches the raw ``COALESCE``."""
    cursor = await db.execute(
        f"""SELECT p.host_id, p.if_index,
                   MAX(CASE WHEN COALESCE(p.in_rate_max, 0) >= COALESCE(p.out_rate_max, 0)
                            THEN COALESCE(p.in_rate_max, 0)
                            ELSE COALESCE(p.out_rate_max, 0) END) AS peak_bps
            FROM ({_interface_parts_sql()}) p
            JOIN hosts h ON h.id = p.host_id
            WHERE p.in_rate_n + p.out_rate_n > 0{scope_where}
            GROUP BY p.host_id, p.if_index
            ORDER BY peak_bps DESC, p.host_id, p.if_index
            LIMIT ?""",  # nosec B608 - fixed fragments, placeholders only
        (*_interface_parts_params(start, span), *scope_params, limit),
    )
    tops = rows_to_list(await cursor.fetchall())
    if not tops:
        return []
    # Name and speed come from the samples with a rate only. A rollup
    # whose samples all have one (every sample an inbound rate, or every
    # one an outbound rate) stands for them; the few buckets that also
    # hold a sample without a rate are read from their raw rows.
    # OR of pairs, not IN (VALUES ...): the planner turns it into index
    # probes on the (host_id, if_index, ...) keys of both tables.
    pairs_sql = " OR ".join(["(host_id = ? AND if_index = ?)"] * len(tops))
    rollup_pairs_sql = " OR ".join(["(r.host_id = ? AND r.if_index = ?)"] * len(tops))
    pair_params = tuple(v for t in tops for v in (t["host_id"], t["if_index"]))
    in_pairs = f" AND ({pairs_sql})"
    r0, r1 = span
    cursor = await db.execute(
        f"""SELECT p.host_id, p.if_index,
                   MAX(p.if_name) AS if_name,
                   MAX(p.if_speed_mbps) AS if_speed_mbps,
                   MAX(h.hostname) AS hostname
            FROM (
                SELECT host_id, if_index, if_name, if_speed_mbps
                FROM ({_interface_parts_sql(in_pairs)}) q
                WHERE q.n = q.in_rate_n OR q.n = q.out_rate_n
                UNION ALL
                SELECT t.host_id, t.if_index, t.if_name, t.if_speed_mbps
                FROM interface_ts_rollups r
                JOIN interface_ts t
                  ON t.host_id = r.host_id AND t.if_index = r.if_index
                 AND t.sampled_at >= r.bucket_start
                 AND t.sampled_at < r.bucket_start + make_interval(secs => CAST(? AS INTEGER))
                WHERE r.bucket_start >= to_timestamp(CAST(? AS DOUBLE PRECISION))
                  AND r.bucket_start < to_timestamp(CAST(? AS DOUBLE PRECISION))
                  AND r.sample_count > r.in_rate_count AND r.sample_count > r.out_rate_count
                  AND ({rollup_pairs_sql})
                  AND (t.in_rate_bps IS NOT NULL OR t.out_rate_bps IS NOT NULL)
            ) p
            JOIN hosts h ON h.id = p.host_id
            GROUP BY p.host_id, p.if_index""",  # nosec B608 - fixed fragments, placeholders only
        (
            *_interface_parts_params(start, span, pair_params),
            INTERFACE_ROLLUP_SECONDS,
            r0,
            r1,
            *pair_params,
        ),
    )
    names = {(r["host_id"], r["if_index"]): r for r in rows_to_list(await cursor.fetchall())}
    out = []
    for top in tops:
        named = names.get((top["host_id"], top["if_index"]), {})
        out.append(
            {
                "host_id": top["host_id"],
                "if_index": top["if_index"],
                "if_name": named.get("if_name"),
                "if_speed_mbps": named.get("if_speed_mbps"),
                "hostname": named.get("hostname"),
                "peak_bps": top["peak_bps"],
            }
        )
    return out


async def query_interface_ts(
    host_id: int,
    if_index: int | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 2000,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["host_id = ?"]
        params: list = [host_id]
        if if_index is not None:
            clauses.append("if_index = ?")
            params.append(if_index)
        if start:
            clauses.append("sampled_at >= ?")
            params.append(start)
        if end:
            clauses.append("sampled_at <= ?")
            params.append(end)
        where = " AND ".join(clauses)
        params.append(limit)
        cursor = await db.execute(
            f"SELECT * FROM interface_ts WHERE {where} ORDER BY sampled_at DESC LIMIT ?",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def query_interface_ts_series(
    host_id: int,
    start: str,
    *,
    bucket_seconds: int = 0,
    if_index: int | None = None,
    raw_limit_per: int = 720,
) -> dict:
    """Per-interface rate series of one host since ``start``, for charts.

    ``bucket_seconds`` 0 returns raw samples, each interface capped to its
    newest ``raw_limit_per``. Otherwise the samples are grouped into
    UTC-aligned buckets of that width: rates and utilization are the bucket
    average, octet counters the highest reading in the bucket, ``sampled_at``
    the bucket start and ``sample_count`` the samples behind the point.
    ``data`` is ordered by ``if_index`` then time ascending. ``latest`` is
    each interface's newest raw sample in the range, ordered by
    ``if_index``, so tables showing the current rate do not read a bucket
    average.

    A width that is a multiple of ``INTERFACE_ROLLUP_SECONDS`` reads the
    stored rollups for the buckets ``interface_ts_rollup_coverage`` covers
    and raw samples for the rest (the part of the range before the first
    rollup edge, and everything since the newest rollup, so the open bucket
    is current); the result is the one the raw samples give.
    """
    index_sql = " AND if_index = ?" if if_index is not None else ""
    index_params: tuple = (if_index,) if if_index is not None else ()
    db = await _dbcore.get_db(read_only=True)
    try:
        if bucket_seconds > 0 and bucket_seconds % INTERFACE_ROLLUP_SECONDS == 0:
            span = await _interface_rollup_span(db, start)
            if span is not None:
                data = await _interface_series_from_rollups(
                    db, host_id, start, span, bucket_seconds, index_sql, index_params
                )
                return {"data": data, "latest": await _interface_latest(db, host_id, start, data)}
        if bucket_seconds <= 0:
            cursor = await db.execute(
                f"""SELECT * FROM (
                        SELECT t.*, ROW_NUMBER() OVER (
                            PARTITION BY if_index ORDER BY sampled_at DESC, id DESC
                        ) AS rn
                        FROM interface_ts t
                        WHERE host_id = ? AND sampled_at >= ?{index_sql}
                    ) sub
                    WHERE rn <= ?
                    ORDER BY if_index, sampled_at ASC, id ASC""",  # nosec B608 - fixed fragment
                (host_id, start, *index_params, raw_limit_per),
            )
            data = rows_to_list(await cursor.fetchall())
            latest_by_index: dict[int, dict] = {}
            for row in data:
                row.pop("rn", None)
                latest_by_index[row["if_index"]] = row
            return {"data": data, "latest": list(latest_by_index.values())}

        # Buckets count from the Unix epoch, so they align to UTC; the bucket
        # start is written back as naive UTC text like the stored samples.
        cursor = await db.execute(
            f"""SELECT b.host_id, b.if_index, b.if_name, b.if_speed_mbps,
                       {_bucket_start_sql("b.bucket")} AS sampled_at,
                       b.in_octets, b.out_octets,
                       b.in_rate_bps, b.out_rate_bps, b.utilization_pct, b.sample_count
                FROM (
                    SELECT host_id, if_index,
                           {_epoch_bucket_sql("sampled_at")} AS bucket,
                           MAX(if_name) AS if_name,
                           MAX(if_speed_mbps) AS if_speed_mbps,
                           MAX(in_octets) AS in_octets,
                           MAX(out_octets) AS out_octets,
                           AVG(in_rate_bps) AS in_rate_bps,
                           AVG(out_rate_bps) AS out_rate_bps,
                           AVG(utilization_pct) AS utilization_pct,
                           COUNT(*) AS sample_count
                    FROM interface_ts
                    WHERE host_id = ? AND sampled_at >= ?{index_sql}
                    GROUP BY host_id, if_index, 3
                ) b
                ORDER BY b.if_index, b.bucket""",  # nosec B608 - fixed fragment
            (bucket_seconds, bucket_seconds, host_id, start, *index_params),
        )
        data = rows_to_list(await cursor.fetchall())
        return {"data": data, "latest": await _interface_latest(db, host_id, start, data)}
    finally:
        await db.close()


async def _interface_latest(db, host_id: int, start: str, data: list[dict]) -> list[dict]:
    """The newest raw sample since ``start`` of each interface in ``data``,
    ordered by ``if_index``."""
    indexes = list(dict.fromkeys(row["if_index"] for row in data))
    if not indexes:
        return []
    # One index probe per interface on (host_id, if_index, sampled_at).
    values_sql = ", ".join("(CAST(? AS INTEGER))" for _ in indexes)
    cursor = await db.execute(
        f"""SELECT t.* FROM (VALUES {values_sql}) AS i(if_index)
            CROSS JOIN LATERAL (
                SELECT * FROM interface_ts s
                WHERE s.host_id = ? AND s.if_index = i.if_index AND s.sampled_at >= ?
                ORDER BY s.sampled_at DESC, s.id DESC LIMIT 1
            ) t
            ORDER BY t.if_index""",  # nosec B608 - placeholders only
        (*indexes, host_id, start),
    )
    return rows_to_list(await cursor.fetchall())


# ── Interface rollups (30-minute aggregates of interface_ts) ────────────────
#
# ``interface_ts_rollups`` holds one row per host, interface and 30-minute
# bucket; ``interface_ts_rollup_coverage`` (one row) the span of bucket
# starts [covered_from, covered_to) rolled up for every host. The span only
# grows by adjoining steps, so a bucket inside it was rolled up after it
# closed. Times cross this module as epoch seconds on bucket edges.

# Width of a rollup bucket. The 30-minute and 2-hour chart buckets are whole
# multiples of it, so they derive from the rollups exactly.
INTERFACE_ROLLUP_SECONDS = 1800

# The raw rows of an interface series as rollup-shaped parts: one sample
# each, its time in ``at``, each rate with the count (0 or 1) of samples
# that had it and its maximum. The range bounds follow the fixed fragment.
_IFTS_RAW_PARTS = """SELECT host_id, if_index, sampled_at AS at, if_name, if_speed_mbps,
                     in_octets, out_octets, 1 AS n,
                     in_rate_bps AS in_rate_sum, CASE WHEN in_rate_bps IS NULL THEN 0 ELSE 1 END AS in_rate_n,
                     in_rate_bps AS in_rate_max,
                     out_rate_bps AS out_rate_sum, CASE WHEN out_rate_bps IS NULL THEN 0 ELSE 1 END AS out_rate_n,
                     out_rate_bps AS out_rate_max,
                     utilization_pct AS util_sum, CASE WHEN utilization_pct IS NULL THEN 0 ELSE 1 END AS util_n,
                     utilization_pct AS util_max
              FROM interface_ts"""

# Window aggregates (one value per interface over the whole window) read
# the rollups only once they stand for more than a day of it, the line the
# interface charts draw: 24 h reads raw rows, 7 d and 30 d the rollups.
_INTERFACE_ROLLUP_MIN_COVERED_SECONDS = 86400


def _interface_parts_sql(where: str = "") -> str:
    """The rows of an interface window since ``start`` as rollup-shaped
    parts (columns of ``_IFTS_RAW_PARTS``): raw samples before the first
    rollup edge, the rollups of the covered span, raw samples since its
    end. ``where`` (``" AND ..."`` on ``host_id`` and ``if_index``, which
    both tables have) filters each part. Parameters:
    ``_interface_parts_params``."""
    return f"""{_IFTS_RAW_PARTS}
                    WHERE sampled_at >= ?
                      AND sampled_at < to_timestamp(CAST(? AS DOUBLE PRECISION)){where}
                    UNION ALL
                    SELECT host_id, if_index, bucket_start, if_name, if_speed_mbps,
                           in_octets_max, out_octets_max, sample_count,
                           in_rate_avg * in_rate_count, in_rate_count, in_rate_max,
                           out_rate_avg * out_rate_count, out_rate_count, out_rate_max,
                           utilization_avg * utilization_count, utilization_count, utilization_max
                    FROM interface_ts_rollups
                    WHERE bucket_start >= to_timestamp(CAST(? AS DOUBLE PRECISION))
                      AND bucket_start < to_timestamp(CAST(? AS DOUBLE PRECISION)){where}
                    UNION ALL
                    {_IFTS_RAW_PARTS}
                    WHERE sampled_at >= to_timestamp(CAST(? AS DOUBLE PRECISION)){where}"""


def _interface_parts_params(start: str, span: tuple[float, float], where_params: tuple = ()) -> tuple:
    """The parameters of ``_interface_parts_sql`` for ``start`` and the
    rollup ``span``."""
    r0, r1 = span
    return (start, r0, *where_params, r0, r1, *where_params, r1, *where_params)


async def _interface_rollup_window(db, start: str) -> tuple[float, float] | None:
    """The rollup span a window aggregate since ``start`` reads, or
    ``None`` (raw rows only) when it covers a day of the window or less."""
    span = await _interface_rollup_span(db, start)
    if span is None or span[1] - span[0] <= _INTERFACE_ROLLUP_MIN_COVERED_SECONDS:
        return None
    return span


async def _interface_rollup_span(db, start: str) -> tuple[float, float] | None:
    """The rollup buckets a series since ``start`` can read: from the first
    bucket edge at or after ``start`` to the end of the covered span, as
    epoch seconds; ``None`` when the coverage does not reach that edge."""
    cursor = await db.execute(
        """SELECT s.r0, extract(epoch FROM c.covered_to) AS r1
           FROM (SELECT ceil(extract(epoch FROM CAST(? AS TIMESTAMPTZ)) / CAST(? AS INTEGER))
                        * CAST(? AS INTEGER) AS r0) s
           JOIN interface_ts_rollup_coverage c
             ON c.id = 1 AND c.covered_from <= to_timestamp(s.r0) AND c.covered_to > to_timestamp(s.r0)""",
        (start, INTERFACE_ROLLUP_SECONDS, INTERFACE_ROLLUP_SECONDS),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    return float(row["r0"]), float(row["r1"])


async def _interface_series_from_rollups(
    db,
    host_id: int,
    start: str,
    span: tuple[float, float],
    bucket_seconds: int,
    index_sql: str,
    index_params: tuple,
) -> list[dict]:
    """``query_interface_ts_series`` buckets from the rollups in ``span``
    and the raw samples before and after it. Averages are weighted by the
    count of samples behind each part, maxima are maxima of maxima, so each
    bucket matches the one the raw samples alone give."""
    cursor = await db.execute(
        f"""SELECT b.host_id, b.if_index, b.if_name, b.if_speed_mbps,
                   {_bucket_start_sql("b.bucket")} AS sampled_at,
                   b.in_octets, b.out_octets,
                   b.in_rate_bps, b.out_rate_bps, b.utilization_pct, b.sample_count
            FROM (
                SELECT host_id, if_index,
                       {_epoch_bucket_sql("p.at")} AS bucket,
                       MAX(if_name) AS if_name,
                       MAX(if_speed_mbps) AS if_speed_mbps,
                       MAX(in_octets) AS in_octets,
                       MAX(out_octets) AS out_octets,
                       SUM(in_rate_sum) / NULLIF(SUM(in_rate_n), 0) AS in_rate_bps,
                       SUM(out_rate_sum) / NULLIF(SUM(out_rate_n), 0) AS out_rate_bps,
                       SUM(util_sum) / NULLIF(SUM(util_n), 0) AS utilization_pct,
                       SUM(n) AS sample_count
                FROM ({_interface_parts_sql(" AND host_id = ?" + index_sql)}) p
                GROUP BY host_id, if_index, 3
            ) b
            ORDER BY b.if_index, b.bucket""",  # nosec B608 - fixed fragments, placeholders only
        (
            bucket_seconds,
            bucket_seconds,
            *_interface_parts_params(start, span, (host_id, *index_params)),
        ),
    )
    return rows_to_list(await cursor.fetchall())


async def get_interface_rollup_coverage() -> dict:
    """The database clock and the covered span, as epoch seconds:
    ``now``, ``covered_from`` and ``covered_to`` (both ``None`` before the
    first rollup)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT extract(epoch FROM NOW()) AS now,
                      extract(epoch FROM c.covered_from) AS covered_from,
                      extract(epoch FROM c.covered_to) AS covered_to
               FROM (SELECT 1) AS one
               LEFT JOIN interface_ts_rollup_coverage c ON c.id = 1"""
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    return {key: None if row[key] is None else float(row[key]) for key in ("now", "covered_from", "covered_to")}


async def newest_interface_ts_before(before: float, not_before: float) -> float | None:
    """Epoch seconds of the newest raw sample in [``not_before``,
    ``before``), or ``None``; one probe of the ``sampled_at`` index."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT extract(epoch FROM MAX(sampled_at)) AS at FROM interface_ts
               WHERE sampled_at < to_timestamp(CAST(? AS DOUBLE PRECISION))
                 AND sampled_at >= to_timestamp(CAST(? AS DOUBLE PRECISION))""",
            (float(before), float(not_before)),
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    return None if row is None or row["at"] is None else float(row["at"])


async def rollup_interface_ts(start: float, end: float) -> int:
    """Roll up the raw samples in [``start``, ``end``) (bucket edges, epoch
    seconds) into ``interface_ts_rollups`` and add that span to the
    coverage, in one transaction.

    The span must adjoin or overlap the covered one (or there is none yet);
    otherwise the rows are written but the coverage is left as it was, so
    it never claims a bucket nobody rolled up. Idempotent and safe to run
    in two processes at once: a bucket that already has a row is skipped
    (``ON CONFLICT DO NOTHING`` on the key), and the coverage only widens.
    Returns the number of rollup rows written."""
    width = INTERFACE_ROLLUP_SECONDS
    lo, hi = float(start), float(end)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""INSERT INTO interface_ts_rollups
                   (host_id, if_index, bucket_start, if_name, if_speed_mbps,
                    in_octets_max, out_octets_max, sample_count,
                    in_rate_count, in_rate_avg, in_rate_max,
                    out_rate_count, out_rate_avg, out_rate_max,
                    utilization_count, utilization_avg, utilization_max)
               SELECT s.host_id, s.if_index, to_timestamp(s.bucket * CAST(? AS INTEGER)),
                      MAX(s.if_name), MAX(s.if_speed_mbps),
                      MAX(s.in_octets), MAX(s.out_octets), COUNT(*),
                      COUNT(s.in_rate_bps), AVG(s.in_rate_bps), MAX(s.in_rate_bps),
                      COUNT(s.out_rate_bps), AVG(s.out_rate_bps), MAX(s.out_rate_bps),
                      COUNT(s.utilization_pct), AVG(s.utilization_pct), MAX(s.utilization_pct)
               FROM (
                   SELECT t.*, {_epoch_bucket_sql("t.sampled_at")} AS bucket
                   FROM interface_ts t
                   WHERE t.sampled_at >= to_timestamp(CAST(? AS DOUBLE PRECISION))
                     AND t.sampled_at < to_timestamp(CAST(? AS DOUBLE PRECISION))
               ) s
               GROUP BY s.host_id, s.if_index, s.bucket
               ON CONFLICT (host_id, if_index, bucket_start) DO NOTHING""",  # nosec B608 - fixed fragment, placeholders only
            (width, width, lo, hi),
        )
        written = cursor.rowcount or 0
        await db.execute(
            """INSERT INTO interface_ts_rollup_coverage AS c (id, covered_from, covered_to)
               VALUES (1, to_timestamp(CAST(? AS DOUBLE PRECISION)), to_timestamp(CAST(? AS DOUBLE PRECISION)))
               ON CONFLICT (id) DO UPDATE
               SET covered_from = LEAST(c.covered_from, EXCLUDED.covered_from),
                   covered_to = GREATEST(c.covered_to, EXCLUDED.covered_to)
               WHERE EXCLUDED.covered_from <= c.covered_to AND EXCLUDED.covered_to >= c.covered_from""",
            (lo, hi),
        )
        await db.commit()
        return written
    finally:
        await db.close()


async def delete_old_interface_ts_rollups(retention_days: int = 30) -> int:
    return await _dbcore.chunked_delete(
        "interface_ts_rollups",
        f"bucket_start < {_now_minus_expr('days')}",
        (retention_days,),
    )


async def query_interface_ts_multi(
    pairs: list[tuple[int, int]],
    start: str,
    limit_per: int = 500,
) -> dict[tuple[int, int], list[dict]]:
    """Fetch time-series for many (host_id, if_index) pairs in ONE query.

    Replaces the dashboard bandwidth-trend N+1 (one query_interface_ts per top
    interface). A window function caps each pair to its newest ``limit_per``
    samples; results are returned ascending by time, grouped by pair. Works on
    SQLite (>=3.25) and Postgres.
    """
    if not pairs:
        return {}
    pair_clauses = " OR ".join(["(host_id = ? AND if_index = ?)"] * len(pairs))
    params: list = [start]
    for host_id, if_index in pairs:
        params.extend((host_id, if_index))
    params.append(limit_per)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT host_id, if_index, sampled_at, in_rate_bps, out_rate_bps
                FROM (
                    SELECT host_id, if_index, sampled_at, in_rate_bps, out_rate_bps,
                           ROW_NUMBER() OVER (
                               PARTITION BY host_id, if_index
                               ORDER BY sampled_at DESC
                           ) AS rn
                    FROM interface_ts
                    WHERE sampled_at >= ? AND ({pair_clauses})
                ) sub
                WHERE rn <= ?
                ORDER BY host_id, if_index, sampled_at ASC""",
            tuple(params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    grouped: dict[tuple[int, int], list[dict]] = {}
    for r in rows:
        grouped.setdefault((r["host_id"], r["if_index"]), []).append(r)
    return grouped


async def delete_old_interface_ts(retention_days: int = 30) -> int:
    """Delete the samples older than ``retention_days`` row by row, in each
    table that can hold one (``interface_ts_heaps_before``: the table, or
    its default partition and the day partitions that start before the
    cutoff; ``drop_old_interface_ts_partitions`` drops whole days first).
    Returns the rows deleted."""
    from routes.db.interface_history import interface_ts_heaps_before

    total = 0
    for heap in await interface_ts_heaps_before(retention_days):
        total += await _dbcore.chunked_delete(
            heap,
            f"sampled_at < {_now_minus_expr('days')}",
            (retention_days,),
        )
    return total


# ═════════════════════════════════════════════════════════════════════════════
# Sample history move (migration 0144)
# ═════════════════════════════════════════════════════════════════════════════
#
# Migration 0144 renamed each of these tables to ``<table>_pre0144`` and put a
# new one (BIGINT key, native time) in its place, without copying a row.
# ``netcontrol.sample_history`` moves the old rows over with these helpers.

SAMPLE_MOVE_OLD_SUFFIX = "_pre0144"


class SampleTableMove(NamedTuple):
    """How the rows of one swapped table move: its columns (the same in the
    old and the new table, ids kept), its time column, and whether the new
    table stores that time as ``timestamptz`` (cast on the way) or as TEXT
    (copied as it is). Either way a row whose time is no timestamp, or is
    older than the table's retention, is deleted, not moved."""

    table: str
    columns: tuple[str, ...]
    time_column: str
    native_time: bool

    @property
    def old_table(self) -> str:
        return f"{self.table}{SAMPLE_MOVE_OLD_SUFFIX}"


SAMPLE_TABLE_MOVES: dict[str, SampleTableMove] = {
    move.table: move
    for move in (
        SampleTableMove(
            "metric_samples",
            ("id", "host_id", "metric_name", "labels_json", "value", "sampled_at"),
            "sampled_at",
            native_time=True,
        ),
        SampleTableMove(
            "interface_ts",
            (
                "id",
                "host_id",
                "if_index",
                "if_name",
                "if_speed_mbps",
                "in_octets",
                "out_octets",
                "in_rate_bps",
                "out_rate_bps",
                "utilization_pct",
                "sampled_at",
            ),
            "sampled_at",
            native_time=True,
        ),
        SampleTableMove(
            "flow_records",
            (
                "id",
                "exporter_ip",
                "host_id",
                "flow_type",
                "src_ip",
                "dst_ip",
                "src_port",
                "dst_port",
                "protocol",
                "bytes",
                "packets",
                "src_as",
                "dst_as",
                "input_if",
                "output_if",
                "tos",
                "tcp_flags",
                "start_time",
                "end_time",
                "received_at",
            ),
            "received_at",
            native_time=False,
        ),
    )
}

# Where the comment migration 0144 puts on an old table records the swap.
_SWAPPED_AT_RE = re.compile(r"swapped_at=(\S.*)$")
# The inventory host an audit event's detail names ("host_id=5", "host=5").
_AUDIT_HOST_RE = re.compile(r"\bhost(?:_id)?=(\d+)\b")
# Before the swap time is known, every window counts as before it.
_SWAP_UNKNOWN = "9999-12-31 00:00:00+00"
_BIGINT_MAX = 2**63 - 1


async def get_sample_move_swapped_at(table: str) -> str | None:
    """When migration 0144 swapped ``table`` (PostgreSQL text), while its old
    table still exists; ``None`` once that table is gone (or never was)."""
    move = SAMPLE_TABLE_MOVES[table]
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT to_regclass(?) IS NOT NULL, obj_description(to_regclass(?), 'pg_class')",
            (move.old_table, move.old_table),
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    if not row or not row[0]:
        return None
    m = _SWAPPED_AT_RE.search(row[1] or "")
    return m.group(1).strip() if m else _SWAP_UNKNOWN


def _is_undefined_table(exc: Exception) -> bool:
    """Whether ``exc`` is PostgreSQL's "relation does not exist": another
    mover dropped the old table while this statement was on its way."""
    return _dbcore.asyncpg is not None and isinstance(exc, _dbcore.asyncpg.UndefinedTableError)


def _move_batch_sql(move: SampleTableMove) -> str:
    """One batch of the move, one statement: take the newest ``limit`` old
    rows below an id (rows another mover holds are skipped), delete them,
    insert the ones whose time is a timestamp inside the retention, and
    count both. The time is checked as text before the cast, so a bad value
    cannot fail the batch (the old ``interface_ts`` of migration 0200
    holds native times, which pass). A row already there (on any unique
    key: the partitioned ``interface_ts`` is keyed on id and time) is
    skipped. Identifiers come from ``SAMPLE_TABLE_MOVES``."""
    tc = move.time_column
    columns = ", ".join(move.columns)
    values = ", ".join("plexus_at" if c == tc and move.native_time else c for c in move.columns)
    return f"""WITH batch AS (
                   SELECT id FROM {move.old_table}
                   WHERE id < CAST(? AS BIGINT)
                   ORDER BY id DESC LIMIT CAST(? AS INTEGER)
                   FOR UPDATE SKIP LOCKED
               ), taken AS (
                   DELETE FROM {move.old_table} o USING batch b WHERE o.id = b.id
                   RETURNING o.*,
                       CASE WHEN o.{tc}::text ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[ T][0-9]{{2}}:[0-9]{{2}}'
                                 AND pg_input_is_valid(o.{tc}::text, 'timestamptz')
                            THEN o.{tc}::text::timestamptz END AS plexus_at
               ), moved AS (
                   INSERT INTO {move.table} ({columns})
                   SELECT {values} FROM taken
                   WHERE plexus_at >= {_now_minus_expr("secs")}
                   ON CONFLICT DO NOTHING
                   RETURNING 1
               )
               SELECT (SELECT COUNT(*) FROM taken) AS taken,
                      (SELECT COUNT(*) FROM moved) AS moved,
                      (SELECT MIN(id) FROM taken) AS low_id"""  # nosec B608 - fixed identifiers, placeholders only


async def move_sample_batch(
    table: str,
    *,
    below_id: int | None,
    retention_seconds: int,
    limit: int,
) -> dict | None:
    """Move one batch of ``table``'s old rows (ids below ``below_id``, all
    when ``None``) into the new table. Returns ``taken`` (rows removed from
    the old table), ``moved`` (rows inserted; the rest were past retention,
    no timestamp, or already there) and ``low_id`` (the lowest id taken), or
    ``None`` when the old table no longer exists. Autocommits: each batch
    is one statement."""
    move = SAMPLE_TABLE_MOVES[table]
    db = await _dbcore.get_db()
    try:
        try:
            cursor = await db.execute(
                _move_batch_sql(move),
                (_BIGINT_MAX if below_id is None else int(below_id), int(limit), int(retention_seconds)),
            )
        except Exception as exc:
            if _is_undefined_table(exc):
                return None
            raise
        row = await cursor.fetchone()
    finally:
        await db.close()
    return {"taken": int(row["taken"]), "moved": int(row["moved"]), "low_id": row["low_id"]}


async def drop_sample_move_table(table: str) -> bool:
    """Drop ``table``'s old table when it holds no row. Rows another mover
    has deleted but not committed still count, and nothing writes the old
    table, so an empty one stays empty. True when it is gone, also when
    another mover dropped it between the statements here."""
    move = SAMPLE_TABLE_MOVES[table]
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT to_regclass(?) IS NOT NULL", (move.old_table,))
        row = await cursor.fetchone()
        if not row or not row[0]:
            return True
        try:
            cursor = await db.execute(f"SELECT EXISTS (SELECT 1 FROM {move.old_table})")  # nosec B608 - fixed name
        except Exception as exc:
            if _is_undefined_table(exc):
                return True
            raise
        row = await cursor.fetchone()
        if row and row[0]:
            return False
        await db.execute(f"DROP TABLE IF EXISTS {move.old_table}")
        await db.commit()
        return True
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Interface Error/Discard Tracking
# ═════════════════════════════════════════════════════════════════════════════

# (if_details / interface_error_stats field, raw counter metric name). The
# poll stores ``<metric>_rate`` samples; see get_interface_error_summary for
# where the raw counters are read from.
INTERFACE_ERROR_COUNTERS: tuple[tuple[str, str], ...] = (
    ("in_errors", "if_in_errors"),
    ("out_errors", "if_out_errors"),
    ("in_discards", "if_in_discards"),
    ("out_discards", "if_out_discards"),
    # Added by migration 0210: CRC / FCS errors (EtherLike-MIB
    # dot3StatsFCSErrors) and the broadcast and multicast packets (IF-MIB
    # ifHC*Pkts). NULL when the device does not return them.
    ("in_crc_errors", "if_in_crc_errors"),
    ("in_broadcast_pkts", "if_in_broadcast_pkts"),
    ("out_broadcast_pkts", "if_out_broadcast_pkts"),
    ("in_multicast_pkts", "if_in_multicast_pkts"),
    ("out_multicast_pkts", "if_out_multicast_pkts"),
)
# The first four: errors and discards, read by every device that has an
# interface table; a row is stored only when the poll read all four.
INTERFACE_CORE_ERROR_FIELDS: tuple[str, ...] = tuple(field for field, _metric in INTERFACE_ERROR_COUNTERS[:4])
# Each counter's width in bits: the errors, discards and CRC counters are
# Counter32, the packet counters the 64-bit ifHC* ones.
INTERFACE_COUNTER_BITS: dict[str, int] = {
    field: (64 if field.endswith("_pkts") else 32) for field, _metric in INTERFACE_ERROR_COUNTERS
}
# The per-second rate sample of each counter, in the order above.
INTERFACE_ERROR_RATE_METRICS: tuple[str, ...] = tuple(f"{metric}_rate" for _field, metric in INTERFACE_ERROR_COUNTERS)
# The counter columns of interface_error_stats, for a SELECT (fixed names).
_ERROR_FIELDS_SQL = ", ".join(field for field, _metric in INTERFACE_ERROR_COUNTERS)
_ERROR_METRICS_SQL = ", ".join(
    f"'{name}'"
    for (_field, metric), rate in zip(INTERFACE_ERROR_COUNTERS, INTERFACE_ERROR_RATE_METRICS, strict=True)
    for name in (metric, rate)
)


async def get_interface_error_stats_for_host(host_id: int) -> list[dict]:
    """Fetch current error counter state for all interfaces on a host."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM interface_error_stats WHERE host_id = ?",
            (host_id,),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def upsert_interface_error_stat(
    host_id: int,
    if_index: int,
    if_name: str,
    in_errors: int,
    out_errors: int,
    in_discards: int,
    out_discards: int,
) -> int:
    """Update or insert interface error counters, shifting current to prev."""
    return await upsert_interface_error_stats_batch(
        host_id,
        [
            (if_index, if_name, in_errors, out_errors, in_discards, out_discards),
        ],
    )


async def upsert_interface_error_stats_batch(
    host_id: int,
    rows: list[tuple],
    *,
    polled_at: str | None = None,
) -> int:
    """Batch upsert interface error counters for one host. Each row:
    ``(if_index, if_name, *counters)`` in the order of
    ``INTERFACE_ERROR_COUNTERS``; a row may stop after the first four
    (the others are then NULL: not read). ``polled_at``: when the counters
    were read (the poll's read time, as database time text); now when not
    given."""
    if not rows:
        return 0
    fields = [field for field, _metric in INTERFACE_ERROR_COUNTERS]
    width = len(fields)
    # Fixed column names from INTERFACE_ERROR_COUNTERS.
    set_prev = ", ".join(f"prev_{f} = {f}" for f in fields)
    set_cur = ", ".join(f"{f} = ?" for f in fields)
    columns = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT if_index FROM interface_error_stats WHERE host_id = ?",
            (host_id,),
        )
        existing = {row_to_dict(row)["if_index"] for row in await cursor.fetchall()}
        update_params: list[tuple] = []
        insert_params: list[tuple] = []
        for row in rows:
            if_index, if_name = row[0], row[1]
            counters = tuple(row[2:]) + (None,) * (width - len(row[2:]))
            if if_index in existing:
                update_params.append((if_name, *counters, polled_at, host_id, if_index))
            else:
                insert_params.append((host_id, if_index, if_name, *counters, polled_at))
                existing.add(if_index)
        if update_params:
            await db.executemany(
                f"""UPDATE interface_error_stats
                   SET if_name = ?, {set_prev},
                       prev_polled_at = polled_at,
                       {set_cur},
                       polled_at = COALESCE(?, datetime('now'))
                   WHERE host_id = ? AND if_index = ?""",  # nosec B608 - fixed column names
                update_params,
            )
        if insert_params:
            await db.executemany(
                f"""INSERT INTO interface_error_stats
                   (host_id, if_index, if_name, {columns}, polled_at)
                   VALUES (?, ?, ?, {marks}, COALESCE(?, datetime('now')))""",  # nosec B608 - fixed column names
                insert_params,
            )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


async def forget_interface_counter_baselines(host_id: int) -> None:
    """Make a host's stored interface counters unusable as a rate's start,
    after the device restarted: its counters began again from zero, so no
    difference against a reading from before means anything, also for an
    interface the next polls do not read at once. The octets lose their
    ``counter_source`` (no shared baseline) and the error, discard and packet
    counters become NULL (no rate, and no previous rate, against them); the
    next read of each is its new starting point."""
    nulls = ", ".join(f"{field} = NULL" for field, _metric in INTERFACE_ERROR_COUNTERS)
    db = await _dbcore.get_db()
    try:
        await db.execute("UPDATE interface_stats SET counter_source = '' WHERE host_id = ?", (host_id,))
        await db.execute(
            f"UPDATE interface_error_stats SET {nulls} WHERE host_id = ?",  # nosec B608 - fixed column names
            (host_id,),
        )
        await db.commit()
    finally:
        await db.close()


# ── Interface polling choices (netcontrol/interface_choices.py) ──────────────

_INTERFACE_SETTING_COLUMNS = (
    "host_id, if_name, monitored, in_bandwidth_mbps, out_bandwidth_mbps, updated_by, updated_at"
)


async def list_down_interface_rows(group_id: int | None = None, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The down interfaces of every polled host, from its newest poll: the
    rows of its interface table that read ``down`` and those its choice
    leaves out (``skipped`` 1), which read ``down`` when last read. A host
    whose newest poll failed has none."""
    clauses = [POLLED_HOST_SQL, "p.poll_status = 'ok'"]
    params: list = []
    if group_id is not None:
        clauses.append("h.group_id = ?")
        params.append(int(group_id))
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)

    def elements(column: str) -> str:
        return (
            f"jsonb_array_elements(CASE WHEN LEFT(COALESCE({column}, ''), 1) = '[' "
            f"THEN {column}::jsonb ELSE '[]'::jsonb END)"
        )

    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, h.hostname, h.group_id, g.name AS group_name,
                       e.skipped, e.value ->> 'name' AS if_name, e.value ->> 'alias' AS alias,
                       e.value ->> 'if_index' AS if_index, e.value ->> 'if_type' AS if_type
                FROM hosts h
                {latest_row_lateral("monitoring_polls", "host_id = h.id", "p")}
                LEFT JOIN inventory_groups g ON g.id = h.group_id
                LEFT JOIN host_skipped_interfaces s ON s.host_id = h.id
                CROSS JOIN LATERAL (
                    SELECT 0 AS skipped, d.value FROM {elements("p.if_details")} d
                    UNION ALL
                    SELECT 1 AS skipped, k.value FROM {elements("s.interfaces")} k
                    WHERE k.value ->> 'reason' = 'setting'
                ) e
                WHERE {" AND ".join(clauses)} AND e.value ->> 'status' = 'down'
                ORDER BY LOWER(h.hostname), h.id, e.skipped""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_interface_down_since(host_ids: Iterable[int]) -> dict[tuple[int, str], str]:
    """When each interface of these hosts that is down now went down, by
    ``(host_id, ifIndex as text)``, from its newest availability transition.
    One no longer kept is left out."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return {}
    marks = ", ".join("?" for _ in wanted)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT DISTINCT ON (host_id, entity_id) host_id, entity_id, new_state, transition_at
                FROM availability_transitions
                WHERE host_id IN ({marks}) AND entity_type = 'interface'
                ORDER BY host_id, entity_id, id DESC""",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        return {
            (int(r["host_id"]), str(r["entity_id"])): str(r["transition_at"])
            for r in rows_to_list(await cursor.fetchall())
            if r["new_state"] == "down"
        }
    finally:
        await db.close()


async def apply_interface_choices(changes: list[dict], *, updated_by: str = "") -> None:
    """Store many interfaces' monitored choice and critical flags in one
    transaction, so an interrupted change leaves every interface as it was.
    Each change: ``host_id``, ``if_name``, ``monitored`` (True, False, None:
    by the rules), ``add_flags`` and ``remove_flags`` (critical interface
    names). Bandwidth overrides are kept. A fixed number of statements
    however many changes; of two for one interface, the later wins."""
    if not changes:
        return
    # One entry per row: a statement may not write the same row twice.
    chosen: dict[tuple[int, str], bool | None] = {}
    flags: dict[tuple[int, str], bool] = {}
    for change in changes:
        host_id = int(change["host_id"])
        # Postgres rejects NUL, and the compat layer strips it from plain strings only.
        chosen[(host_id, str(change["if_name"]).replace("\x00", ""))] = change["monitored"]
        for flagged, field in ((False, "remove_flags"), (True, "add_flags")):
            for name in change.get(field) or ():
                flags[(host_id, str(name).replace("\x00", ""))] = flagged

    def columns(keys: list[tuple[int, str]]) -> tuple[list[int], list[str]]:
        return [host_id for host_id, _ in keys], [name for _, name in keys]

    reset = [key for key, monitored in chosen.items() if monitored is None]
    stored = [key for key, monitored in chosen.items() if monitored is not None]
    removed = [key for key, flagged in flags.items() if not flagged]
    added = [key for key, flagged in flags.items() if flagged]
    pairs = "unnest(CAST(? AS bigint[]), CAST(? AS text[])) AS t(host_id, if_name)"
    matched = "s.host_id = t.host_id AND s.if_name = t.if_name"

    db = await _dbcore.get_db()
    try:
        if reset:
            await db.execute(
                f"""UPDATE interface_settings AS s
                    SET monitored = NULL, updated_by = ?, updated_at = datetime('now')
                    FROM {pairs}
                    WHERE {matched} AND s.monitored IS NOT NULL""",  # nosec B608 - fixed clauses, placeholders only
                (updated_by, *columns(reset)),
            )
            await db.execute(
                f"""DELETE FROM interface_settings AS s USING {pairs}
                    WHERE {matched} AND s.monitored IS NULL
                      AND s.in_bandwidth_mbps IS NULL AND s.out_bandwidth_mbps IS NULL""",  # nosec B608 - fixed
                columns(reset),
            )
        if stored:
            await db.execute(
                """INSERT INTO interface_settings (host_id, if_name, monitored, updated_by, updated_at)
                   SELECT t.host_id, t.if_name, t.monitored, ?, datetime('now')
                   FROM unnest(CAST(? AS bigint[]), CAST(? AS text[]), CAST(? AS integer[]))
                        AS t(host_id, if_name, monitored)
                   ON CONFLICT (host_id, if_name) DO UPDATE SET
                       monitored = excluded.monitored,
                       updated_by = excluded.updated_by,
                       updated_at = excluded.updated_at""",
                (updated_by, *columns(stored), [int(bool(chosen[key])) for key in stored]),
            )
        if removed:
            await db.execute(
                f"DELETE FROM critical_interfaces AS s USING {pairs} WHERE {matched}",  # nosec B608 - fixed
                columns(removed),
            )
        if added:
            await db.execute(
                """INSERT INTO critical_interfaces (host_id, if_name, created_by)
                   SELECT t.host_id, t.if_name, ?
                   FROM unnest(CAST(? AS bigint[]), CAST(? AS text[])) AS t(host_id, if_name)
                   ON CONFLICT (host_id, if_name) DO NOTHING""",
                (updated_by, *columns(added)),
            )
        await db.commit()
    finally:
        await db.close()


async def get_all_interface_settings() -> dict[int, dict[str, dict]]:
    """Every stored interface choice, by host id and interface name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_INTERFACE_SETTING_COLUMNS} FROM interface_settings")  # nosec B608 - fixed
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    settings: dict[int, dict[str, dict]] = {}
    for row in rows:
        settings.setdefault(int(row["host_id"]), {})[str(row["if_name"])] = row
    return settings


async def get_interface_settings(host_id: int) -> dict[str, dict]:
    """One host's interface choices, by interface name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_INTERFACE_SETTING_COLUMNS} FROM interface_settings WHERE host_id = ?",  # nosec B608 - fixed
            (host_id,),
        )
        return {str(row["if_name"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def set_interface_setting(
    host_id: int,
    if_name: str,
    *,
    monitored: bool | None,
    in_bandwidth_mbps: float | None,
    out_bandwidth_mbps: float | None,
    updated_by: str = "",
) -> None:
    """Store one interface's choice; with nothing set (monitored by the
    rules, no bandwidth) the row is removed."""
    db = await _dbcore.get_db()
    try:
        if monitored is None and in_bandwidth_mbps is None and out_bandwidth_mbps is None:
            await db.execute("DELETE FROM interface_settings WHERE host_id = ? AND if_name = ?", (host_id, if_name))
        else:
            await db.execute(
                """INSERT INTO interface_settings
                   (host_id, if_name, monitored, in_bandwidth_mbps, out_bandwidth_mbps, updated_by, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                   ON CONFLICT (host_id, if_name) DO UPDATE SET
                       monitored = excluded.monitored,
                       in_bandwidth_mbps = excluded.in_bandwidth_mbps,
                       out_bandwidth_mbps = excluded.out_bandwidth_mbps,
                       updated_by = excluded.updated_by,
                       updated_at = excluded.updated_at""",
                (
                    host_id,
                    if_name,
                    None if monitored is None else int(bool(monitored)),
                    in_bandwidth_mbps,
                    out_bandwidth_mbps,
                    updated_by,
                ),
            )
        await db.commit()
    finally:
        await db.close()


async def get_host_skipped_interfaces(host_id: int) -> list[dict]:
    """The interfaces the host's last poll left out (not monitored)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT interfaces FROM host_skipped_interfaces WHERE host_id = ?", (host_id,))
        row = await cursor.fetchone()
    finally:
        await db.close()
    if row is None:
        return []
    try:
        value = json.loads(row_to_dict(row)["interfaces"] or "[]")
    except TypeError, ValueError:
        return []
    return value if isinstance(value, list) else []


async def set_host_skipped_interfaces(host_id: int, interfaces_json: str) -> None:
    """Keep the interfaces a host's poll left out (a JSON list)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO host_skipped_interfaces (host_id, interfaces, updated_at)
               VALUES (?, ?, datetime('now'))
               ON CONFLICT (host_id) DO UPDATE SET
                   interfaces = excluded.interfaces, updated_at = excluded.updated_at""",
            (host_id, interfaces_json),
        )
        await db.commit()
    finally:
        await db.close()


async def create_interface_error_event(
    host_id: int,
    if_index: int,
    if_name: str,
    event_type: str,
    metric_name: str,
    severity: str,
    current_rate: float,
    baseline_rate: float,
    spike_factor: float,
    root_cause_hint: str,
    root_cause_category: str,
    correlation_details: str = "{}",
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO interface_error_events
               (host_id, if_index, if_name, event_type, metric_name, severity,
                current_rate, baseline_rate, spike_factor,
                root_cause_hint, root_cause_category, correlation_details)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                host_id,
                if_index,
                if_name,
                event_type,
                metric_name,
                severity,
                current_rate,
                baseline_rate,
                spike_factor,
                root_cause_hint,
                root_cause_category,
                correlation_details,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_interface_error_events(
    host_id: int | None = None,
    severity: str | None = None,
    unresolved_only: bool = False,
    limit: int = 200,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Interface error events, newest first; ``group_ids`` keeps the events
    of hosts in those inventory groups (object scope)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses: list[str] = []
        params: list = []
        if host_id is not None:
            clauses.append("e.host_id = ?")
            params.append(host_id)
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            clauses.append(scope_sql)
            params.extend(scope_params)
        if severity:
            clauses.append("e.severity = ?")
            params.append(severity)
        if unresolved_only:
            clauses.append("e.resolved_at IS NULL")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        cursor = await db.execute(
            f"""SELECT e.*, h.hostname, h.ip_address
                FROM interface_error_events e
                LEFT JOIN hosts h ON h.id = e.host_id
                {where}
                ORDER BY e.created_at DESC LIMIT ?""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_interface_error_event(event_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT e.*, h.hostname, h.ip_address
               FROM interface_error_events e
               LEFT JOIN hosts h ON h.id = e.host_id
               WHERE e.id = ?""",
            (event_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def acknowledge_interface_error_event(event_id: int, user: str) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE interface_error_events SET acknowledged = 1, acknowledged_by = ? WHERE id = ?",
            (user, event_id),
        )
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def resolve_interface_error_event(event_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE interface_error_events SET resolved_at = datetime('now') WHERE id = ?",
            (event_id,),
        )
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_interface_error_summary(
    host_id: int,
    days: int = 1,
) -> list[dict]:
    """Per-interface error/discard summary over the last ``days``: one row
    per interface and metric (``labels_json``, ``metric_name``,
    ``sample_count``, ``avg_value``, ``max_value``, ``min_value``).

    The ``_rate`` metrics are aggregated from their samples. The poll no
    longer samples the raw counters, so a raw counter's row is the
    interface's newest counter from ``interface_error_stats`` (count 1,
    min = avg = max = that counter) for every interface polled in the
    window; raw counter samples still in retention from before that change
    are aggregated as they were and take precedence."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT ms.host_id, ms.labels_json, ms.metric_name,
                      COUNT(*) AS sample_count,
                      AVG(ms.value) AS avg_value,
                      MAX(ms.value) AS max_value,
                      MIN(ms.value) AS min_value
               FROM metric_samples ms
               WHERE ms.host_id = ?
                 AND ms.metric_name IN ({_ERROR_METRICS_SQL})
                 AND ms.sampled_at >= {_now_minus_expr("days")}
               GROUP BY ms.host_id, ms.metric_name, ms.labels_json""",
            (host_id, days),
        )
        rows = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            f"""SELECT if_index, if_name, {_ERROR_FIELDS_SQL}
               FROM interface_error_stats
               WHERE host_id = ? AND polled_at >= datetime('now', '-' || ? || ' days')""",  # nosec B608 - fixed column names
            (host_id, days),
        )
        stats = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    present = {(r["labels_json"], r["metric_name"]) for r in rows}
    for stat in stats:
        # The labels the poll writes on the rate samples (see
        # metrics_engine.store_interface_error_metrics_from_poll).
        labels = json.dumps({"if_index": stat["if_index"], "if_name": stat["if_name"]})
        for field, metric in INTERFACE_ERROR_COUNTERS:
            if (labels, metric) in present or stat.get(field) is None:
                continue
            value = float(stat.get(field) or 0)
            rows.append(
                {
                    "host_id": host_id,
                    "labels_json": labels,
                    "metric_name": metric,
                    "sample_count": 1,
                    "avg_value": value,
                    "max_value": value,
                    "min_value": value,
                }
            )
    rows.sort(key=lambda r: (r["metric_name"], r["labels_json"]))
    return rows


async def get_interface_error_trending(
    host_id: int,
    if_index: int | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 5000,
) -> list[dict]:
    """Query error/discard metric_samples for a host, optionally filtered by
    interface: the ``_rate`` samples the poll writes, plus any raw counter
    samples still in retention from before the poll stopped writing them."""
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = [
            "host_id = ?",
            f"metric_name IN ({_ERROR_METRICS_SQL})",
        ]
        params: list = [host_id]
        if if_index is not None:
            # The comma ends the number, so ifIndex 5 does not match 50.
            clauses.append("labels_json LIKE ?")
            params.append(f'%"if_index": {int(if_index)},%')
        if start:
            clauses.append("sampled_at >= ?")
            params.append(start)
        if end:
            clauses.append("sampled_at <= ?")
            params.append(end)
        where = " AND ".join(clauses)
        params.append(limit)
        cursor = await db.execute(
            f"SELECT * FROM metric_samples WHERE {where} ORDER BY sampled_at ASC LIMIT ?",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# The in and out error rate metrics (not the discards), as SQL literals of
# the fixed names above.
_IN_ERRORS_RATE, _OUT_ERRORS_RATE = INTERFACE_ERROR_RATE_METRICS[0], INTERFACE_ERROR_RATE_METRICS[1]


async def get_top_interfaces_by_errors(
    hours: int,
    limit: int = 5,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The interfaces network-wide with the highest average error rate
    (inbound plus outbound errors per second, discards left out) over the
    last ``hours``, from the ``if_in_errors_rate`` / ``if_out_errors_rate``
    samples the poll writes. Only interfaces with an error in the window;
    ties by host id and labels. ``group_ids`` keeps the hosts of those
    inventory groups (object scope).

    Each row: ``host_id``, ``hostname``, ``if_index``, ``if_name``,
    ``in_errors_per_sec`` and ``out_errors_per_sec`` (averages),
    ``errors_per_sec`` (their sum), ``peak_errors_per_sec`` (the highest
    single sample of either direction) and ``sample_count``."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT e.host_id, e.labels_json, h.hostname,
                      COALESCE(e.in_rate, 0) AS in_errors_per_sec,
                      COALESCE(e.out_rate, 0) AS out_errors_per_sec,
                      e.peak_rate AS peak_errors_per_sec,
                      e.sample_count
               FROM (
                   SELECT ms.host_id, ms.labels_json,
                          AVG(CASE WHEN ms.metric_name = '{_IN_ERRORS_RATE}' THEN ms.value END) AS in_rate,
                          AVG(CASE WHEN ms.metric_name = '{_OUT_ERRORS_RATE}' THEN ms.value END) AS out_rate,
                          MAX(ms.value) AS peak_rate,
                          COUNT(*) AS sample_count
                   FROM metric_samples ms
                   WHERE ms.metric_name IN ('{_IN_ERRORS_RATE}', '{_OUT_ERRORS_RATE}')
                     AND ms.sampled_at >= {_now_minus_expr("hours")}
                   GROUP BY ms.host_id, ms.labels_json
               ) e
               JOIN hosts h ON h.id = e.host_id
               WHERE e.peak_rate > 0{scope_where}
               ORDER BY COALESCE(e.in_rate, 0) + COALESCE(e.out_rate, 0) DESC, e.host_id, e.labels_json
               LIMIT ?""",  # nosec B608 - fixed metric names and clauses, placeholders only
            (int(hours), *scope_params, int(limit)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    out = []
    for row in rows:
        try:
            labels = json.loads(row.pop("labels_json") or "{}")
        except TypeError, ValueError:
            labels = {}
        if not isinstance(labels, dict):
            labels = {}
        row["if_index"] = labels.get("if_index")
        row["if_name"] = labels.get("if_name") or ""
        row["errors_per_sec"] = row["in_errors_per_sec"] + row["out_errors_per_sec"]
        out.append(row)
    return out


async def get_top_interfaces_by_utilization(
    start: str,
    limit: int = 5,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The interfaces network-wide with the highest average utilization
    percent (the larger direction's share of the link speed the poll stores
    per sample) from ``start`` (a stored UTC time) until now. Only samples
    with a utilization; ties by host id and interface index. ``group_ids``
    keeps the hosts of those inventory groups (object scope).

    Each row: ``host_id``, ``hostname``, ``if_index``, ``if_name``,
    ``if_speed_mbps``, ``utilization_pct`` (average), ``peak_utilization_pct``
    and ``sample_count``."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT t.host_id,
                      t.if_index,
                      MAX(t.if_name) AS if_name,
                      MAX(t.if_speed_mbps) AS if_speed_mbps,
                      MAX(h.hostname) AS hostname,
                      AVG(t.utilization_pct) AS utilization_pct,
                      MAX(t.utilization_pct) AS peak_utilization_pct,
                      COUNT(*) AS sample_count
               FROM interface_ts t
               JOIN hosts h ON h.id = t.host_id
               WHERE t.sampled_at >= ?
                 AND t.utilization_pct IS NOT NULL{scope_where}
               GROUP BY t.host_id, t.if_index
               ORDER BY utilization_pct DESC, t.host_id, t.if_index
               LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
            (start, *scope_params, int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_old_interface_error_events(retention_days: int = 90) -> int:
    return await _dbcore.chunked_delete(
        "interface_error_events",
        "created_at < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )


def _stored_bound(value: str) -> str:
    """A time window bound as the store writes its timestamps (UTC
    ``YYYY-MM-DD HH:MM:SS``). Timestamps are text compared as text, so an
    ISO bound (a ``T``, a fraction, a zone) would leave every row of its day
    outside the window: ``"2026-01-05 10:00:00" < "2026-01-05T09:55:00"``.
    A value that is no time is returned as it is."""
    parsed = parse_time(value)
    return store_time(parsed) if parsed is not None else value


async def get_trap_syslog_events_in_range(
    host_id: int,
    start: str,
    end: str,
    limit: int = 100,
) -> list[dict]:
    """Return trap/syslog events for a host within a time range (for error correlation)."""
    start, end = _stored_bound(start), _stored_bound(end)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM trap_syslog_events
               WHERE host_id = ? AND received_at >= ? AND received_at <= ?
               ORDER BY received_at DESC LIMIT ?""",
            (host_id, start, end, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_topology_changes_in_range(
    host_id: int,
    start: str,
    end: str,
    limit: int = 50,
) -> list[dict]:
    """Return topology changes for a host within a time range."""
    start, end = _stored_bound(start), _stored_bound(end)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM topology_changes
               WHERE source_host_id = ? AND detected_at >= ? AND detected_at <= ?
               ORDER BY detected_at DESC LIMIT ?""",
            (host_id, start, end, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Vendor OID Registry
# ═════════════════════════════════════════════════════════════════════════════


async def get_vendor_oid_entries() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM vendor_oid_registry ORDER BY vendor, device_type")
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_vendor_oid_for_host(device_type: str) -> dict | None:
    """Lookup OIDs by matching device_type substring (case-insensitive)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        # COLLATE NOCASE is sqlite-only; postgres has no built-in case-folding
        # collation by that name. Lowercasing both sides works on every engine
        # without needing CITEXT or per-engine branches.
        cursor = await db.execute(
            """SELECT * FROM vendor_oid_registry
               WHERE LOWER(?) LIKE '%' || LOWER(device_type) || '%'
               ORDER BY LENGTH(device_type) DESC LIMIT 1""",
            (device_type,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def upsert_vendor_oid(
    vendor: str,
    device_type: str,
    cpu_oid: str = "",
    cpu_walk: int = 1,
    mem_used_oid: str = "",
    mem_free_oid: str = "",
    mem_total_oid: str = "",
    uptime_oid: str = "1.3.6.1.2.1.1.3",
    notes: str = "",
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO vendor_oid_registry
               (vendor, device_type, cpu_oid, cpu_walk, mem_used_oid, mem_free_oid, mem_total_oid, uptime_oid, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(vendor, device_type) DO UPDATE SET
                   cpu_oid=excluded.cpu_oid, cpu_walk=excluded.cpu_walk,
                   mem_used_oid=excluded.mem_used_oid, mem_free_oid=excluded.mem_free_oid,
                   mem_total_oid=excluded.mem_total_oid, uptime_oid=excluded.uptime_oid,
                   notes=excluded.notes""",
            (vendor, device_type, cpu_oid, cpu_walk, mem_used_oid, mem_free_oid, mem_total_oid, uptime_oid, notes),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def delete_vendor_oid(entry_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM vendor_oid_registry WHERE id = ?", (entry_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Trap / Syslog Events
# ═════════════════════════════════════════════════════════════════════════════


async def create_trap_syslog_event(
    source_ip: str,
    event_type: str = "trap",
    facility: str = "",
    severity: str = "info",
    oid: str = "",
    message: str = "",
    raw_data: str = "",
    host_id: int | None = None,
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO trap_syslog_events
               (source_ip, host_id, event_type, facility, severity, oid, message, raw_data)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (source_ip, host_id, event_type, facility, severity, oid, message, raw_data),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def create_trap_syslog_events_batch(rows: list[tuple]) -> int:
    """Insert many trap/syslog events in one transaction.

    ``rows`` are (source_ip, host_id, event_type, facility, severity, oid,
    message, raw_data[, transport]) tuples; ``transport`` (``udp``, ``tcp``
    or ``tls``) is ``udp`` when left out. The receivers buffer per-message
    events and flush here so a device log storm costs one commit per flush
    tick instead of one per packet. If a cached host ID no longer exists,
    keep the event with no host instead of rejecting the batch.
    """
    if not rows:
        return 0
    values = [tuple(row) if len(row) > 8 else (*row, "udp") for row in rows]
    db = await _dbcore.get_db()
    try:
        # Lock each existing host key until commit so a concurrent deletion
        # cannot invalidate it between the lookup and the foreign-key check.
        await db.executemany(
            """INSERT INTO trap_syslog_events
               (source_ip, host_id, event_type, facility, severity, oid, message, raw_data, transport)
               VALUES (?, (SELECT id FROM hosts WHERE id = ? FOR KEY SHARE), ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


# The columns the event viewer's text search matches (case ignored).
_EVENT_SEARCH_COLUMNS = ("e.message", "e.source_ip", "h.hostname", "e.oid", "e.facility")


def _event_time_text(moment: datetime) -> str:
    """``moment`` as the stored ``received_at`` text (UTC, whole second)."""
    utc = moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)
    return utc.strftime("%Y-%m-%d %H:%M:%S")


def _events_where(
    event_type: str | None,
    host_id: int | None,
    severity: str | None,
    group_ids: Iterable[int] | None,
    search: str,
    since: datetime | None,
    until: datetime | None,
    max_id: int | None = None,
) -> tuple[str, list]:
    """The ``WHERE`` of the event viewer's list, count and volume (over
    ``trap_syslog_events e LEFT JOIN hosts h``): ``since`` inclusive,
    ``until`` exclusive, ``max_id`` keeps the events stored up to that id."""
    clauses: list[str] = []
    params: list = []
    if event_type:
        clauses.append("e.event_type = ?")
        params.append(event_type)
    if host_id is not None:
        clauses.append("e.host_id = ?")
        params.append(host_id)
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    if severity:
        clauses.append("e.severity = ?")
        params.append(severity)
    if since is not None:
        clauses.append("e.received_at >= ?")
        params.append(_event_time_text(since))
    if until is not None:
        clauses.append("e.received_at < ?")
        params.append(_event_time_text(until))
    if max_id is not None:
        clauses.append("e.id <= ?")
        params.append(int(max_id))
    search_sql = search_clause(_EVENT_SEARCH_COLUMNS, search, params)
    if search_sql:
        clauses.append(search_sql)
    return ("WHERE " + " AND ".join(clauses)) if clauses else "", params


async def get_trap_syslog_events(
    event_type: str | None = None,
    host_id: int | None = None,
    severity: str | None = None,
    limit: int = 200,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
    offset: int = 0,
    max_id: int | None = None,
    before: tuple[str, int] | None = None,
) -> list[dict]:
    """Trap and syslog events, newest first; ``group_ids`` keeps the events
    of hosts in those inventory groups (object scope: an event from an
    unknown source is left out), ``search`` those whose message, sender
    address, hostname, OID or facility contains it (case ignored,
    wildcards literal), ``since`` / ``until`` those received in that
    window; ``offset`` skips that many for a page; ``max_id`` leaves out
    events stored after that id (a stable window while events arrive);
    ``before`` is the ``(received_at, id)`` of the last event of the
    previous page and returns only the events after it in this order (a
    page that costs the same at any depth, unlike a large ``offset``).
    ``count_trap_syslog_events`` counts them."""
    where, params = _events_where(event_type, host_id, severity, group_ids, search, since, until, max_id)
    if before is not None:
        seen_at, seen_id = str(before[0]), int(before[1])
        # The leading ``<=`` is redundant, but it is the bound the planner
        # turns into an index condition on received_at; the OR alone is only
        # a filter and would walk the index from the newest event.
        where += (" AND " if where else "WHERE ") + (
            "e.received_at <= ? AND (e.received_at < ? OR e.id < ?)"
        )
        params.extend([seen_at, seen_at, seen_id])
    params.append(int(limit))
    page = " LIMIT ?"
    if offset:
        page += " OFFSET ?"
        params.append(int(offset))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT e.*, h.hostname, h.ip_address
                FROM trap_syslog_events e
                LEFT JOIN hosts h ON h.id = e.host_id
                {where}
                ORDER BY e.received_at DESC, e.id DESC{page}""",  # nosec B608 - fragments built from constants, values bound
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_trap_syslog_events(
    event_type: str | None = None,
    host_id: int | None = None,
    severity: str | None = None,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
) -> int:
    """How many events ``get_trap_syslog_events`` returns with the same
    filters and no limit."""
    where, params = _events_where(event_type, host_id, severity, group_ids, search, since, until)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT COUNT(*) AS n FROM trap_syslog_events e
                LEFT JOIN hosts h ON h.id = e.host_id
                {where}""",  # nosec B608 - fragments built from constants, values bound
            tuple(params),
        )
        row = await cursor.fetchone()
        return int(row["n"] or 0) if row else 0
    finally:
        await db.close()


# Volume bucket -> how many leading characters of ``received_at``
# (``YYYY-MM-DD HH:MM:SS``) name it, and the text that completes its start.
_EVENT_BUCKETS: dict[str, tuple[int, str]] = {"hour": (13, ":00:00"), "day": (10, " 00:00:00")}


async def get_trap_syslog_event_volume(
    event_type: str | None = None,
    host_id: int | None = None,
    severity: str | None = None,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
    bucket: str = "hour",
    top_senders: int = 10,
) -> dict:
    """How many events match the event viewer's filters (as
    ``get_trap_syslog_events``), per ``bucket`` (``hour`` or ``day``, UTC)
    and severity, and the ``top_senders`` senders with the most:
    ``{"buckets": [{"start", "severity", "count"}], "senders":
    [{"host_id", "hostname", "source_ip", "count"}]}``, buckets oldest
    first."""
    width, tail = _EVENT_BUCKETS[bucket]
    where, params = _events_where(event_type, host_id, severity, group_ids, search, since, until)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT SUBSTR(e.received_at, 1, {width}) AS b, e.severity AS severity, COUNT(*) AS n
                FROM trap_syslog_events e
                LEFT JOIN hosts h ON h.id = e.host_id
                {where}
                GROUP BY SUBSTR(e.received_at, 1, {width}), e.severity
                ORDER BY b""",  # nosec B608 - width is a constant of _EVENT_BUCKETS, values bound
            tuple(params),
        )
        buckets = [
            {"start": f"{r['b']}{tail}", "severity": r["severity"] or "", "count": int(r["n"])}
            for r in await cursor.fetchall()
        ]
        cursor = await db.execute(
            f"""SELECT e.host_id AS host_id, e.source_ip AS source_ip, MAX(h.hostname) AS hostname,
                       COUNT(*) AS n
                FROM trap_syslog_events e
                LEFT JOIN hosts h ON h.id = e.host_id
                {where}
                GROUP BY e.host_id, e.source_ip
                ORDER BY n DESC, e.source_ip
                LIMIT ?""",  # nosec B608 - fragments built from constants, values bound
            (*params, int(top_senders)),
        )
        senders = [
            {"host_id": r["host_id"], "hostname": r["hostname"], "source_ip": r["source_ip"], "count": int(r["n"])}
            for r in await cursor.fetchall()
        ]
        return {"buckets": buckets, "senders": senders}
    finally:
        await db.close()


async def delete_old_trap_syslog_events(retention_days: int = 30) -> int:
    return await _dbcore.chunked_delete(
        "trap_syslog_events",
        "received_at < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )


# ── Event viewer saved searches ───────────────────────────────────────────────

# How many saved searches one user may keep.
EVENT_SAVED_SEARCHES_MAX = 50


async def list_event_saved_searches(user_id: int) -> list[dict]:
    """A user's saved event searches by name: ``id``, ``name``, ``filters``
    (the decoded dict) and ``created_at``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id, name, filters, created_at FROM event_saved_searches WHERE user_id = ? ORDER BY LOWER(name), id",
            (int(user_id),),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        try:
            filters = json.loads(row.get("filters") or "{}")
        except ValueError:
            filters = {}
        row["filters"] = filters if isinstance(filters, dict) else {}
    return rows


async def save_event_saved_search(user_id: int, name: str, filters: dict) -> int | None:
    """Store a user's search under ``name``; one of the same name is
    replaced. Returns its id, or None when the user already keeps
    ``EVENT_SAVED_SEARCHES_MAX`` others."""
    text = json.dumps(filters, sort_keys=True)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id FROM event_saved_searches WHERE user_id = ? AND name = ?",
            (int(user_id), name),
        )
        row = await cursor.fetchone()
        if row:
            await db.execute(
                "UPDATE event_saved_searches SET filters = ?, created_at = datetime('now') WHERE id = ?",
                (text, row["id"]),
            )
            await db.commit()
            return int(row["id"])
        cursor = await db.execute("SELECT COUNT(*) AS n FROM event_saved_searches WHERE user_id = ?", (int(user_id),))
        count = await cursor.fetchone()
        if count and int(count["n"] or 0) >= EVENT_SAVED_SEARCHES_MAX:
            return None
        cursor = await db.execute(
            "INSERT INTO event_saved_searches (user_id, name, filters) VALUES (?, ?, ?) RETURNING id",
            (int(user_id), name, text),
        )
        inserted = await cursor.fetchone()
        await db.commit()
        return int(inserted["id"])
    finally:
        await db.close()


async def delete_event_saved_search(user_id: int, search_id: int) -> bool:
    """Delete one of a user's saved searches; False when the user has none
    with that id."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM event_saved_searches WHERE id = ? AND user_id = ?",
            (int(search_id), int(user_id)),
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


# ── Dashboards ─────────────────────────────────────────────────────────────────


async def list_dashboards(owner: str | None = None) -> list[dict]:
    """Every dashboard, or with ``owner`` those of that user plus every shared
    one (a ``shared_with`` rule is set): the caller keeps the shared ones whose
    rule allows the viewer."""
    db = await _dbcore.get_db(read_only=True)
    try:
        if owner is not None:
            cursor = await db.execute(
                "SELECT * FROM dashboards WHERE owner = ? OR shared_with <> '' ORDER BY updated_at DESC", (owner,)
            )
        else:
            cursor = await db.execute("SELECT * FROM dashboards ORDER BY updated_at DESC")
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_dashboard(dashboard_id: int) -> dict | None:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT * FROM dashboards WHERE id = ?", (dashboard_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        dashboard = dict(row)
        cursor2 = await db.execute(
            "SELECT * FROM dashboard_panels WHERE dashboard_id = ? ORDER BY grid_y, grid_x",
            (dashboard_id,),
        )
        dashboard["panels"] = rows_to_list(await cursor2.fetchall())
        return dashboard
    finally:
        await db.close()


async def create_dashboard(
    name: str,
    description: str = "",
    owner: str = "",
    layout_json: str = "{}",
    variables_json: str = "[]",
) -> dict:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO dashboards (name, description, owner, layout_json, variables_json)
               VALUES (?, ?, ?, ?, ?)""",
            (name, description, owner, layout_json, variables_json),
        )
        await db.commit()
        new_id = cursor.lastrowid
        cursor2 = await db.execute("SELECT * FROM dashboards WHERE id = ?", (new_id,))
        return dict(await cursor2.fetchone())
    finally:
        await db.close()


async def import_dashboard(
    name: str,
    description: str,
    owner: str,
    layout_json: str,
    variables_json: str,
    panels: list[dict],
) -> dict:
    """Create a dashboard and all its panels in one transaction: a failure on
    any panel leaves nothing behind. Returns the dashboard with its panels."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO dashboards (name, description, owner, layout_json, variables_json)
               VALUES (?, ?, ?, ?, ?)""",
            (name, description, owner, layout_json, variables_json),
        )
        new_id = cursor.lastrowid
        for p in panels:
            await db.execute(
                """INSERT INTO dashboard_panels
                   (dashboard_id, title, chart_type, metric_query_json, grid_x, grid_y, grid_w, grid_h, options_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    new_id,
                    p["title"],
                    p["chart_type"],
                    p["metric_query_json"],
                    p["grid_x"],
                    p["grid_y"],
                    p["grid_w"],
                    p["grid_h"],
                    p["options_json"],
                ),
            )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    finally:
        await db.close()
    return await get_dashboard(int(new_id))


async def update_dashboard(dashboard_id: int, **kwargs) -> dict | None:
    allowed = {"name", "description", "layout_json", "variables_json", "is_default", "shared_with"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        return await get_dashboard(dashboard_id)
    sets = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values())
    vals.append(dashboard_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE dashboards SET {sets}, updated_at = datetime('now') WHERE id = ?",
            tuple(vals),
        )
        await db.commit()
        return await get_dashboard(dashboard_id)
    finally:
        await db.close()


async def delete_dashboard(dashboard_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM dashboards WHERE id = ?", (dashboard_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def create_dashboard_panel(
    dashboard_id: int,
    title: str = "",
    chart_type: str = "line",
    metric_query_json: str = "{}",
    grid_x: int = 0,
    grid_y: int = 0,
    grid_w: int = 6,
    grid_h: int = 4,
    options_json: str = "{}",
) -> dict:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO dashboard_panels
               (dashboard_id, title, chart_type, metric_query_json, grid_x, grid_y, grid_w, grid_h, options_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (dashboard_id, title, chart_type, metric_query_json, grid_x, grid_y, grid_w, grid_h, options_json),
        )
        # Update dashboard timestamp in same transaction
        await db.execute("UPDATE dashboards SET updated_at = datetime('now') WHERE id = ?", (dashboard_id,))
        await db.commit()
        new_id = cursor.lastrowid
        cursor2 = await db.execute("SELECT * FROM dashboard_panels WHERE id = ?", (new_id,))
        return dict(await cursor2.fetchone())
    finally:
        await db.close()


async def update_dashboard_panel(dashboard_id: int, panel_id: int, **kwargs) -> dict | None:
    """Update a panel of ``dashboard_id``; ``None`` when that dashboard has no such panel."""
    allowed = {"title", "chart_type", "metric_query_json", "grid_x", "grid_y", "grid_w", "grid_h", "options_json"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        # Nothing to change: answer with the panel as it is.
        db = await _dbcore.get_db(read_only=True)
        try:
            cursor = await db.execute(
                "SELECT * FROM dashboard_panels WHERE id = ? AND dashboard_id = ?", (panel_id, dashboard_id)
            )
            row = await cursor.fetchone()
            return dict(row) if row else None
        finally:
            await db.close()
    set_exprs = [f"{k} = ?" for k in updates]
    sql, sql_params = _safe_dynamic_update("dashboard_panels", set_exprs, list(updates.values()), "id = ?", panel_id)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id FROM dashboard_panels WHERE id = ? AND dashboard_id = ?", (panel_id, dashboard_id)
        )
        if not await cursor.fetchone():
            return None
        await db.execute(sql, sql_params)
        cursor = await db.execute("SELECT * FROM dashboard_panels WHERE id = ?", (panel_id,))
        row = await cursor.fetchone()
        # Update parent dashboard timestamp in same transaction
        await db.execute("UPDATE dashboards SET updated_at = datetime('now') WHERE id = ?", (dashboard_id,))
        await db.commit()
        return dict(row) if row else None
    finally:
        await db.close()


async def delete_dashboard_panel(dashboard_id: int, panel_id: int) -> bool:
    """Delete a panel of ``dashboard_id``; ``False`` when that dashboard has no such panel."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM dashboard_panels WHERE id = ? AND dashboard_id = ?", (panel_id, dashboard_id)
        )
        deleted = cursor.rowcount > 0
        if deleted:
            await db.execute("UPDATE dashboards SET updated_at = datetime('now') WHERE id = ?", (dashboard_id,))
        await db.commit()
        return deleted
    finally:
        await db.close()


# ── Annotations ────────────────────────────────────────────────────────────────


async def get_annotations_in_range(
    host_id: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    categories: list[str] | None = None,
) -> list[dict]:
    """Deployment, config and alert audit events, newest first, from
    ``start`` to ``end`` (both kept; no zone: UTC; compared with the stored
    text as times, ``_time_compare``)."""
    db = await _dbcore.get_db()
    try:
        results = []
        cats = categories or ["deployment", "config", "alert"]

        # When host_id is provided, find deployment IDs that involve this host
        # so we can filter deployment annotations to only relevant ones.
        host_deployment_ids: set[int] | None = None
        if host_id is not None and "deployment" in cats:
            dep_cursor = await db.execute(
                "SELECT id, host_ids FROM deployments",
            )
            host_deployment_ids = set()
            for dep_row in await dep_cursor.fetchall():
                dep = dict(dep_row)
                try:
                    ids = json.loads(dep.get("host_ids") or "[]")
                    if host_id in ids:
                        host_deployment_ids.add(dep["id"])
                except (json.JSONDecodeError, TypeError) as exc:
                    _LOGGER.debug("skipping deployment %s: bad host_ids JSON: %s", dep.get("id"), exc)

        # Audit events
        if any(c in cats for c in ["deployment", "config", "alert"]):
            where = ["1=1"]
            params: list = []
            for op, moment in ((">=", start), ("<=", end)):
                if moment is not None:
                    clause, args = _time_compare("timestamp", op, moment)
                    where.append(clause)
                    params.extend(args)
            cat_filter = []
            if "deployment" in cats:
                cat_filter.append("category LIKE '%deploy%'")
            if "config" in cats:
                cat_filter.append("category LIKE '%config%'")
            if "alert" in cats:
                cat_filter.append("category LIKE '%alert%'")
            if cat_filter:
                where.append(f"({' OR '.join(cat_filter)})")

            cursor = await db.execute(
                f"SELECT * FROM audit_events WHERE {' AND '.join(where)} ORDER BY timestamp DESC LIMIT 500",
                tuple(params),
            )
            for row in await cursor.fetchall():
                r = dict(row)
                cat = (
                    "deployment"
                    if "deploy" in (r.get("category") or "")
                    else "config"
                    if "config" in (r.get("category") or "")
                    else "alert"
                    if "alert" in (r.get("category") or "")
                    else "other"
                )

                # Filter by host_id when provided
                if host_id is not None:
                    detail = r.get("detail", "")
                    if cat == "deployment" and host_deployment_ids is not None:
                        # Check if this event references a deployment that involves the host
                        dep_id_match = re.search(r"id=(\d+)", detail)
                        if dep_id_match:
                            dep_id = int(dep_id_match.group(1))
                            if dep_id not in host_deployment_ids:
                                continue
                        else:
                            continue
                    elif cat in ("config", "alert"):
                        # Check if detail references this host_id
                        # An exact id: host_id=1 must not match host_id=15.
                        if host_id not in {int(m) for m in _AUDIT_HOST_RE.findall(detail)}:
                            continue

                # The host the event is about: the one asked for when it is
                # named, else the first named.
                named_ids = [int(m) for m in _AUDIT_HOST_RE.findall(r.get("detail") or "")]
                about = host_id if host_id in named_ids else (named_ids[0] if named_ids else None)
                results.append(
                    {
                        "timestamp": r.get("timestamp"),
                        "title": r.get("action", ""),
                        "description": r.get("detail", ""),
                        "category": cat,
                        "user": r.get("user", ""),
                        "host_id": about,
                        "hostname": None,
                    }
                )

        # The name of each host an event names, in one statement, so the
        # feed can link it to its device page; a deleted host keeps no name.
        named = sorted({r["host_id"] for r in results if r["host_id"] is not None})
        if named:
            placeholders = ",".join("?" for _ in named)
            cursor = await db.execute(f"SELECT id, hostname FROM hosts WHERE id IN ({placeholders})", tuple(named))
            names = {int(row["id"]): row["hostname"] for row in await cursor.fetchall()}
            for r in results:
                if r["host_id"] is not None:
                    r["hostname"] = names.get(r["host_id"])
        return results
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Correlation Queries
# ═════════════════════════════════════════════════════════════════════════════


async def get_config_drift_events_in_range(
    host_ids: list[int],
    start: str,
    end: str,
) -> list[dict]:
    """Return config drift events for the given hosts within a time range."""
    if not host_ids:
        return []
    start, end = _stored_bound(start), _stored_bound(end)
    db = await _dbcore.get_db(read_only=True)
    try:
        placeholders = ",".join("?" for _ in host_ids)
        cursor = await db.execute(
            f"""SELECT d.*, h.hostname, h.ip_address
                FROM config_drift_events d
                LEFT JOIN hosts h ON h.id = d.host_id
                WHERE d.host_id IN ({placeholders})
                  AND d.detected_at >= ? AND d.detected_at <= ?
                ORDER BY d.detected_at DESC LIMIT 200""",
            (*host_ids, start, end),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_monitoring_alerts_in_range(
    host_ids: list[int],
    start: str,
    end: str,
) -> list[dict]:
    """Return monitoring alerts for the given hosts within a time range."""
    from routes.db.monitoring import _alert_row

    if not host_ids:
        return []
    # PostgreSQL writes fractional seconds and a zone. A whole-second text
    # upper bound would drop alerts raised just before the request.
    lower, upper = parse_time(start), parse_time(end)
    if lower is None or upper is None:
        return []
    since, since_args = _time_compare("a.created_at", ">=", lower)
    until, until_args = _time_compare("a.created_at", "<=", upper)
    db = await _dbcore.get_db(read_only=True)
    try:
        placeholders = ",".join("?" for _ in host_ids)
        cursor = await db.execute(
            f"""SELECT a.*, h.hostname, h.ip_address
                FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE a.host_id IN ({placeholders})
                  AND {since} AND {until}
                ORDER BY a.created_at::timestamptz DESC LIMIT 200""",
            (*host_ids, *since_args, *until_args),
        )
        return [_alert_row(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_deployments_for_host_in_range(
    host_id: int,
    start: str,
    end: str,
) -> list[dict]:
    """Return deployments that include the given host within a time range."""
    start, end = _stored_bound(start), _stored_bound(end)
    db = await _dbcore.get_db(read_only=True)
    try:
        # Explicit columns: consumers (alert-correlation API, root-cause
        # classifier) need identity/status fields only - proposed_commands
        # can be a multi-KB blob per row and never leaves this function.
        cursor = await db.execute(
            """SELECT id, name, description, status, change_type, host_ids,
                      created_by, started_at, finished_at
               FROM deployments
               WHERE started_at >= ? AND started_at <= ?
               ORDER BY started_at DESC LIMIT 50""",
            (start, end),
        )
        results = []
        for row in await cursor.fetchall():
            dep = dict(row)
            try:
                ids = json.loads(dep.get("host_ids") or "[]")
                if host_id in ids:
                    results.append(dep)
            except (json.JSONDecodeError, TypeError) as exc:
                _LOGGER.debug("skipping deployment %s: bad host_ids JSON: %s", dep.get("id"), exc)
        return results
    finally:
        await db.close()


async def get_audit_events_for_deployment(
    deployment_id: int,
    start: str,
    end: str,
) -> list[dict]:
    """Return audit events related to a deployment within a time range."""
    start, end = _stored_bound(start), _stored_bound(end)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM audit_events
               WHERE timestamp >= ? AND timestamp <= ?
                 AND detail LIKE ?
               ORDER BY timestamp DESC LIMIT 200""",
            (start, end, f"%id={deployment_id}%"),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Availability Tracking
# ═════════════════════════════════════════════════════════════════════════════


async def record_availability_transition(
    host_id: int,
    entity_type: str,
    entity_id: str,
    old_state: str,
    new_state: str,
    poll_id: int | None = None,
) -> int:
    """Record a state transition (up/down) for a host or interface."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO availability_transitions
               (host_id, entity_type, entity_id, old_state, new_state, poll_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (host_id, entity_type, entity_id, old_state, new_state, poll_id),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_last_availability_state(
    host_id: int,
    entity_type: str = "host",
    entity_id: str = "",
) -> dict | None:
    """Get the most recent availability transition for an entity."""
    states = await get_last_availability_states(host_id, entity_type)
    if entity_id not in states:
        return None
    return {"entity_id": entity_id, "new_state": states[entity_id]}


async def get_last_availability_states(
    host_id: int,
    entity_type: str,
) -> dict[str, str]:
    """Return the latest new_state keyed by entity_id for one host + type."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT a.entity_id, a.new_state
               FROM availability_transitions a
               INNER JOIN (
                   SELECT entity_id, MAX(id) AS max_id
                   FROM availability_transitions
                   WHERE host_id = ? AND entity_type = ?
                   GROUP BY entity_id
               ) latest ON a.id = latest.max_id
               WHERE a.host_id = ? AND a.entity_type = ?""",
            (host_id, entity_type, host_id, entity_type),
        )
        return {row["entity_id"]: row["new_state"] for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_down_host_states(last_polls: int) -> list[dict]:
    """Every host whose last availability state is ``down``, in one query:
    ``host_id``, ``hostname``, ``ip_address``, ``group_id``,
    ``address_confirmed``, ``down_since`` (the down transition),
    ``poll_id`` (its newest poll) and ``failed_polls`` (how many of its
    last ``last_polls`` polls failed), by host id. Only the hosts polled
    now (monitoring mode ``full`` or ``ping``): a host set to ``source`` or
    ``off`` is never reported down by its old polls. An ``unknown`` state
    (not polled, ``netcontrol.poll_staleness``) is skipped: a down host the
    poller stopped reaching stays down until a poll says otherwise."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, h.hostname, h.ip_address, h.group_id,
                      h.address_confirmed, t.transition_at AS down_since,
                      (SELECT p.id FROM monitoring_polls p
                       WHERE p.host_id = h.id
                       ORDER BY p.polled_at DESC, p.id DESC LIMIT 1) AS poll_id,
                      (SELECT COUNT(*) FROM (
                           SELECT p.poll_status FROM monitoring_polls p
                           WHERE p.host_id = h.id
                           ORDER BY p.polled_at DESC, p.id DESC LIMIT ?
                       ) lp WHERE lp.poll_status <> 'ok') AS failed_polls
               FROM hosts h
               JOIN LATERAL (
                   SELECT a.new_state, a.transition_at FROM availability_transitions a
                   WHERE a.host_id = h.id AND a.entity_type = 'host' AND a.entity_id = ''
                     AND a.new_state <> 'unknown'
                   ORDER BY a.id DESC LIMIT 1
               ) t ON TRUE
               WHERE t.new_state = 'down' AND {POLLED_HOST_SQL}
               ORDER BY h.id""",  # noqa: S608 - fixed fragment
            (max(1, int(last_polls)),),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def record_availability_transitions_batch(
    transitions: list[tuple],
    *,
    transition_at: str | None = None,
) -> int:
    """Insert multiple availability transitions in one transaction.
    ``transition_at``: their time as stored text (the poll's read time, for a
    result read earlier than it is stored); now when not given."""
    if not transitions:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO availability_transitions
               (host_id, entity_type, entity_id, old_state, new_state, poll_id, transition_at)
               VALUES (?, ?, ?, ?, ?, ?, COALESCE(CAST(? AS TEXT), datetime('now')))""",
            [(*row, transition_at) for row in transitions],
        )
        await db.commit()
        return len(transitions)
    finally:
        await db.close()


async def get_availability_transitions(
    host_id: int | None = None,
    entity_type: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 500,
    group_id: int | None = None,
    days: int | None = None,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """State transitions, newest first. ``group_id`` keeps the hosts of one
    inventory group and ``days`` the last N days, the same filters as
    ``get_outage_history``; ``group_ids`` the hosts of those inventory
    groups (object scope). ``start`` and ``end`` (both kept; no zone: UTC)
    are compared with the stored text as times (``_time_compare``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["1=1"]
        params: list = []
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            clauses.append(scope_sql)
            params.extend(scope_params)
        if host_id is not None:
            clauses.append("a.host_id = ?")
            params.append(host_id)
        if group_id is not None:
            clauses.append("h.group_id = ?")
            params.append(group_id)
        if days is not None:
            clauses.append("a.transition_at >= datetime('now', '-' || ? || ' days')")
            params.append(days)
        if entity_type:
            clauses.append("a.entity_type = ?")
            params.append(entity_type)
        for op, moment in ((">=", start), ("<=", end)):
            if moment is not None:
                clause, args = _time_compare("a.transition_at", op, moment)
                clauses.append(clause)
                params.extend(args)
        where = " AND ".join(clauses)
        params.append(limit)
        cursor = await db.execute(
            f"""SELECT a.*, h.hostname, h.ip_address
                FROM availability_transitions a
                JOIN hosts h ON h.id = a.host_id
                WHERE {where}
                ORDER BY a.transition_at DESC LIMIT ?""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── Time-weighted uptime ─────────────────────────────────────────────────────

_UPTIME_FMT = "%Y-%m-%d %H:%M:%S"


def _uptime_parse(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        return datetime.strptime(str(stamp)[:19].replace("T", " "), _UPTIME_FMT)
    except ValueError:
        return None


def _merged_spans(spans: Iterable[tuple[str, str]], start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """``spans`` (stored-text UTC) clipped to ``[start, end]`` and merged
    where they overlap, oldest first."""
    parsed = []
    for a, b in spans:
        lo, hi = _uptime_parse(a), _uptime_parse(b)
        if lo is None or hi is None:
            continue
        lo, hi = max(lo, start), min(hi, end)
        if lo < hi:
            parsed.append((lo, hi))
    merged: list[tuple[datetime, datetime]] = []
    for lo, hi in sorted(parsed):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _overlap_seconds(spans: list[tuple[datetime, datetime]], lo: datetime, hi: datetime) -> float:
    return sum(max(0.0, (min(hi, b) - max(lo, a)).total_seconds()) for a, b in spans if a < hi and b > lo)


def time_weighted_uptime(
    initial_state: str,
    transitions: list[tuple[str, str]],
    *,
    window_start: str,
    now: str,
    excluded: Iterable[tuple[str, str]] = (),
) -> dict:
    """Time-weighted availability of one entity (an inventory host, a
    topology entity, a service) over ``[window_start, now]``.

    ``initial_state`` is the state at ``window_start`` (``unknown`` when it
    was not tracked yet); ``transitions`` are ``(transition_at, new_state)``
    in time order, inside the window. Returns the seconds spent in each
    state, ``uptime_pct`` ((up + degraded) / (up + degraded + down), ``None``
    when no state was known in the window: unknown time is left out) and the
    down ``outages`` as ``(started_at, ended_at | None)`` (an outage under
    way at the window start begins at the window start).

    ``excluded``: ``(start, end)`` spans (maintenance windows left out of
    SLA, ``routes.db.maintenance.host_maintenance_spans``); time inside one
    is ``maintenance_seconds`` whatever the state, and left out of
    ``uptime_pct`` as unknown time is. Outages are listed all the same."""
    start, end = _uptime_parse(window_start), _uptime_parse(now)
    if start is None or end is None:
        raise ValueError("window_start and now must be timestamps")
    spans = _merged_spans(excluded, start, end)
    seconds = {"up": 0.0, "degraded": 0.0, "down": 0.0, "unknown": 0.0}
    maintenance = 0.0

    def _add(state_name: str, lo: datetime, hi: datetime) -> None:
        nonlocal maintenance
        total = max(0.0, (hi - lo).total_seconds())
        inside = _overlap_seconds(spans, lo, hi) if spans and total else 0.0
        seconds[state_name] += total - inside
        maintenance += inside

    outages: list[list[str | None]] = []
    state, since = initial_state if initial_state in seconds else "unknown", start
    if state == "down":
        outages.append([start.strftime(_UPTIME_FMT), None])
    for stamp, new_state in transitions:
        moment = _uptime_parse(stamp)
        if moment is None:
            continue
        moment = min(max(moment, start), end)
        _add(state, since, moment)
        new_state = new_state if new_state in seconds else "unknown"
        if new_state == "down" and state != "down":
            outages.append([moment.strftime(_UPTIME_FMT), None])
        elif state == "down" and new_state != "down" and outages:
            outages[-1][1] = moment.strftime(_UPTIME_FMT)
        state, since = new_state, moment
    _add(state, since, end)
    known = seconds["up"] + seconds["degraded"] + seconds["down"]
    return {
        "uptime_pct": round((seconds["up"] + seconds["degraded"]) / known * 100, 3) if known else None,
        "up_seconds": round(seconds["up"]),
        "degraded_seconds": round(seconds["degraded"]),
        "down_seconds": round(seconds["down"]),
        "unknown_seconds": round(seconds["unknown"]),
        "maintenance_seconds": round(maintenance),
        "outages": [(o[0], o[1]) for o in outages],
    }


async def host_state_history(
    db,
    window_start: str,
    window_end: str,
    host_ids: Iterable[int] | None = None,
) -> tuple[dict[int, str], dict[int, list[tuple[str, str]]], dict[int, list[tuple[str, str]]]]:
    """Each host's up / down / unknown record of ``[window_start,
    window_end)`` from ``availability_transitions``: the state it was in at
    the window start (its newest transition before it; a host with none
    has no entry), its transitions inside the window, oldest first, and the
    maintenance window time left out of its SLA
    (``routes.db.maintenance.host_maintenance_spans``).
    ``host_ids`` keeps those hosts (``None``: every host). ``db`` is an
    open connection."""
    ids = None if host_ids is None else {int(h) for h in host_ids}
    if ids is not None and not ids:
        return {}, {}, {}
    # A very large set is read whole and kept in Python (bind parameters
    # are limited); a scope or one host is filtered in SQL.
    in_sql, host_params = group_ids_condition("t.host_id", ids if ids is None or len(ids) <= 5000 else None)
    host_sql = f"AND {in_sql}" if in_sql else ""
    cursor = await db.execute(
        f"""SELECT DISTINCT ON (t.host_id) t.host_id, t.new_state
            FROM availability_transitions t
            WHERE t.entity_type = 'host' AND t.entity_id = '' AND t.transition_at < ? {host_sql}
            ORDER BY t.host_id, t.transition_at DESC, t.id DESC""",  # nosec B608 - fixed fragment
        (window_start, *host_params),
    )
    before = {
        int(r["host_id"]): str(r["new_state"])
        for r in rows_to_list(await cursor.fetchall())
        if ids is None or int(r["host_id"]) in ids
    }
    cursor = await db.execute(
        f"""SELECT t.host_id, t.transition_at, t.new_state
            FROM availability_transitions t
            WHERE t.entity_type = 'host' AND t.entity_id = ''
              AND t.transition_at >= ? AND t.transition_at < ? {host_sql}
            ORDER BY t.host_id, t.transition_at, t.id""",  # nosec B608 - fixed fragment
        (window_start, window_end, *host_params),
    )
    inside: dict[int, list[tuple[str, str]]] = {}
    for r in rows_to_list(await cursor.fetchall()):
        if ids is None or int(r["host_id"]) in ids:
            inside.setdefault(int(r["host_id"]), []).append((str(r["transition_at"]), str(r["new_state"])))
    excluded = await host_maintenance_spans(db, window_start, window_end, ids)
    return before, inside, excluded


def host_uptime_from_history(
    host_id: int,
    before: dict[int, str],
    inside: dict[int, list[tuple[str, str]]],
    window_start: str,
    window_end: str,
    *,
    excluded: dict[int, list[tuple[str, str]]],
) -> dict:
    """``time_weighted_uptime`` of one host from ``host_state_history``
    (``excluded``: its third part, the maintenance time left out), plus
    ``state``: the host's state at the window end (``None`` when no state
    was ever recorded up to it)."""
    changes = inside.get(host_id, [])
    stats = time_weighted_uptime(
        before.get(host_id, "unknown"),
        changes,
        window_start=window_start,
        now=window_end,
        excluded=excluded.get(host_id, ()),
    )
    stats["state"] = changes[-1][1] if changes else before.get(host_id)
    return stats


async def get_host_uptime(
    window_start: str,
    window_end: str,
    host_ids: Iterable[int] | None = None,
) -> dict[int, dict]:
    """Time-weighted uptime of the inventory hosts over ``[window_start,
    window_end)`` (stored-text UTC times), from their up / down transitions:
    ``{host_id: time_weighted_uptime(...) + state}``. The one host uptime
    figure: the SLA summary, the SLA targets and the Availability summary all
    read it. Time before a host's first recorded state, and time it was not
    polled (an ``unknown`` transition, ``netcontrol.poll_staleness``), is
    unknown and left out of ``uptime_pct``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        before, inside, excluded = await host_state_history(db, window_start, window_end, host_ids)
    finally:
        await db.close()
    hosts = set(before) | set(inside) if host_ids is None else {int(h) for h in host_ids}
    return {
        h: host_uptime_from_history(h, before, inside, window_start, window_end, excluded=excluded)
        for h in sorted(hosts)
    }


async def get_availability_summary(
    group_id: int | None = None,
    days: int = 30,
    *,
    group_ids: Iterable[int] | None = None,
    now: datetime | None = None,
) -> dict:
    """Compute availability summary with outage counts and uptime % from
    transitions; ``group_ids`` keeps the hosts of those inventory groups
    (object scope). A host's ``uptime_pct`` is ``get_host_uptime``'s over
    ``[now - days, now)`` (the SLA summary's figure): time-weighted, its
    ``unknown_seconds`` left out, ``None`` with no known state; the average
    is over the hosts with one. Only the hosts polled now (monitoring mode ``full`` or
    ``ping``): an ``off`` host contributes nothing, and a ``source`` host's
    availability is its entity's (the topology availability tracker)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        group_filter = f"AND {POLLED_HOST_SQL}"
        filter_params: list = []
        if group_id is not None:
            group_filter += " AND h.group_id = ?"
            filter_params.append(group_id)
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            group_filter += f" AND {scope_sql}"
            filter_params.extend(scope_params)

        # The window [now - days, now) as stored text (UTC).
        end_at = now or datetime.now(UTC)
        end_at = (end_at if end_at.tzinfo else end_at.replace(tzinfo=UTC)).astimezone(UTC).replace(tzinfo=None)
        window_end = end_at.strftime(_UPTIME_FMT)
        window_start = (end_at - timedelta(days=days)).strftime(_UPTIME_FMT)
        # One row per host with its outage count and its newest outage: a
        # constant number of queries however many hosts.
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, h.hostname, h.ip_address, h.status,
                       h.group_id,
                       (SELECT COUNT(*) FROM availability_transitions t
                        WHERE t.host_id = h.id AND t.entity_type = 'host'
                          AND t.new_state = 'down'
                          AND t.transition_at >= ? AND t.transition_at < ?
                       ) AS outage_count,
                       (SELECT k.new_state FROM availability_transitions k
                        WHERE k.host_id = h.id AND k.entity_type = 'host' AND k.entity_id = ''
                          AND k.new_state <> 'unknown'
                        ORDER BY k.id DESC LIMIT 1
                       ) AS known_state,
                       lo.down_at AS last_down_at,
                       lo.up_at AS last_up_at
                FROM hosts h
                LEFT JOIN LATERAL (
                    SELECT t1.transition_at AS down_at,
                           (SELECT MIN(t2.transition_at) FROM availability_transitions t2
                            WHERE t2.host_id = t1.host_id AND t2.entity_type = 'host'
                              AND t2.new_state = 'up' AND t2.transition_at > t1.transition_at
                           ) AS up_at
                    FROM availability_transitions t1
                    WHERE t1.host_id = h.id AND t1.entity_type = 'host' AND t1.new_state = 'down'
                    ORDER BY t1.transition_at DESC, t1.id DESC LIMIT 1
                ) lo ON TRUE
                WHERE 1=1 {group_filter}
                ORDER BY h.hostname""",
            (window_start, window_end, *filter_params),
        )
        hosts_raw = rows_to_list(await cursor.fetchall())

        # The one host uptime figure (``get_host_uptime``): time-weighted from
        # the transitions, unknown time left out.
        before, inside, excluded = await host_state_history(
            db, window_start, window_end, [h["host_id"] for h in hosts_raw]
        )

        hosts = []
        for h in hosts_raw:
            stats = host_uptime_from_history(
                int(h["host_id"]), before, inside, window_start, window_end, excluded=excluded
            )
            down_seconds = stats["down_seconds"]
            uptime_pct = stats["uptime_pct"]
            current_state = stats["state"]
            if current_state == "unknown" and h["known_state"] == "down":
                # Not polled since it went down: still down (as
                # ``get_down_host_states`` has it).
                current_state = "down"

            # The host's newest outage (not limited to the window).
            last_outage = None
            if h["last_down_at"] is not None:
                last_outage = {
                    "down_at": h["last_down_at"],
                    "up_at": h["last_up_at"],
                }

            hosts.append(
                {
                    "host_id": h["host_id"],
                    "hostname": h["hostname"],
                    "ip_address": h["ip_address"],
                    "group_id": h["group_id"],
                    # The state of the newest up / down change the polls
                    # recorded; the inventory status only for a host with
                    # none (it is the inventory's reachability check, which
                    # the polls do not update: every polled host read
                    # "unknown" beside its ongoing outage).
                    "current_state": current_state if current_state is not None else h["status"],
                    "uptime_pct": uptime_pct,
                    "outage_count": h["outage_count"] or 0,
                    "down_seconds": down_seconds,
                    "unknown_seconds": stats["unknown_seconds"],
                    "maintenance_seconds": stats["maintenance_seconds"],
                    "last_outage": last_outage,
                }
            )

        known = [h["uptime_pct"] for h in hosts if h["uptime_pct"] is not None]
        avg_uptime = round(sum(known) / len(known), 3) if known else None
        total_outages = sum(h["outage_count"] for h in hosts)
        currently_down = sum(1 for h in hosts if h["current_state"] in ("down", "error", "unreachable"))

        return {
            "period_days": days,
            "host_count": len(hosts),
            "avg_uptime_pct": avg_uptime,
            "total_outages": total_outages,
            "currently_down": currently_down,
            "hosts": hosts,
        }
    finally:
        await db.close()


async def get_outage_history(
    host_id: int | None = None,
    group_id: int | None = None,
    days: int = 30,
    limit: int = 200,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Get outage records (down transitions paired with recovery);
    ``group_ids`` keeps the hosts of those inventory groups (object scope)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        group_filter = ""
        params: list = [days]
        if host_id is not None:
            group_filter += " AND t1.host_id = ?"
            params.append(host_id)
        if group_id is not None:
            group_filter += " AND h.group_id = ?"
            params.append(group_id)
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            group_filter += f" AND {scope_sql}"
            params.extend(scope_params)
        params.append(limit)

        cursor = await db.execute(
            f"""SELECT t1.id, t1.host_id, h.hostname, h.ip_address,
                       t1.entity_type, t1.entity_id,
                       t1.transition_at AS down_at,
                       (SELECT MIN(t2.transition_at) FROM availability_transitions t2
                        WHERE t2.host_id = t1.host_id AND t2.entity_type = t1.entity_type
                          AND t2.entity_id = t1.entity_id
                          AND t2.new_state = 'up' AND t2.transition_at > t1.transition_at
                       ) AS up_at
                FROM availability_transitions t1
                JOIN hosts h ON h.id = t1.host_id
                WHERE t1.new_state = 'down'
                  AND t1.transition_at >= datetime('now', '-' || ? || ' days')
                  {group_filter}
                ORDER BY t1.transition_at DESC LIMIT ?""",
            tuple(params),
        )
        rows = rows_to_list(await cursor.fetchall())
        for r in rows:
            if r.get("down_at") and r.get("up_at"):
                try:
                    from datetime import datetime as dt

                    fmt = "%Y-%m-%d %H:%M:%S"
                    d = dt.strptime(r["down_at"][:19], fmt)
                    u = dt.strptime(r["up_at"][:19], fmt)
                    r["duration_seconds"] = int((u - d).total_seconds())
                except Exception:
                    r["duration_seconds"] = None
            else:
                r["duration_seconds"] = None
                if r.get("down_at") and not r.get("up_at"):
                    r["ongoing"] = True
        return rows
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Per-Port Utilization (95th Percentile)
# ═════════════════════════════════════════════════════════════════════════════


async def get_interface_utilization_summary(
    host_id: int,
    days: int = 1,
) -> list[dict]:
    """Per-interface utilization summary with avg, peak, and 95th percentile.

    One query for every interface. The averages and peaks cover the samples
    that have an inbound rate; each 95th percentile covers every sample in
    the window with that column set, and is the nearest-rank value at
    0-based index ``min(floor(n * 0.95), n - 1)`` of the sorted values (the
    float8 cast keeps that index identical to the Python ``int(n * 0.95)``
    it replaced; a ``numeric`` 0.95 or ``percentile_disc`` picks a
    different sample for some ``n``).
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT if_index,
                      MAX(if_name) FILTER (WHERE in_rate_bps IS NOT NULL) AS if_name,
                      MAX(if_speed_mbps) FILTER (WHERE in_rate_bps IS NOT NULL) AS if_speed_mbps,
                      COUNT(in_rate_bps) AS sample_count,
                      AVG(in_rate_bps) AS avg_in_bps,
                      AVG(out_rate_bps) FILTER (WHERE in_rate_bps IS NOT NULL) AS avg_out_bps,
                      MAX(in_rate_bps) AS peak_in_bps,
                      MAX(out_rate_bps) FILTER (WHERE in_rate_bps IS NOT NULL) AS peak_out_bps,
                      AVG(utilization_pct) FILTER (WHERE in_rate_bps IS NOT NULL) AS avg_util,
                      MAX(utilization_pct) FILTER (WHERE in_rate_bps IS NOT NULL) AS peak_util,
                      {_nearest_rank_p95_sql("utilization_pct")} AS p95_util,
                      {_nearest_rank_p95_sql("in_rate_bps")} AS p95_in_bps,
                      {_nearest_rank_p95_sql("out_rate_bps")} AS p95_out_bps
               FROM interface_ts
               WHERE host_id = ?
                 AND sampled_at >= {_now_minus_expr("days")}
               GROUP BY if_index
               HAVING COUNT(in_rate_bps) > 0
               ORDER BY MAX(if_name) FILTER (WHERE in_rate_bps IS NOT NULL), if_index""",
            (host_id, days),
        )
        interfaces = rows_to_list(await cursor.fetchall())

        for iface in interfaces:
            # The bps percentiles are only reported beside a utilization one.
            if iface["p95_util"] is None:
                iface["p95_in_bps"] = None
                iface["p95_out_bps"] = None
            for k in (
                "avg_in_bps",
                "avg_out_bps",
                "peak_in_bps",
                "peak_out_bps",
                "avg_util",
                "peak_util",
                "p95_util",
                "p95_in_bps",
                "p95_out_bps",
            ):
                if iface.get(k) is not None:
                    iface[k] = round(iface[k], 2)

        return interfaces
    finally:
        await db.close()


def _nearest_rank_p95_sql(column: str) -> str:
    """SQL for the 95th percentile of ``column`` per group, nearest rank:
    the sorted non-NULL values at 0-based index ``min(floor(n * 0.95),
    n - 1)``; NULL when the group has none. ``column`` is a fixed column
    name from this module, never input."""
    n = f"COUNT({column})"
    return (
        f"(array_agg({column} ORDER BY {column}) FILTER (WHERE {column} IS NOT NULL))"
        f"[CAST(LEAST(floor({n} * CAST(0.95 AS DOUBLE PRECISION)), {n} - 1) AS INTEGER) + 1]"
    )


async def get_port_detail_ts(
    host_id: int,
    if_index: int,
    start: str | None = None,
    end: str | None = None,
    limit: int = 5000,
) -> dict:
    """Detailed time-series for a single port with summary stats."""
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["host_id = ?", "if_index = ?"]
        params: list = [host_id, if_index]
        if start:
            clauses.append("sampled_at >= ?")
            params.append(start)
        if end:
            clauses.append("sampled_at <= ?")
            params.append(end)
        where = " AND ".join(clauses)
        params.append(limit)
        cursor = await db.execute(
            f"SELECT * FROM interface_ts WHERE {where} ORDER BY sampled_at ASC LIMIT ?",
            tuple(params),
        )
        samples = rows_to_list(await cursor.fetchall())

        # Compute summary
        in_rates = [s["in_rate_bps"] for s in samples if s.get("in_rate_bps") is not None]
        out_rates = [s["out_rate_bps"] for s in samples if s.get("out_rate_bps") is not None]
        utils = [s["utilization_pct"] for s in samples if s.get("utilization_pct") is not None]

        def percentile(vals, pct):
            if not vals:
                return None
            sorted_v = sorted(vals)
            idx = min(int(len(sorted_v) * pct / 100), len(sorted_v) - 1)
            return round(sorted_v[idx], 2)

        summary = {
            "sample_count": len(samples),
            "avg_in_bps": round(sum(in_rates) / len(in_rates), 2) if in_rates else None,
            "avg_out_bps": round(sum(out_rates) / len(out_rates), 2) if out_rates else None,
            "peak_in_bps": round(max(in_rates), 2) if in_rates else None,
            "peak_out_bps": round(max(out_rates), 2) if out_rates else None,
            "p95_in_bps": percentile(in_rates, 95),
            "p95_out_bps": percentile(out_rates, 95),
            "avg_util": round(sum(utils) / len(utils), 2) if utils else None,
            "peak_util": round(max(utils), 2) if utils else None,
            "p95_util": percentile(utils, 95),
        }
        if samples:
            summary["if_name"] = samples[0].get("if_name", "")
            summary["if_speed_mbps"] = samples[0].get("if_speed_mbps", 0)

        return {"summary": summary, "samples": samples}
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Custom OID Profiles
# ═════════════════════════════════════════════════════════════════════════════


async def get_custom_oid_profiles(
    vendor: str | None = None,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        if vendor:
            cursor = await db.execute(
                "SELECT * FROM custom_oid_profiles WHERE vendor = ? ORDER BY name",
                (vendor,),
            )
        else:
            cursor = await db.execute("SELECT * FROM custom_oid_profiles ORDER BY vendor, name")
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_custom_oid_profile(profile_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM custom_oid_profiles WHERE id = ?", (profile_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def create_custom_oid_profile(
    name: str,
    vendor: str = "",
    device_type: str = "",
    description: str = "",
    oids_json: str = "[]",
    is_default: int = 0,
    created_by: str = "",
    host_ids_json: str = "[]",
    group_ids_json: str = "[]",
) -> dict:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO custom_oid_profiles
               (name, vendor, device_type, description, oids_json, is_default, created_by,
                host_ids_json, group_ids_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, vendor, device_type, description, oids_json, is_default, created_by, host_ids_json, group_ids_json),
        )
        await db.commit()
        return await get_custom_oid_profile(cursor.lastrowid) or {}
    finally:
        await db.close()


async def update_custom_oid_profile(profile_id: int, **kwargs) -> dict | None:
    db = await _dbcore.get_db()
    try:
        existing = await get_custom_oid_profile(profile_id)
        if not existing:
            return None
        fields = []
        params: list = []
        for key in (
            "name",
            "vendor",
            "device_type",
            "description",
            "oids_json",
            "is_default",
            "host_ids_json",
            "group_ids_json",
        ):
            if key in kwargs and kwargs[key] is not None:
                fields.append(f"{key} = ?")
                params.append(kwargs[key])
        if not fields:
            return existing
        fields.append("updated_at = datetime('now')")
        sql, sql_params = _safe_dynamic_update("custom_oid_profiles", fields, params, "id = ?", profile_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return await get_custom_oid_profile(profile_id)
    finally:
        await db.close()


async def delete_custom_oid_profile(profile_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM custom_oid_profiles WHERE id = ?", (profile_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


# ── Uploaded MIBs (netcontrol/snmp_mibs.py) ──────────────────────────────────


async def list_snmp_mibs() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id, module, filename, object_count, unresolved, uploaded_by, uploaded_at "
            "FROM snmp_mibs ORDER BY module"
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def save_snmp_mib(
    module: str, filename: str, objects: list[tuple[str, str, str, str, str]], unresolved: str, uploaded_by: str
) -> dict:
    """Store an uploaded MIB module and its resolved objects (``(name, oid,
    kind, syntax, enum_json)``), replacing an earlier upload of the same
    module."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM snmp_mibs WHERE module = ?", (module,))
        cursor = await db.execute(
            """INSERT INTO snmp_mibs (module, filename, object_count, unresolved, uploaded_by)
               VALUES (?, ?, ?, ?, ?)""",
            (module, filename, len(objects), unresolved, uploaded_by),
        )
        mib_id = cursor.lastrowid
        if objects:
            await db.executemany(
                """INSERT INTO snmp_mib_objects (mib_id, name, oid, kind, syntax, enum_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(mib_id, *obj) for obj in objects],
            )
        await db.commit()
        return {
            "id": mib_id,
            "module": module,
            "filename": filename,
            "object_count": len(objects),
            "unresolved": unresolved,
        }
    finally:
        await db.close()


async def delete_snmp_mib(mib_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM snmp_mibs WHERE id = ?", (mib_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_snmp_mib_objects() -> list[dict]:
    """Every object of every uploaded MIB with its module name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT m.module, o.name, o.oid, o.kind, o.syntax, o.enum_json
               FROM snmp_mib_objects o JOIN snmp_mibs m ON m.id = o.mib_id
               ORDER BY m.module, o.name"""
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def search_snmp_mib_objects(text: str, limit: int = 50) -> list[dict]:
    """Objects whose name, module or OID contains ``text`` (case ignored),
    shortest name first; at most ``limit``."""
    params: list = []
    clause = search_clause(("o.name", "m.module", "o.oid"), text, params) or "1 = 1"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT m.module, o.name, o.oid, o.kind, o.syntax, o.enum_json
                FROM snmp_mib_objects o JOIN snmp_mibs m ON m.id = o.mib_id
                WHERE {clause}
                ORDER BY length(o.name), o.name
                LIMIT ?""",  # nosec B608 - clause is built from fixed column names
            (*params, int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── The latest custom OID values per host (netcontrol/custom_oids.py) ─────────


async def replace_custom_oid_values(
    host_id: int, rows: list[tuple[str, str, str, float | None, str | None]], read_at: str | None = None
) -> int:
    """Replace a host's latest custom values with ``rows`` (``(metric,
    row_label, label, number, text)``) read at ``read_at`` (now when not
    given)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM custom_oid_values WHERE host_id = ?", (host_id,))
        if rows:
            await db.executemany(
                """INSERT INTO custom_oid_values (host_id, metric, row_label, label, num_value, text_value, read_at)
                   VALUES (?, ?, ?, ?, ?, ?, COALESCE(CAST(? AS TEXT), CAST(datetime('now') AS TEXT)))""",
                [(host_id, *row, read_at) for row in rows],
            )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


async def get_custom_oid_values(host_id: int) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT metric, row_label, label, num_value, text_value, read_at
               FROM custom_oid_values WHERE host_id = ? ORDER BY metric, row_label""",
            (host_id,),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def prune_custom_oid_values(keep_metrics: list[str]) -> int:
    """Delete the stored latest custom values of every metric not in
    ``keep_metrics``."""
    db = await _dbcore.get_db()
    try:
        if keep_metrics:
            marks = ", ".join("?" for _ in keep_metrics)
            cursor = await db.execute(
                f"DELETE FROM custom_oid_values WHERE metric NOT IN ({marks})",  # nosec B608 - placeholders only
                tuple(keep_metrics),
            )
        else:
            cursor = await db.execute("DELETE FROM custom_oid_values")
        await db.commit()
        return cursor.rowcount
    finally:
        await db.close()


# ── REST pollers (netcontrol/rest_pollers.py) ────────────────────────────────

_REST_POLLER_COLUMNS = (
    "name",
    "enabled",
    "url",
    "auth_header",
    "secret_enc",
    "verify_tls",
    "timeout_seconds",
    "entries_json",
    "host_ids_json",
    "group_ids_json",
    "description",
)


async def list_rest_pollers() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM rest_pollers ORDER BY name, id")
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_rest_poller(poller_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM rest_pollers WHERE id = ?", (poller_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def create_rest_poller(fields: dict, created_by: str = "") -> dict:
    """Store a REST poller of ``fields`` (``_REST_POLLER_COLUMNS``, already
    checked; ``secret_enc`` encrypted)."""
    columns = [c for c in _REST_POLLER_COLUMNS if c in fields]
    marks = ", ".join("?" for _ in columns)
    names = ", ".join(columns)
    sql = f"INSERT INTO rest_pollers ({names}, created_by) VALUES ({marks}, ?) RETURNING id"  # nosec B608 - fixed columns
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, (*[fields[c] for c in columns], created_by))
        row = await cursor.fetchone()
        await db.commit()
    finally:
        await db.close()
    return await get_rest_poller(int(row["id"])) or {}


async def update_rest_poller(poller_id: int, fields: dict) -> dict | None:
    """Change the given ``fields`` of a REST poller; ``None`` when there is none."""
    sets = [f"{c} = ?" for c in _REST_POLLER_COLUMNS if c in fields]
    params = [fields[c] for c in _REST_POLLER_COLUMNS if c in fields]
    db = await _dbcore.get_db()
    try:
        sets.append("updated_at = datetime('now')")
        sql, sql_params = _safe_dynamic_update("rest_pollers", sets, params, "id = ?", poller_id)
        cursor = await db.execute(sql, sql_params)
        await db.commit()
        if cursor.rowcount == 0:
            return None
    finally:
        await db.close()
    return await get_rest_poller(poller_id)


async def delete_rest_poller(poller_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM rest_pollers WHERE id = ?", (poller_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()
