"""Monitoring persistence helpers.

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
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.maintenance_schedule import RECURRENCES, row_active, suppression_matches, window_suppression_rows
from netcontrol.schedule_wake import FIX_MATCH_WAKE

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    _time_compare,
    row_to_dict,
    rows_to_list,
)
from routes.db.alert_changes import mark_closed_since, record_bulk_change
from routes.db.fix_proposals import record_fix_event
from routes.db.inventory import GROUP_SUBTREE_SQL as _GROUP_SUBTREE_SQL, group_ids_condition
from routes.db.latest_rows import latest_row_lateral
from routes.db.like import like_prefix, search_clause as _search_clause
from routes.db.maintenance import list_monitoring_windows
from routes.db.metrics import host_state_history, host_uptime_from_history
from routes.db.monitoring_kinds import KIND_OFF_SQL
from routes.db.monitoring_modes import EFFECTIVE_MODE_SQL, MONITORED_BY_SQL, POLLED_HOST_SQL
from routes.db.scalars import fetch_scalar

# Each host's newest poll as ``p``, joined after ``FROM hosts h`` (probes
# idx_monitoring_polls_host_id, migration 0046).
_LATEST_POLL_JOIN = latest_row_lateral("monitoring_polls", "host_id = h.id", "p")
# The same, keeping the hosts never polled (the Devices tab's every-host list).
_LATEST_POLL_OUTER_JOIN = latest_row_lateral("monitoring_polls", "host_id = h.id", "p", outer=True)
# Each host's newest route snapshot as ``r`` (probes idx_route_snapshots_host_id).
_LATEST_ROUTE_SNAPSHOT_JOIN = latest_row_lateral("route_snapshots", "host_id = h.id", "r")

__all__ = [
    "search_monitoring_alerts",
    "set_alert_created_hook",
    "set_alert_raised_hook",
    "set_alert_resolved_hook",
    "set_alert_grouping_hook",
    "ALERT_SUBJECT_KINDS",
    "SUBJECT_REF_MAX",
    "parse_entity_key",
    "create_monitoring_poll",
    "get_latest_monitoring_polls",
    "get_top_hosts_by_poll_metric",
    "get_top_flapping_interfaces",
    "list_flapping_alerts",
    "get_alert_closed_times",
    "get_host_state_changes",
    "get_interface_state_changes",
    "get_open_alert_message",
    "update_open_alert_text",
    "get_entity_state_changes",
    "get_top_hosts_by_alert_count",
    "count_latest_monitoring_polls",
    "get_monitoring_poll_history",
    "get_host_alert_marks",
    "delete_old_monitoring_polls",
    "get_monitoring_summary",
    "create_monitoring_alert",
    "get_monitoring_alerts",
    "list_unresolved_entity_alerts",
    "count_monitoring_alerts",
    "count_open_alerts_by_rule",
    "get_monitoring_alert",
    "acknowledge_monitoring_alert",
    "ALERT_STATES",
    "ALERT_STATE_FILTERS",
    "ALERT_GROUP_BYS",
    "ALERT_GROUP_NONE",
    "group_monitoring_alerts",
    "list_alert_subjects",
    "MAX_ACK_EXPIRY_MINUTES",
    "MAX_ALERT_NOTE_LENGTH",
    "ACK_EXPIRED_RESOLVED_BY",
    "resolve_alerts_by_operator",
    "count_resolvable_alerts",
    "resolve_matching_alerts",
    "set_alert_owner",
    "add_alert_note",
    "list_alert_notes",
    "expire_alert_acknowledgements",
    "delete_old_monitoring_alerts",
    "record_alert_notification",
    "list_alert_notifications",
    "send_alert_notice",
    "ALERT_SOURCE_SUBJECTS",
    "ALERT_SOURCE_TYPES",
    "resolve_monitoring_alerts",
    "resolve_cleared_vendor_alerts",
    "list_resolved_flapping_to_follow_up",
    "mark_flapping_resolve_followed_up",
    "get_entity_up_or_worse_changes",
    "resolve_alerts_of_metric",
    "resolve_rule_alerts",
    "AUTO_RESOLVED",
    "RULE_REMOVED_RESOLVED_BY",
    "resolve_stale_monitoring_alerts",
    "list_open_monitoring_alert_keys",
    "list_open_alert_causes",
    "list_open_monitoring_alerts_by_metric",
    "set_alert_causes",
    "create_route_snapshot",
    "confirm_route_snapshot",
    "get_route_snapshots",
    "get_latest_route_snapshot",
    "get_latest_route_snapshots_for_hosts",
    "get_route_snapshot_ids_as_of",
    "get_route_snapshots_by_ids",
    "get_latest_route_snapshot_ids_for_hosts",
    "get_latest_route_snapshot_times_for_hosts",
    "delete_old_route_snapshots",
    "create_alert_rule",
    "get_alert_rules",
    "get_alert_rule",
    "alert_rule_scope_hosts",
    "alert_rule_narrowed",
    "update_alert_rule",
    "delete_alert_rule",
    "get_alert_rule_holds",
    "set_alert_rule_hold",
    "clear_alert_rule_holds",
    "create_alert_suppression",
    "get_alert_suppressions",
    "get_active_alert_suppressions",
    "is_alert_suppressed",
    "delete_alert_suppression",
    "delete_expired_suppressions",
    "get_alerts_for_escalation",
    "escalate_alert",
    "bulk_acknowledge_alerts",
    "acknowledge_matching_alerts",
    "get_sla_targets",
    "get_sla_target",
    "create_sla_target",
    "update_sla_target",
    "delete_sla_target",
    "get_sla_summary",
    "count_sla_compliance",
    "get_sla_host_detail",
    "delete_old_sla_metrics",
    "delete_old_availability_transitions",
    "SLA_METRIC_NAMES",
    "get_sla_host_metrics",
    "rollup_sla_metrics",
    "get_sla_target_hosts",
    "record_sla_target_statuses",
    "record_target_statuses",
    "get_sla_compliance",
    "get_sla_compliance_history",
]

# The notification-channel engine registers itself here via
# ``set_alert_created_hook`` at app startup. It is fired by
# ``create_monitoring_alert`` ONLY when a brand-new alert row is inserted (not
# when an existing alert is deduplicated), so a flapping condition does not
# generate a notification storm. Fire-and-forget: exceptions never propagate.
_alert_created_hook = None  # type: ignore[var-annotated]


def set_alert_created_hook(hook) -> None:
    """Register a coroutine fn(alert: dict) -> None called after a NEW
    monitoring alert is created. Pass ``None`` to clear."""
    global _alert_created_hook
    _alert_created_hook = hook


# Called with the event of every NEW alert, notified or not, before its
# grouping and notice (``netcontrol.routes.alert_commands.on_alert_raised``:
# collect the evidence). It must return at once; exceptions never propagate.
_alert_raised_hook = None  # type: ignore[var-annotated]


def set_alert_raised_hook(hook) -> None:
    """Register a coroutine fn(alert: dict) -> None called after a NEW
    monitoring alert is created, notified or not. ``None`` clears it."""
    global _alert_raised_hook
    _alert_raised_hook = hook


# The recovery notice: every resolve by an alert's source
# (``resolve_monitoring_alerts``, ``resolve_stale_monitoring_alerts``, the
# security event resolve) fires it for each open alert it closed, host
# alerts and alerts with a subject alike, after the commit, so the channels
# that heard about the alert hear that it is over. A resolve that is not a
# recovery passes ``notify=False``: a mute, an alert rule removed or
# disabled, an entity gone at its vendor, a certificate tier replaced by a
# worse one. An operator's acknowledgement sends none. Fire-and-forget.
_alert_resolved_hook = None  # type: ignore[var-annotated]

# What an alert can be about besides (or instead of) an inventory host
# (migration 0191): a synthetic probe (ref: its id), a path test (its id)
# and an entry of a vendor alert feed, Meraki included
# (``<provider>:<alert key>``), Plexus itself (``system``: its poll loop
# behind, ``netcontrol.poller_health``; ref: the loop), a service
# (``service``: ref its id; ``netcontrol.routes.services``) and an
# integration entity or finding with no inventory host (``entity``: ref
# ``<provider>:<org_ref>:<entity_type>:<entity_id>`` for a tracked entity,
# ``<check>:<finding key>`` for a Cato check finding). A service alert is
# read by whoever reads the service (``_alert_scope_condition``); every
# other alert with no host by unrestricted callers only.
# ``flow``: a flow alert rule with no exporter host (``subject_ref`` the rule id).
# ``saved_path``: a saved path whose trace changed (``subject_ref`` its id).
# ``endpoint``: a MAC address (``subject_ref``) that appeared, moved or is new.
# ``single_point``: a device, link or circuit that lost its backup
# (``subject_ref`` ``<kind>:<ref>``; ``netcontrol.routes.single_point_watch``).
ALERT_SUBJECT_KINDS: tuple[str, ...] = (
    "probe",
    "path_test",
    "vendor_alert",
    "system",
    "service",
    "entity",
    "flow",
    "saved_path",
    "endpoint",
    "single_point",
    "design_check",
)


# The incident grouping (``netcontrol.incidents.group_new_alert``), registered
# at app startup: called with each NEW alert's event and the down host it is
# behind or about (``root_host_id``, or None), before the alert's own notice.
# It returns None, or ``{"quiet": bool, "notice": dict | None}``: ``notice``
# is the new incident's notice, sent through the alert-created hook, and
# ``quiet`` drops the alert's own notice (it joined an incident whose notice
# went out). Never raises into the caller.
_alert_grouping_hook = None  # type: ignore[var-annotated]


def set_alert_grouping_hook(hook) -> None:
    """Register a coroutine fn(alert: dict, root_host_id: int | None) ->
    dict | None called after a NEW monitoring alert is created (notified or
    not). Pass ``None`` to clear."""
    global _alert_grouping_hook
    _alert_grouping_hook = hook


def set_alert_resolved_hook(hook) -> None:
    """Register a coroutine fn(alert: dict) -> None called after an open
    alert is resolved by its source (the recovery notice). Pass ``None``
    to clear."""
    global _alert_resolved_hook
    _alert_resolved_hook = hook


# ═════════════════════════════════════════════════════════════════════════════
# Monitoring Polls
# ═════════════════════════════════════════════════════════════════════════════


async def create_monitoring_poll(
    host_id: int,
    cpu_percent: float | None = None,
    memory_percent: float | None = None,
    memory_used_mb: float | None = None,
    memory_total_mb: float | None = None,
    uptime_seconds: int | None = None,
    if_up_count: int = 0,
    if_down_count: int = 0,
    if_admin_down: int = 0,
    if_details: str = "[]",
    vpn_tunnels_up: int = 0,
    vpn_tunnels_down: int = 0,
    vpn_details: str = "[]",
    route_count: int = 0,
    route_snapshot: str = "",
    poll_status: str = "ok",
    poll_error: str = "",
    response_time_ms: float | None = None,
    packet_loss_pct: float | None = None,
    icmp_alive: bool | None = None,
    icmp_rtt_ms: float | None = None,
    details_digest: str | None = None,
    polled_at: str | None = None,
) -> int:
    """Store one poll row; returns its id.

    ``polled_at``: the poll's time as stored text (``db_time_text``), for a
    result read earlier than it is stored (a remote poller's buffered
    results); now when not given.

    ``details_digest`` identifies the state the detail blobs (``if_details``,
    ``vpn_details``, ``route_snapshot``) describe. The new row always keeps
    its blobs, so the newest poll of a host has them. When the host's two
    previous rows carry the same digest, the newer of them is in the middle
    of a run of unchanged polls and its blobs are cleared (NULL): every run
    keeps its first and its last row, and a cleared row is read back from a
    later row of its run (``get_monitoring_poll_history``)."""
    db = await _dbcore.get_db()
    try:
        previous: list = []
        if details_digest:
            cursor = await db.execute(
                "SELECT id, details_digest FROM monitoring_polls WHERE host_id = ? ORDER BY id DESC LIMIT 2",
                (host_id,),
            )
            previous = list(await cursor.fetchall())
        cursor = await db.execute(
            """INSERT INTO monitoring_polls
               (host_id, cpu_percent, memory_percent, memory_used_mb, memory_total_mb,
                uptime_seconds, if_up_count, if_down_count, if_admin_down, if_details,
                vpn_tunnels_up, vpn_tunnels_down, vpn_details,
                route_count, route_snapshot, poll_status, poll_error,
                response_time_ms, packet_loss_pct, icmp_alive, icmp_rtt_ms, details_digest, polled_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       COALESCE(CAST(? AS TEXT), datetime('now')))""",
            (
                host_id,
                cpu_percent,
                memory_percent,
                memory_used_mb,
                memory_total_mb,
                uptime_seconds,
                if_up_count,
                if_down_count,
                if_admin_down,
                if_details,
                vpn_tunnels_up,
                vpn_tunnels_down,
                vpn_details,
                route_count,
                route_snapshot,
                poll_status,
                poll_error,
                response_time_ms,
                packet_loss_pct,
                None if icmp_alive is None else int(bool(icmp_alive)),
                icmp_rtt_ms,
                details_digest,
                polled_at,
            ),
        )
        poll_id = cursor.lastrowid
        if len(previous) == 2 and previous[0][1] == details_digest and previous[1][1] == details_digest:
            await db.execute(
                """UPDATE monitoring_polls SET if_details = NULL, vpn_details = NULL, route_snapshot = NULL
                   WHERE id = ? AND details_digest = ?""",
                (previous[0][0], details_digest),
            )
        await db.commit()
        return poll_id
    finally:
        await db.close()


def _poll_detail_digests_to_fill(rows: list[dict]) -> set[str]:
    """Fill the cleared blobs of ``rows`` (newest first) from a row of the
    page with the same digest; return the digests no page row could fill."""
    stored: dict[str, dict] = {}
    for row in rows:
        if row.get("if_details") is not None and row.get("details_digest"):
            stored.setdefault(row["details_digest"], row)
    missing: set[str] = set()
    for row in rows:
        row["details_from_poll_id"] = None
        if row.get("if_details") is not None:
            continue
        source = stored.get(row.get("details_digest") or "")
        if source is None:
            if row.get("details_digest"):
                missing.add(row["details_digest"])
            continue
        _copy_poll_details(row, source)
    return missing


def _copy_poll_details(row: dict, source: dict) -> None:
    row["if_details"] = source["if_details"]
    row["vpn_details"] = source["vpn_details"]
    row["route_snapshot"] = source["route_snapshot"]
    row["details_from_poll_id"] = source["id"]


async def _fill_poll_details(db, host_id: int, rows: list[dict]) -> None:
    """Give each row of a history page whose blobs were cleared (a poll in
    the middle of a run of unchanged ones) the blobs of a row of the same
    run, which hold the same state; ``details_from_poll_id`` names that row
    (``None`` on a row that stores its own)."""
    missing = _poll_detail_digests_to_fill(rows)
    if not missing:
        return
    digests = sorted(missing)
    marks = ", ".join("?" for _ in digests)
    # Every run keeps its newest row, so a stored row with the digest exists.
    cursor = await db.execute(
        f"""SELECT DISTINCT ON (details_digest) id, details_digest, if_details, vpn_details, route_snapshot
            FROM monitoring_polls
            WHERE host_id = ? AND details_digest IN ({marks}) AND if_details IS NOT NULL
            ORDER BY details_digest, id DESC""",
        (host_id, *digests),
    )
    sources = {r["details_digest"]: r for r in rows_to_list(await cursor.fetchall())}
    for row in rows:
        if row.get("if_details") is None and row.get("details_digest") in sources:
            _copy_poll_details(row, sources[row["details_digest"]])


# The latest-poll list's ``down`` filter: the hosts whose latest poll has
# a down interface or a down VPN tunnel (the Devices tab's IF Down and VPN
# Down tiles). Constant SQL; a key outside it is ignored.
POLL_DOWN_SQL: dict[str, str] = {
    "if_down": "p.if_down_count > 0",
    "vpn_down": "p.vpn_tunnels_down > 0",
}


def _latest_polls_where(
    group_id: int | None,
    group_ids: Iterable[int] | None,
    search: str | None,
    monitored_by: str | None = None,
    down: str | None = None,
) -> tuple[str, list]:
    """The WHERE of the latest-poll list and of its count, built once so
    the object scope (``group_ids``), the search, the monitored-by filter
    (``netcontrol.monitoring_mode.MONITORED_BY``) and the ``down`` filter
    (``POLL_DOWN_SQL``) narrow both alike."""
    clauses: list[str] = []
    params: list = []
    if down in POLL_DOWN_SQL:
        clauses.append(POLL_DOWN_SQL[down])
    if monitored_by:
        clauses.append(f"({MONITORED_BY_SQL}) = ?")
        params.append(str(monitored_by))
    if group_id is not None:
        clauses.append("h.group_id = ?")
        params.append(group_id)
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    search_sql = _search_clause(("h.hostname", "h.ip_address"), search, params)
    if search_sql:
        clauses.append(search_sql)
    return (" AND ".join(clauses) or "1=1"), params


def _limit_offset(limit: int | None, offset: int, params: list) -> str:
    """``LIMIT ? OFFSET ?`` for a page (``limit=None``: every row)."""
    sql = ""
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    if offset:
        sql += " OFFSET ?"
        params.append(int(offset))
    return sql


def _poll_membership_join(all_hosts: bool, down: str | None) -> str:
    # Counts and health need no poll columns unless a filter uses them.
    return "" if all_hosts and down not in POLL_DOWN_SQL else _LATEST_POLL_JOIN


async def get_latest_monitoring_polls(
    group_id: int | None = None,
    limit: int | None = 200,
    include_details: bool = False,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    offset: int = 0,
    all_hosts: bool = False,
    monitored_by: str | None = None,
    down: str | None = None,
    health_only: bool = False,
    host_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Return the most recent poll per host, with host info joined, by
    hostname. ``group_ids`` keeps the hosts of those inventory groups
    (object scope); ``search`` keeps the hosts whose hostname or IP address
    contains it (case-insensitive, wildcards literal). ``limit=None`` returns
    every matching host; ``count_latest_monitoring_polls`` counts them.
    ``all_hosts``: every inventory host, a host never polled with its poll
    columns NULL (else only the hosts with a poll); ``monitored_by`` keeps
    the hosts monitored that way (``poll``, ``remote``, ``ping``, ``source``,
    ``off``); ``down`` (``if_down``, ``vpn_down``) keeps the hosts whose
    latest poll has a down interface or VPN tunnel. Each row carries the monitoring mode columns
    (``host_monitoring_mode``, ``group_monitoring_mode``, the source link)
    and ``monitored_by``. For Problems only, ``health_only`` selects just
    the host and group ids in list order; ``host_ids`` restricts the full
    read to the requested page without bypassing any filter."""
    detail_cols = ", p.if_details, p.vpn_details, p.route_snapshot" if include_details else ""
    poll_join = _LATEST_POLL_OUTER_JOIN if all_hosts else _LATEST_POLL_JOIN
    db = await _dbcore.get_db(read_only=True)
    try:
        where, params = _latest_polls_where(group_id, group_ids, search, monitored_by, down)
        host_sql, host_params = group_ids_condition("h.id", host_ids)
        if host_sql:
            where += f" AND {host_sql}"
            params.extend(host_params)
        page_sql = _limit_offset(limit, offset, params)
        if health_only:
            poll_join = _poll_membership_join(all_hosts, down)
            cursor = await db.execute(
                f"SELECT h.id AS host_id, h.group_id FROM hosts h {poll_join}"  # nosec B608 - fixed filters and binds
                f" WHERE {where} ORDER BY h.hostname, h.id{page_sql}",
                tuple(params),
            )
            return rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            f"""SELECT p.id, h.id AS host_id, p.cpu_percent, p.memory_percent,
                       p.memory_used_mb, p.memory_total_mb, p.uptime_seconds,
                       p.if_up_count, p.if_down_count, p.if_admin_down,
                       p.vpn_tunnels_up, p.vpn_tunnels_down, p.route_count,
                       p.poll_status, p.poll_error, p.response_time_ms,
                       p.packet_loss_pct, p.icmp_alive, p.icmp_rtt_ms, p.polled_at
                       {detail_cols},
                       h.hostname, h.ip_address, h.device_type, h.group_id,
                       h.model, h.software_version, h.status AS host_status,
                       h.last_seen, g.name AS group_name,
                       h.poll_interval_seconds AS host_poll_interval_seconds,
                       g.poll_interval_seconds AS group_poll_interval_seconds,
                       h.monitoring_mode AS host_monitoring_mode,
                       g.monitoring_mode AS group_monitoring_mode,
                       {KIND_OFF_SQL} AS kind_off,
                       h.source_provider, h.source_org_ref, h.source_device_id,
                       {MONITORED_BY_SQL} AS monitored_by
                FROM hosts h
                {poll_join}
                LEFT JOIN inventory_groups g ON g.id = h.group_id
                WHERE {where}
                ORDER BY h.hostname, h.id{page_sql}""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_latest_monitoring_polls(
    group_id: int | None = None,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    all_hosts: bool = False,
    monitored_by: str | None = None,
    down: str | None = None,
) -> int:
    """How many hosts ``get_latest_monitoring_polls`` returns with the same
    filters and no limit."""
    where, params = _latest_polls_where(group_id, group_ids, search, monitored_by, down)
    db = await _dbcore.get_db(read_only=True)
    try:
        poll_join = _poll_membership_join(all_hosts, down)
        cursor = await db.execute(
            f"""SELECT COUNT(*) FROM hosts h
                {poll_join}
                WHERE {where}""",
            tuple(params),
        )
        return int(await fetch_scalar(cursor, 0))
    finally:
        await db.close()


async def get_host_alert_marks(host_id: int, start: datetime, end: datetime, limit: int = 500) -> list[dict]:
    """The alerts of one host raised or cleared from ``start`` to ``end``
    (both kept; no zone: UTC), newest raised first: id, metric, severity,
    message, ``created_at`` and ``cleared_at``. The host is filtered in SQL
    before the limit, so a busy fleet never hides this host's alerts.

    An alert that cleared and came back inside the cooldown is one row that
    was reopened (``monitoring_alert_reopens`` keeps each clear and return),
    so it comes back as one entry per spell: each raise paired with the clear
    that ended it, the last one with the row's own ``cleared_at``."""
    made_from, made_args = _time_compare("created_at", ">=", start)
    made_to, made_to_args = _time_compare("created_at", "<=", end)
    cleared_from, cleared_args = _time_compare("cleared_at", ">=", start)
    cleared_to, cleared_to_args = _time_compare("cleared_at", "<=", end)
    in_window = f"(({made_from} AND {made_to}) OR (cleared_at IS NOT NULL AND {cleared_from} AND {cleared_to}))"
    window_args = (*made_args, *made_to_args, *cleared_args, *cleared_to_args)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT id, metric, severity, message, created_at, cleared_at FROM (
                 SELECT a.id, a.metric, a.severity, a.message, r.cleared_at,
                        COALESCE(LAG(r.reopened_at) OVER (PARTITION BY r.alert_id ORDER BY r.id),
                                 a.created_at) AS created_at
                 FROM monitoring_alerts a
                 JOIN monitoring_alert_reopens r ON r.alert_id = a.id
                 WHERE a.host_id = ?
                 UNION ALL
                 SELECT a.id, a.metric, a.severity, a.message, a.cleared_at,
                        (SELECT r.reopened_at FROM monitoring_alert_reopens r
                         WHERE r.alert_id = a.id ORDER BY r.id DESC LIMIT 1) AS created_at
                 FROM monitoring_alerts a
                 WHERE a.host_id = ?
                   AND EXISTS (SELECT 1 FROM monitoring_alert_reopens r WHERE r.alert_id = a.id)
                 UNION ALL
                 SELECT a.id, a.metric, a.severity, a.message, a.cleared_at, a.created_at
                 FROM monitoring_alerts a
                 WHERE a.host_id = ?
                   AND NOT EXISTS (SELECT 1 FROM monitoring_alert_reopens r WHERE r.alert_id = a.id)
                   AND {in_window.replace("created_at", "a.created_at").replace("cleared_at", "a.cleared_at")}
               ) spells
               WHERE {in_window}
               ORDER BY created_at DESC
               LIMIT ?""",  # nosec B608 - fragments come from _time_compare on trusted column names
            (host_id, host_id, host_id, *window_args, *window_args, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


TOP_POLL_METRICS = {"loss": "packet_loss_pct", "response_time": "response_time_ms"}


async def get_top_hosts_by_poll_metric(
    metric: str,
    start: str,
    limit: int = 10,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The hosts with the highest average ``loss`` (percent of packets lost)
    or ``response_time`` (milliseconds) over the polls stored from ``start``
    (a stored UTC time) until now. Only polls that measured the value count
    (a poll with no value is skipped, not read as 0); a host with none is
    left out, and so is a ``loss`` average of 0. Ties by host id.
    ``group_ids`` keeps the hosts of those inventory groups (object scope).

    Each row: ``host_id``, ``hostname``, ``ip_address``, ``value`` (average),
    ``peak_value`` and ``sample_count`` (the polls that measured it)."""
    column = TOP_POLL_METRICS[metric]
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    having = " HAVING AVG(p.packet_loss_pct) > 0" if metric == "loss" else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT p.host_id,
                      MAX(h.hostname) AS hostname,
                      MAX(h.ip_address) AS ip_address,
                      AVG(p.{column}) AS value,
                      MAX(p.{column}) AS peak_value,
                      COUNT(p.{column}) AS sample_count
               FROM monitoring_polls p
               JOIN hosts h ON h.id = p.host_id
               WHERE p.polled_at >= ?
                 AND p.{column} IS NOT NULL{scope_where}
               GROUP BY p.host_id{having}
               ORDER BY value DESC, p.host_id
               LIMIT ?""",  # nosec B608 - column from a fixed map, placeholders only
            (start, *scope_params, int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_top_flapping_interfaces(
    start: str,
    limit: int = 10,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The interfaces that changed between up and down most often from
    ``start`` (a stored UTC time) until now, from the recorded interface
    transitions. The first sighting of an interface (from ``unknown``) is not
    a change, nor is shutting it down or enabling it (``admin_down``); an interface with no change is left out. Most changes first,
    then the latest change, then host and interface index. ``group_ids`` keeps
    the hosts of those inventory groups (object scope).

    Each row: ``host_id``, ``hostname``, ``if_index`` (int, or None when the
    stored id is not a number), ``if_name`` (named by a sample in the window,
    else the newest known name, '' when none ever named it), ``flap_count`` and ``last_change_at``."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.host_id,
                      MAX(h.hostname) AS hostname,
                      a.entity_id AS entity_id,
                      COUNT(*) AS flap_count,
                      MAX(a.transition_at) AS last_change_at
               FROM availability_transitions a
               JOIN hosts h ON h.id = a.host_id
               WHERE a.entity_type = 'interface'
                 AND a.old_state NOT IN ('unknown', 'admin_down')
                 AND a.new_state <> 'admin_down'
                 AND a.transition_at >= ?{scope_where}
               GROUP BY a.host_id, a.entity_id
               ORDER BY flap_count DESC, last_change_at DESC, a.host_id, a.entity_id
               LIMIT ?""",  # nosec B608 - scope fragment from group_ids_condition, placeholders only
            (start, *scope_params, int(limit)),
        )
        rows = rows_to_list(await cursor.fetchall())
        names: dict[tuple[int, int], str] = {}
        host_ids = sorted({int(r["host_id"]) for r in rows})
        if host_ids:
            marks = ",".join("?" for _ in host_ids)
            cursor = await db.execute(
                f"""SELECT host_id, if_index, MAX(if_name) AS if_name
                   FROM interface_ts
                   WHERE sampled_at >= ? AND if_name <> '' AND host_id IN ({marks})
                   GROUP BY host_id, if_index""",  # nosec B608 - one placeholder per host id
                (start, *host_ids),
            )
            for r in rows_to_list(await cursor.fetchall()):
                names[(int(r["host_id"]), int(r["if_index"]))] = r["if_name"]
        # An interface with no named sample in the window keeps its newest known name.
        for r in rows:
            entity_id = str(r["entity_id"] or "")
            key = (int(r["host_id"]), int(entity_id)) if entity_id.isdigit() else None
            if key is None or key in names:
                continue
            cursor = await db.execute(
                """SELECT if_name FROM interface_ts
                   WHERE host_id = ? AND if_index = ? AND if_name <> ''
                   ORDER BY sampled_at DESC LIMIT 1""",
                key,
            )
            found = await cursor.fetchone()
            if found:
                names[key] = rows_to_list([found])[0]["if_name"]
    finally:
        await db.close()
    result = []
    for r in rows:
        entity_id = str(r.pop("entity_id") or "")
        if_index = int(entity_id) if entity_id.isdigit() else None
        r["if_index"] = if_index
        r["if_name"] = names.get((int(r["host_id"]), if_index), "") if if_index is not None else ""
        result.append(r)
    return result


async def get_top_hosts_by_alert_count(
    start: str,
    limit: int = 10,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The hosts with the most alerts raised from ``start`` (a stored UTC
    time) until now: every alert created in the window counts once, whatever
    its state, and an alert of no host (a probe, a path test) is not counted.
    Most alerts first, then most open, then host id. ``group_ids`` keeps the
    hosts of those inventory groups (object scope).

    Each row: ``host_id``, ``hostname``, ``ip_address``, ``alert_count``,
    ``open_count`` (not yet acknowledged or resolved) and ``critical_count``."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    scope_where = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT m.host_id,
                      MAX(h.hostname) AS hostname,
                      MAX(h.ip_address) AS ip_address,
                      COUNT(*) AS alert_count,
                      SUM(CASE WHEN m.state = 'open' THEN 1 ELSE 0 END) AS open_count,
                      SUM(CASE WHEN m.severity = 'critical' THEN 1 ELSE 0 END) AS critical_count
               FROM monitoring_alerts m
               JOIN hosts h ON h.id = m.host_id
               WHERE m.created_at >= ?{scope_where}
               GROUP BY m.host_id
               ORDER BY alert_count DESC, open_count DESC, m.host_id
               LIMIT ?""",  # nosec B608 - scope fragment from group_ids_condition, placeholders only
            (start, *scope_params, int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_monitoring_poll_history(
    host_id: int,
    limit: int = 100,
    include_details: bool = False,
) -> list[dict]:
    """Poll history for a host, newest first. The large per-poll blobs
    (if_details, vpn_details, route_snapshot) are only selected when
    include_details is set — history tables just need the lean columns.

    A poll in the middle of a run of unchanged polls does not store its
    blobs; with include_details it gets those of a row of its run (same
    interface states, VPN details and route snapshot; the interface counters
    in ``if_details`` are that row's) and ``details_from_poll_id`` names the
    row. Per-poll interface counters and rates are in ``interface_ts``."""
    detail_cols = ", p.if_details, p.vpn_details, p.route_snapshot, p.details_digest" if include_details else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT p.id, p.host_id, p.cpu_percent, p.memory_percent,
                       p.memory_used_mb, p.memory_total_mb, p.uptime_seconds,
                       p.if_up_count, p.if_down_count, p.if_admin_down,
                       p.vpn_tunnels_up, p.vpn_tunnels_down, p.route_count,
                       p.poll_status, p.poll_error, p.response_time_ms,
                       p.packet_loss_pct, p.icmp_alive, p.icmp_rtt_ms, p.polled_at
                       {detail_cols},
                       h.hostname, h.ip_address, h.device_type, h.vrf_name
               FROM monitoring_polls p
               JOIN hosts h ON h.id = p.host_id
               WHERE p.host_id = ?
               ORDER BY p.polled_at DESC
               LIMIT ?""",
            (host_id, limit),
        )
        if include_details:
            rows = rows_to_list(await cursor.fetchall())
            await _fill_poll_details(db, host_id, rows)
            for row in rows:
                row.pop("details_digest", None)
            return rows
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_old_monitoring_polls(retention_days: int) -> int:
    return await _dbcore.chunked_delete(
        "monitoring_polls",
        "polled_at < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )


async def get_monitoring_summary(group_id: int | None = None, *, group_ids: Iterable[int] | None = None) -> dict:
    """Fleet health totals; ``group_ids`` counts only the hosts of those
    inventory groups (object scope). Only the hosts polled now (monitoring
    mode ``full`` or ``ping``) count: the last poll of a host since set to
    ``source`` or ``off`` is not its state. ``off_hosts`` is how many hosts are
    in mode ``off``, the ones ``monitored_by=off`` lists."""
    db = await _dbcore.get_db(read_only=True)
    try:
        group_filter = ""
        params: list = []
        if group_id is not None:
            group_filter = "AND h.group_id = ?"
            params.append(group_id)
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            group_filter += f" AND {scope_sql}"
            params.extend(scope_params)

        # One pass gives every figure but the alert count: one latest poll
        # per polled host (so the row count is the monitored hosts), and the
        # newest polled_at of those hosts' polls on every row.
        cursor = await db.execute(
            f"""SELECT p.id, p.host_id, p.cpu_percent, p.memory_percent,
                       p.memory_used_mb, p.memory_total_mb, p.uptime_seconds,
                       p.if_up_count, p.if_down_count, p.if_admin_down,
                       p.vpn_tunnels_up, p.vpn_tunnels_down, p.route_count,
                       p.poll_status, p.poll_error, p.response_time_ms,
                       p.packet_loss_pct, p.icmp_alive, p.icmp_rtt_ms, p.polled_at,
                       MAX((SELECT MAX(m.polled_at) FROM monitoring_polls m WHERE m.host_id = h.id))
                           OVER () AS last_poll_at
                FROM hosts h
                {_LATEST_POLL_JOIN}
                WHERE {POLLED_HOST_SQL} {group_filter}""",
            tuple(params),
        )
        latest_polls = rows_to_list(await cursor.fetchall())
        monitored_hosts = len(latest_polls)
        last_poll_at = latest_polls[0]["last_poll_at"] if latest_polls else None

        total_cpu = 0.0
        cpu_count = 0
        total_mem = 0.0
        mem_count = 0
        total_if_up = 0
        total_if_down = 0
        total_vpn_up = 0
        total_vpn_down = 0
        total_routes = 0
        error_hosts = 0
        high_cpu_hosts = 0
        high_mem_hosts = 0

        for p in latest_polls:
            if p.get("cpu_percent") is not None:
                total_cpu += p["cpu_percent"]
                cpu_count += 1
                if p["cpu_percent"] >= 80:
                    high_cpu_hosts += 1
            if p.get("memory_percent") is not None:
                total_mem += p["memory_percent"]
                mem_count += 1
                if p["memory_percent"] >= 80:
                    high_mem_hosts += 1
            total_if_up += p.get("if_up_count", 0)
            total_if_down += p.get("if_down_count", 0)
            total_vpn_up += p.get("vpn_tunnels_up", 0)
            total_vpn_down += p.get("vpn_tunnels_down", 0)
            total_routes += p.get("route_count", 0)
            if p.get("poll_status") == "error":
                error_hosts += 1

        a_params = list(params)
        cursor = await db.execute(
            f"""SELECT COUNT(*) FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE a.acknowledged = 0 {group_filter}""",
            tuple(a_params),
        )
        open_alerts = await fetch_scalar(cursor, 0)

        cursor = await db.execute(
            f"SELECT COUNT(*) FROM hosts h WHERE {EFFECTIVE_MODE_SQL} = 'off' {group_filter}",  # noqa: S608 - fixed fragments
            tuple(params),
        )
        off_hosts = await fetch_scalar(cursor, 0)

        return {
            "monitored_hosts": monitored_hosts,
            "off_hosts": off_hosts,
            "avg_cpu": round(total_cpu / cpu_count, 1) if cpu_count else None,
            "avg_memory": round(total_mem / mem_count, 1) if mem_count else None,
            "high_cpu_hosts": high_cpu_hosts,
            "high_mem_hosts": high_mem_hosts,
            "interfaces_up": total_if_up,
            "interfaces_down": total_if_down,
            "vpn_tunnels_up": total_vpn_up,
            "vpn_tunnels_down": total_vpn_down,
            "total_routes": total_routes,
            "error_hosts": error_hosts,
            "open_alerts": open_alerts,
            "last_poll_at": last_poll_at,
        }
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Monitoring Alerts
# ═════════════════════════════════════════════════════════════════════════════


# The acknowledged_by of an alert its source closed (``resolve_monitoring_alerts``
# and ``resolve_stale_monitoring_alerts`` callers use it, with or without a
# reason in brackets), as opposed to an operator's acknowledgement.
AUTO_RESOLVED = "auto-resolved"
# Of the alerts of an alert rule that was disabled, deleted or scoped elsewhere.
RULE_REMOVED_RESOLVED_BY = f"{AUTO_RESOLVED} (rule removed)"
# Of an acknowledged alert whose acknowledgement ran out while another alert
# of its key was open (``expire_alert_acknowledgements``).
ACK_EXPIRED_RESOLVED_BY = f"{AUTO_RESOLVED} (acknowledgement expired)"


async def _continue_closed_alert(
    db,
    dedup_key: str,
    value: float | None,
    poll_id: int | None,
    message: str,
    cooldown_minutes: int,
    hold_acknowledged: bool,
    condition_json: str | None,
) -> tuple[int, bool] | None:
    """The id of the newest closed alert of ``dedup_key`` that a new
    occurrence continues (``create_monitoring_alert``), after counting the
    occurrence on it, and whether it reopened; None to open a new alert."""
    cursor = await db.execute(
        """SELECT id, acknowledged_by, auto_clear, cleared_at,
                  CASE WHEN cleared_at >= datetime('now', '-' || ? || ' minutes') THEN 1 ELSE 0 END AS recent
           FROM monitoring_alerts
           WHERE dedup_key = ? AND acknowledged = 1
           ORDER BY id DESC LIMIT 1""",
        (str(max(0, int(cooldown_minutes))), dedup_key),
    )
    row = row_to_dict(await cursor.fetchone())
    if not row:
        return None
    alert_id = int(row["id"])
    auto_resolved = str(row.get("acknowledged_by") or "").startswith(AUTO_RESOLVED)
    if hold_acknowledged and row.get("auto_clear") and row.get("cleared_at") is None and not auto_resolved:
        # Acknowledged by an operator and still going on: it stays acknowledged.
        await db.execute(
            """UPDATE monitoring_alerts
               SET occurrence_count = occurrence_count + 1, last_seen_at = datetime('now'),
                   value = ?, poll_id = ?, message = ?
               WHERE id = ?""",
            (value, poll_id, message, alert_id),
        )
        return alert_id, False
    if cooldown_minutes > 0 and auto_resolved and row.get("cleared_at") is not None and row.get("recent"):
        # Cleared moments ago: the same alert again, not a new one. Its
        # clear and this return are kept so the chart still shows the gap.
        # Only this real return starts a new occurrence. An acknowledgement
        # invalidates approvals but its expiry does not erase a failed fix.
        reopened = await db.execute(
            """UPDATE monitoring_alerts
               SET acknowledged = 0, acknowledged_by = '', acknowledged_at = NULL, cleared_at = NULL,
                   state = 'open', ack_expires_at = NULL, resolved_at = NULL, resolved_by = '',
                   occurrence_count = occurrence_count + 1, last_seen_at = datetime('now'),
                   value = ?, poll_id = ?, message = ?, auto_clear = ?,
                   fix_occurrence_start = fix_generation, fix_condition_json = ?
               WHERE id = ? AND acknowledged = 1 AND cleared_at = ?""",
            (value, poll_id, message, 1 if hold_acknowledged else int(row.get("auto_clear") or 0),
             condition_json, alert_id, row["cleared_at"]),
        )
        if not reopened.rowcount:
            return None  # concurrent reopen: the unique insert retries as a bump
        await db.execute(
            """INSERT INTO monitoring_alert_reopens (alert_id, cleared_at, reopened_at)
               VALUES (?, ?, datetime('now'))""",
            (alert_id, row["cleared_at"]),
        )
        return alert_id, True
    return None


async def _bump_or_continue_alert(
    db,
    dedup_key: str,
    value: float | None,
    poll_id: int | None,
    message: str,
    cooldown_minutes: int,
    hold_acknowledged: bool,
    cause_json: str | None,
    condition_json: str | None,
) -> tuple[int, bool] | None:
    """The id of the alert a new occurrence of ``dedup_key`` counts on (the
    open one, else a closed one it continues, ``_continue_closed_alert``),
    after counting it there, and whether it reopened; None to open a new alert. Not committed."""
    cursor = await db.execute(
        """SELECT id FROM monitoring_alerts
           WHERE dedup_key = ? AND acknowledged = 0
           ORDER BY id DESC LIMIT 1""",
        (dedup_key,),
    )
    existing = row_to_dict(await cursor.fetchone())
    if existing:
        eid = int(existing["id"])
        # Counted in the UPDATE, not read then written: two occurrences at
        # once both count.
        await db.execute(
            """UPDATE monitoring_alerts
               SET occurrence_count = occurrence_count + 1, last_seen_at = datetime('now'),
                   value = ?, poll_id = ?, message = ?
               WHERE id = ?""",
            (value, poll_id, message, eid),
        )
        if cause_json:  # none this time: the one already kept stays
            await db.execute("UPDATE monitoring_alerts SET outage_cause = ? WHERE id = ?", (cause_json, eid))
        if hold_acknowledged:
            await db.execute("UPDATE monitoring_alerts SET auto_clear = 1 WHERE id = ? AND auto_clear = 0", (eid,))
        return eid, False
    if hold_acknowledged or cooldown_minutes > 0:
        return await _continue_closed_alert(
            db, dedup_key, value, poll_id, message, cooldown_minutes, hold_acknowledged, condition_json
        )
    return None


async def create_monitoring_alert(
    host_id: int | None,
    poll_id: int | None,
    alert_type: str,
    metric: str,
    message: str,
    severity: str = "warning",
    value: float | None = None,
    threshold: float | None = None,
    rule_id: int | None = None,
    dedup_key: str = "",
    channel_ids: str = "",
    hostname: str = "",
    *,
    notify: bool = True,
    cooldown_minutes: int = 0,
    hold_acknowledged: bool = False,
    subject_kind: str = "",
    subject_ref: str = "",
    subject_name: str = "",
    root_host_id: int | None = None,
    own_notice: bool = False,
    outage_cause: dict | None = None,
    poll_condition: dict | None = None,
) -> int:
    """Create or deduplicate a monitoring alert.

    ``poll_condition``: the condition evaluated by the raising poll, saved
    on insert or cooldown reopen and kept across repeats of that occurrence.

    ``outage_cause``: the likely cause of the outage the alert is about
    (``netcontrol.alert_outage_cause``), kept with it (also when it counts on
    an open alert) and included in its notice.

    ``root_host_id``: the down host the alert is behind or about (the root
    cause of a host down, ``netcontrol.host_reachability``), for its
    incident (``set_alert_grouping_hook``); None: none known.
    ``own_notice``: joining an incident does not drop this alert's notice
    (the down alert that follows flapping); a new incident's notice still
    stands for it.

    ``subject_kind`` (one of ``ALERT_SUBJECT_KINDS``), ``subject_ref`` and
    ``subject_name``: what the alert is about when that is not (only) an
    inventory host. ``host_id`` may be None only with a subject (a probe or
    path test with no host, a vendor feed entry no host matched); such an
    alert is listed and read like any other, by unrestricted callers only
    (the object scope of its subject). The notification names the subject
    when there is no ``hostname``.

    If an unacknowledged alert with the same dedup_key exists, bump its
    occurrence_count and update last_seen_at instead of creating a new one.
    Without a dedup_key the key is ``<host_id>:<metric>:<alert_type>`` (with no
    host ``<subject_kind>:<subject_ref>:<metric>:<alert_type>``). A key has at
    most one open alert (a unique index): concurrent creates of one key give
    one row and one notice. Returns the alert ID (existing or new).

    ``channel_ids`` (the owning rule's notification-channel assignment, if any)
    and ``hostname`` are not persisted on the alert row; they are forwarded to
    the alert-created hook so the notification engine can route the alert. The
    hook fires ONLY on a genuinely new insert, never on a dedup bump, and not
    at all with ``notify=False`` (an alert that only records a state, such as
    a host unreachable behind another that is down).

    For a source that resolves its alerts when the condition clears (the
    poll), when no alert of the key is open:

    - ``hold_acknowledged``: the newest alert of the key, acknowledged by an
      operator (not ``auto-resolved...``) and not cleared since, is the same
      occurrence still going on. It counts on that alert, which stays
      acknowledged; no new alert, no notification. The alert is marked
      ``auto_clear``: an acknowledgement holds it until the source resolves it.
    - ``cooldown_minutes`` > 0: the newest alert of the key, auto-resolved
      less than that long ago, is opened again (its count goes up); no
      notification.

    Otherwise a new alert is opened and notified as before. A caller that
    passes neither behaves exactly as before.
    """
    if subject_kind and subject_kind not in ALERT_SUBJECT_KINDS:
        raise ValueError(f"unknown alert subject kind {subject_kind!r}")
    if host_id is None and not subject_kind:
        raise ValueError("an alert needs a host or a subject")
    subject_name = str(subject_name or "")[:200]
    cause_json = json.dumps(outage_cause) if outage_cause else None
    condition_json = json.dumps(poll_condition) if poll_condition else None
    if not dedup_key:
        dedup_key = (
            f"{host_id}:{metric}:{alert_type}"
            if host_id is not None
            else f"{subject_kind}:{subject_ref}:{metric}:{alert_type}"
        )
    db = await _dbcore.get_db()
    try:
        # One open alert per key: ``idx_monitoring_alerts_open_dedup`` is
        # unique (migration 0195). A process or coroutine that loses the race
        # to open the key gets a unique violation (its INSERT, or its reopen
        # of a closed alert, waits for the winner's commit); it rolls back and
        # counts on the alert the winner opened, without a notice.
        attempt = 0
        while True:
            attempt += 1
            try:
                found = await _bump_or_continue_alert(
                    db, dedup_key, value, poll_id, message, cooldown_minutes, hold_acknowledged, cause_json, condition_json
                )
                if found is not None:
                    existing_id, reopened = found
                    if not reopened and poll_condition and "members" in poll_condition:
                        # A host count can cover different ports/peers on
                        # repeats. Preserve the whole occurrence, including
                        # held repeats, without changing its original rule.
                        cursor = await db.execute(
                            "SELECT fix_condition_json FROM monitoring_alerts WHERE id = ? FOR UPDATE", (existing_id,),
                        )
                        original = json.loads((await cursor.fetchone())["fix_condition_json"] or "{}")
                        if "members" in original:
                            members = original["members"]
                            incoming = poll_condition["members"]
                            if members is not None and incoming is not None:
                                incoming = [list(m) for m in sorted({tuple(m) for m in members + incoming})]
                            else:
                                incoming = None
                            if members != incoming:
                                original["members"] = incoming
                                await db.execute(
                                    "UPDATE monitoring_alerts SET fix_condition_json = ? WHERE id = ?",
                                    (json.dumps(original), existing_id),
                                )
                    recorded = reopened and await record_fix_event(db, alert_id=existing_id, raised_severity=severity)
                    await db.commit()
                    if recorded:
                        FIX_MATCH_WAKE.wake()
                    return existing_id
                cursor = await db.execute(
                    """INSERT INTO monitoring_alerts
                       (host_id, poll_id, rule_id, alert_type, metric, message,
                        severity, original_severity, value, threshold,
                        dedup_key, occurrence_count, last_seen_at, created_at, auto_clear,
                        subject_kind, subject_ref, subject_name, outage_cause, fix_condition_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, datetime('now'), datetime('now'), ?, ?, ?, ?, ?, ?)
                       RETURNING id, fix_generation""",
                    (
                        host_id,
                        poll_id,
                        rule_id,
                        alert_type,
                        metric,
                        message,
                        severity,
                        severity,
                        value,
                        threshold,
                        dedup_key,
                        1 if hold_acknowledged else 0,
                        subject_kind,
                        str(subject_ref or ""),
                        subject_name,
                        cause_json,
                        condition_json,
                    ),
                )
                new_id, generation = await cursor.fetchone()
                recorded = host_id is not None and await record_fix_event(
                    db, alert_id=new_id, raised_severity=severity
                )
                await db.commit()
                if recorded:
                    FIX_MATCH_WAKE.wake()
                break
            except Exception as exc:
                if attempt >= 3 or not _is_unique_violation(exc):
                    raise
                await db.rollback()
    finally:
        await db.close()

    # Fan the new alert out to notification channels (best-effort). Done after
    # the row is committed and the connection closed so a slow/wedged channel
    # cannot hold a DB handle. Only fires for genuinely new alerts. The
    # incident grouping runs first: a new incident sends its own notice, and
    # an alert that joins one whose notice went out sends none.
    if (
        (notify and _alert_created_hook is not None)
        or _alert_grouping_hook is not None
        or _alert_raised_hook is not None
    ):
        alert_event = {
            "alert_id": new_id,
            "host_id": host_id,
            "hostname": hostname or subject_name,
            "subject_kind": subject_kind,
            "subject_ref": str(subject_ref or ""),
            "subject_name": subject_name,
            "poll_id": poll_id,
            "rule_id": rule_id,
            "alert_type": alert_type,
            "metric": metric,
            "message": message,
            "severity": severity,
            "value": value,
            "threshold": threshold,
            "dedup_key": dedup_key,
            "channel_ids": channel_ids,
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **({"outage_cause": outage_cause} if outage_cause else {}),
        }
        if _alert_raised_hook is not None:
            try:
                # Pin automatic diagnoses to the insert, before any post-commit wait.
                await _alert_raised_hook({**alert_event, "fix_generation": generation})
            except Exception as exc:  # noqa: BLE001 - evidence must never break alert ingestion
                _LOGGER.warning("Alert raised hook failed for alert %s: %s", new_id, type(exc).__name__)
        grouped = None
        if _alert_grouping_hook is not None:
            try:
                grouped = await _alert_grouping_hook(dict(alert_event), root_host_id)
            except Exception as exc:  # noqa: BLE001 - grouping must never break alert ingestion
                _LOGGER.warning("Incident grouping failed for alert %s: %s", new_id, type(exc).__name__)
        if grouped and grouped.get("notice"):
            await _fire_notice(int(new_id), grouped["notice"])
        quiet = bool(grouped and grouped.get("quiet") and (grouped.get("notice") or not own_notice))
        if not notify or _alert_created_hook is None or quiet:
            return new_id
        try:
            await _alert_created_hook(alert_event)
        except Exception as exc:
            # Notification delivery must never break alert ingestion.
            _LOGGER.warning(
                "Notification delivery failed for alert %s (rule %s, host %s): %s",
                new_id,
                rule_id,
                host_id,
                exc,
            )
    return new_id


# An alert an operator acknowledged whose condition is still there: its
# source resolves it (sets cleared_at) when the condition clears.
_STILL_ACTIVE_SQL = (
    "CASE WHEN a.acknowledged = 1 AND a.auto_clear = 1 AND a.cleared_at IS NULL THEN 1 ELSE 0 END AS still_active"
)


def _alert_second_text(moment: datetime, *, after: bool = False) -> str:
    """The whole UTC second ``moment`` falls in (``after``: the next one), as
    text that sorts against the stored alert times."""
    utc = moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)
    utc = utc.replace(microsecond=0)
    return _sla_ts(utc + timedelta(seconds=1) if after else utc)


# The Source filter keys of the alerts about a probe, a path test, a saved path or an endpoint
# (``subject_kind``); ``device`` keeps the alerts raised on a device itself,
# any other key the alerts whose metric starts with it (an integration).
ALERT_SOURCE_SUBJECTS: dict[str, str] = {
    "probe": "probe",
    "path_test": "path_test",
    "saved_path": "saved_path",
    "endpoint": "endpoint",
}
# The Source filter keys of the alerts a Cato check raised (their alert type).
ALERT_SOURCE_TYPES: dict[str, str] = {"cato-egress": "cato_egress", "cato-shared-hosts": "cato_shared_host"}
_INTEGRATION_SOURCES: tuple[str, ...] = ("meraki", "cato", "aws", "azure", "cisco_sdwan", "cisco_aci", "topology")

# A service alert's service (``subject_ref`` is its id) is readable when it
# has a member and every member is placed on a host of the given groups: a
# host or interface member on its host, a probe member on its probe's host
# (``netcontrol.routes.services.service_readable``). ``{members}`` is the
# group condition on ``mh.group_id``.
_SERVICE_ALERT_READABLE_SQL = (
    "(a.host_id IS NULL AND a.subject_kind = 'service'"
    " AND EXISTS (SELECT 1 FROM service_members sm WHERE CAST(sm.service_id AS TEXT) = a.subject_ref)"
    " AND NOT EXISTS (SELECT 1 FROM service_members sm"
    " LEFT JOIN synthetic_probes sp ON sp.id = sm.probe_id"
    " LEFT JOIN hosts mh ON mh.id = CASE WHEN sm.member_type = 'probe' THEN sp.host_id ELSE sm.host_id END"
    " WHERE CAST(sm.service_id AS TEXT) = a.subject_ref"
    " AND (mh.group_id IS NULL OR NOT ({members}))))"
)


def _alert_scope_condition(group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """The object scope of an alert row ``a`` (its host ``h`` joined): the
    alerts of hosts in ``group_ids``, and the alerts of a service whose
    every member is placed on such a host. ``None``: no condition. Any
    other alert with no host is kept out."""
    if group_ids is None:
        return "", ()
    ids = tuple(sorted({int(g) for g in group_ids}))
    host_sql, host_params = group_ids_condition("h.group_id", ids)
    member_sql, member_params = group_ids_condition("mh.group_id", ids)
    service_sql = _SERVICE_ALERT_READABLE_SQL.format(members=member_sql)
    return f"({host_sql} OR {service_sql})", (*host_params, *member_params)


# The subject kinds an alert names by ``subject_ref`` alone (the probe,
# path test or service id, ``<provider>:<alert key>`` of a feed entry).
_EXACT_SUBJECT_KINDS: frozenset[str] = frozenset(k for k in ALERT_SUBJECT_KINDS if k != "entity")
# The most characters of a subject ref the alert list filters by.
SUBJECT_REF_MAX = 500


def parse_entity_key(key: str) -> tuple[str, int, str, str] | None:
    """``<provider>:<org_ref>:<entity_type>:<entity_id>`` (the key an
    integration entity's detail view opens by) as its four parts, else
    None. The entity id may hold colons (``d:<serial>``)."""
    parts = str(key or "").split(":", 3)
    if len(parts) != 4 or not all(parts):
        return None
    provider, org_ref, entity_type, entity_id = parts
    try:
        org = int(org_ref)
    except ValueError:
        return None
    return provider, org, entity_type, entity_id


def _entity_alerts_condition(key: str, params: list) -> str:
    """The alerts about one integration entity (``key``, see
    ``parse_entity_key``): its state, failover and expiry alerts (dedup key
    ``topo:<key>`` and the keys under it), the alerts whose subject is the
    entity (its SLA alerts), and the vendor feed alerts about it: a feed
    entry the provider names by the entity (``vendor_alerts``) and a Meraki
    alert of the Meraki device (``meraki_alerts``, entity ``d:<serial>``).
    An unparsable key matches nothing."""
    parsed = parse_entity_key(key)
    if parsed is None:
        return "1=0"
    provider, org_ref, entity_type, entity_id = parsed
    topo = f"topo:{key}"
    parts = [
        "a.dedup_key = ?",
        "a.dedup_key LIKE ? ESCAPE '\\'",
        "(a.subject_kind = 'entity' AND a.subject_ref = ?)",
        "(a.subject_kind = 'vendor_alert' AND a.subject_ref IN (SELECT v.provider || ':' || v.alert_key"
        " FROM vendor_alerts v WHERE v.provider = ? AND v.org_ref = ? AND v.entity_type = ? AND v.entity_id = ?))",
    ]
    params.extend([topo, like_prefix(f"{topo}:"), key, provider, org_ref, entity_type, entity_id])
    if provider == "meraki" and entity_type == "device" and entity_id.startswith("d:") and len(entity_id) > 2:
        parts.append(
            "(a.subject_kind = 'vendor_alert' AND a.subject_ref IN (SELECT 'meraki:' || m.alert_key"
            " FROM meraki_alerts m WHERE m.org_ref = ? AND m.device_serial = ?))"
        )
        params.extend([org_ref, entity_id[2:]])
    return "(" + " OR ".join(parts) + ")"


# What the alert list can be grouped by.
ALERT_GROUP_BYS: tuple[str, ...] = ("type", "source", "site", "device_type", "device")
# The key of the alerts that have no site, device type or device.
ALERT_GROUP_NONE = "none"


# The alert subjects that are about something an integration collects, with
# the site and type the integration reports for it: a tracked entity, and a
# vendor feed alert (its tracked entity's site, else the feed's own).
_COLLECTED_SUBJECTS_SQL = (
    "SELECT 'entity' AS kind, t.provider || ':' || t.org_ref || ':' || t.entity_type || ':' || t.entity_id AS ref,"
    " t.site AS site, t.entity_type AS device_type FROM topology_entity_state t"
    " UNION ALL SELECT 'vendor_alert', v.provider || ':' || v.alert_key, COALESCE(NULLIF(t.site, ''), v.site),"
    " v.entity_type FROM vendor_alerts v LEFT JOIN topology_entity_state t ON t.provider = v.provider"
    " AND t.org_ref = v.org_ref AND t.entity_type = v.entity_type AND t.entity_id = v.entity_id"
    " WHERE v.provider <> 'meraki'"
    " UNION ALL SELECT 'vendor_alert', 'meraki:' || m.alert_key, COALESCE(NULLIF(t.site, ''), m.network_name),"
    " CASE WHEN m.device_serial <> '' THEN 'device' ELSE '' END FROM meraki_alerts m"
    " LEFT JOIN topology_entity_state t ON m.device_serial <> '' AND t.provider = 'meraki'"
    " AND t.org_ref = m.org_ref AND t.entity_type = 'device' AND t.entity_id = 'd:' || m.device_serial"
)
# The groupings that take a collected item's own value when it has no
# inventory host, and the start of such a group's key.
_COLLECTED_GROUP_BYS: tuple[str, ...] = ("site", "device_type")
_COLLECTED_KEY_PREFIX = "collected:"
# The most of a site name a group key holds (the list takes 200 characters).
_COLLECTED_KEY_CHARS = 150


def _alert_group_condition(group_by: str, group_key: str, params: list) -> str:
    """The clause keeping the alerts ``a`` (host ``h`` joined) of one group
    of the grouped view, its parameters appended to ``params``."""
    key_sql = _alert_group_key_sql(group_by)
    if group_by not in _COLLECTED_GROUP_BYS:
        params.append(group_key)
        return f"{key_sql} = ?"
    # Fixed module constants only, so they are written into the SQL.
    subjects = (
        f"a.host_id IS NULL AND (a.subject_kind, a.subject_ref) IN"
        f" (SELECT c.kind, c.ref FROM ({_COLLECTED_SUBJECTS_SQL}) c WHERE"  # nosec B608
    )
    if group_key.startswith(_COLLECTED_KEY_PREFIX):
        params.append(group_key[len(_COLLECTED_KEY_PREFIX) :])
        return f"{subjects} SUBSTR(c.{group_by}, 1, {_COLLECTED_KEY_CHARS}) = ?)"
    params.append(group_key)
    if group_key != ALERT_GROUP_NONE:
        return f"{key_sql} = ?"
    return f"{key_sql} = ? AND NOT ({subjects} c.{group_by} <> ''))"


def _alert_group_key_sql(group_by: str) -> str:
    """The SQL text expression giving the group of an alert row ``a`` (its
    host ``h`` joined). Every alert is in exactly one group of each kind, so
    the counts of ``group_monitoring_alerts`` add up to the list, and the
    list kept to one key (``_alerts_where``) holds exactly that group.

    ``source`` uses the keys of the list's Source filter, each alert under
    the first that fits (a Cato check before the Cato integration), and the
    subject kind, else ``other``, for the alerts no Source filter covers."""
    if group_by == "type":
        return "a.alert_type"
    if group_by == "site":
        return f"COALESCE(CAST(h.site_id AS TEXT), '{ALERT_GROUP_NONE}')"
    if group_by == "device_type":
        return f"COALESCE(NULLIF(h.device_type, ''), '{ALERT_GROUP_NONE}')"
    if group_by == "device":
        return f"COALESCE(CAST(a.host_id AS TEXT), '{ALERT_GROUP_NONE}')"
    if group_by == "source":
        # Fixed module constants only, so they are written into the SQL.
        whens = [f"WHEN a.subject_kind = '{kind}' THEN '{key}'" for key, kind in ALERT_SOURCE_SUBJECTS.items()]
        whens += [f"WHEN a.alert_type = '{kind}' THEN '{key}'" for key, kind in ALERT_SOURCE_TYPES.items()]
        whens += [f"WHEN a.metric LIKE '{like_prefix(name + ' ')}' ESCAPE '\\' THEN '{name}'" for name in _INTEGRATION_SOURCES]
        whens.append("WHEN a.host_id IS NOT NULL AND a.subject_kind = '' THEN 'device'")
        whens.append("WHEN a.subject_kind <> '' THEN a.subject_kind")
        return f"CASE {' '.join(whens)} ELSE 'other' END"
    raise ValueError(f"unknown alert grouping {group_by!r}")


def _alerts_where(
    host_id: int | None,
    acknowledged: bool | None,
    severity: str | None,
    group_ids: Iterable[int] | None,
    search: str | None,
    metric: str | None,
    seen_since: datetime | None = None,
    seen_until: datetime | None = None,
    source: str | None = None,
    *,
    dedup_key: str = "",
    rule_id: int | None = None,
    state: str = "",
    owner: str | None = None,
    incident_id: int | None = None,
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
    max_id: int | None = None,
    group_by: str = "",
    group_key: str = "",
) -> tuple[str, list]:
    """The WHERE of the alert list and of its count, built once so the
    object scope (``group_ids``) and every filter narrow both alike.

    ``source`` keeps the alerts an integration raised: their metric starts
    with it and a space (``meraki``, ``cato``, ``aws``, ``azure`` and
    ``topology`` for integration availability); ``probe`` and ``path_test``
    those about one (``ALERT_SOURCE_SUBJECTS``), ``cato-egress`` and
    ``cato-shared-hosts`` those a Cato check raised, ``device`` those raised on
    a device by its own polls, rules, traps or syslog.

    ``seen_since`` / ``seen_until`` (aware or UTC datetimes) keep the alerts
    last seen in that window: ``last_seen_at``, or ``created_at`` when it is
    empty. Both columns hold UTC time as text, ``datetime('now')`` with a
    fraction and ``+00`` (``2026-01-02 03:04:05.123456+00``) or whole
    seconds, so the bounds are compared as text and widened to whole seconds:
    from the start of ``seen_since``'s second to the end of ``seen_until``'s.
    A caller that needs the exact instants checks the rows it gets.

    ``dedup_key`` keeps the alerts of that key and of the keys under it
    (``<key>:...``): an integration entity's state, failover and expiry
    alerts (``topology_availability.dedup_key``).

    ``rule_id`` keeps the alerts that alert rule (``alert_rules``) raised.

    ``state`` keeps the alerts in that lifecycle state (``ALERT_STATES``),
    or ``unresolved`` those open or acknowledged; ``owner`` those that user
    owns ('' : the alerts nobody owns); ``incident_id`` those grouped into
    that incident (``routes.db.incidents``).

    ``subject_kind`` and ``subject_ref`` keep the alerts about that one
    thing, exactly: a probe, path test, service, feed entry or Plexus
    itself by its subject (``ALERT_SUBJECT_KINDS``), an integration entity
    (``entity``, its key) by ``_entity_alerts_condition``. ``dedup_keys``
    keeps the alerts of those keys exactly (an access point's,
    ``wireless_health.ap_alert_keys``); an empty list matches nothing.

    ``group_by`` with ``group_key`` keeps the alerts of one group of the
    grouped view (``_alert_group_condition``)."""
    clauses: list[str] = []
    params: list = []
    if group_by:
        clauses.append(_alert_group_condition(group_by, str(group_key), params))
    if max_id is not None:
        clauses.append("a.id <= ?")
        params.append(int(max_id))
    if subject_kind:
        if subject_kind == "entity":
            clauses.append(_entity_alerts_condition(subject_ref, params))
        elif subject_kind in _EXACT_SUBJECT_KINDS:
            clauses.append("a.subject_kind = ? AND a.subject_ref = ?")
            params.extend([subject_kind, str(subject_ref or "")])
        else:
            raise ValueError(f"unknown alert subject kind {subject_kind!r}")
    if dedup_keys is not None:
        keys = list(dict.fromkeys(str(k) for k in dedup_keys))
        if keys:
            clauses.append(f"a.dedup_key IN ({', '.join('?' for _ in keys)})")
            params.extend(keys)
        else:
            clauses.append("1=0")
    if incident_id is not None:
        clauses.append("a.incident_id = ?")
        params.append(int(incident_id))
    if state == "unresolved":
        clauses.append("a.state <> 'resolved'")
    elif state:
        if state not in ALERT_STATES:
            raise ValueError(f"unknown alert state {state!r}")
        clauses.append("a.state = ?")
        params.append(state)
    if owner is not None:
        clauses.append("a.owner = ?")
        params.append(owner)
    if rule_id is not None:
        clauses.append("a.rule_id = ?")
        params.append(rule_id)
    if dedup_key:
        clauses.append("(a.dedup_key = ? OR a.dedup_key LIKE ? ESCAPE '\\')")
        params.extend([dedup_key, like_prefix(f"{dedup_key}:")])
    if host_id is not None:
        clauses.append("a.host_id = ?")
        params.append(host_id)
    scope_sql, scope_params = _alert_scope_condition(group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    if acknowledged is not None:
        clauses.append("a.acknowledged = ?")
        params.append(1 if acknowledged else 0)
    if severity:
        clauses.append("a.severity = ?")
        params.append(severity)
    if metric:
        clauses.append("a.metric = ?")
        params.append(metric)
    if source in ALERT_SOURCE_SUBJECTS:
        clauses.append("a.subject_kind = ?")
        params.append(ALERT_SOURCE_SUBJECTS[source])
    elif source in ALERT_SOURCE_TYPES:
        clauses.append("a.alert_type = ?")
        params.append(ALERT_SOURCE_TYPES[source])
    elif source == "device":
        # Raised on the device itself: by its polls, rules, traps or syslog,
        # not by an integration (whose metric starts with its name).
        clauses.append("a.host_id IS NOT NULL AND a.subject_kind = ''")
        for prefix in _INTEGRATION_SOURCES:
            clauses.append("a.metric NOT LIKE ? ESCAPE '\\'")
            params.append(like_prefix(f"{prefix} "))
    elif source:
        clauses.append("a.metric LIKE ? ESCAPE '\\'")
        params.append(like_prefix(f"{source} "))
    seen_at = "COALESCE(NULLIF(a.last_seen_at, ''), a.created_at)"
    if seen_since is not None:
        clauses.append(f"{seen_at} >= ?")
        params.append(_alert_second_text(seen_since))
    if seen_until is not None:
        clauses.append(f"{seen_at} < ?")
        params.append(_alert_second_text(seen_until, after=True))
    search_sql = _search_clause(("h.hostname", "a.subject_name", "a.message", "a.metric"), search, params)
    if search_sql:
        clauses.append(search_sql)
    return (" AND ".join(clauses) or "1=1"), params


async def list_unresolved_entity_alerts(providers: Iterable[str]) -> list[dict]:
    """The open and acknowledged alerts about the tracked entities of
    ``providers`` (their state alerts and the alerts on their measured
    values): ``id``, ``dedup_key``, ``subject_kind``, ``subject_ref``,
    ``severity`` and ``host_id`` of each, oldest first. An alert is found by
    its key (``topo:<provider>:...``) or by its subject (``entity``,
    ``<provider>:...``); the caller matches it to an entity."""
    wanted = list(dict.fromkeys(str(p) for p in providers if p))
    if not wanted:
        return []
    clauses: list[str] = []
    params: list[Any] = []
    for provider in wanted:
        clauses.append("a.dedup_key LIKE ? ESCAPE '\\'")
        clauses.append("(a.subject_kind = 'entity' AND a.subject_ref LIKE ? ESCAPE '\\')")
        params.extend([like_prefix(f"topo:{provider}:"), like_prefix(f"{provider}:")])
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.id, a.dedup_key, a.subject_kind, a.subject_ref, a.severity, a.host_id
                FROM monitoring_alerts a
                WHERE a.state <> 'resolved' AND ({" OR ".join(clauses)})
                ORDER BY a.id""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


def _alert_row(row) -> dict:
    # Alert readers need not have access to the rule. Its condition snapshot
    # is private to fix capture, which reads it directly in the transaction.
    alert = dict(row)
    alert.pop("fix_condition_json", None)
    return alert


async def get_monitoring_alerts(
    host_id: int | None = None,
    acknowledged: bool | None = None,
    severity: str | None = None,
    limit: int | None = 200,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    metric: str | None = None,
    offset: int = 0,
    seen_since: datetime | None = None,
    seen_until: datetime | None = None,
    source: str = "",
    dedup_key: str = "",
    rule_id: int | None = None,
    state: str = "",
    owner: str | None = None,
    incident_id: int | None = None,
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
    max_id: int | None = None,
    group_by: str = "",
    group_key: str = "",
) -> list[dict]:
    """Alerts, newest first; ``max_id`` leaves out alerts raised after that
    id (a stable window while alerts arrive); ``group_ids`` keeps the alerts of hosts in
    those inventory groups (object scope), ``metric`` the alerts of that
    metric, ``source`` those an integration raised and ``dedup_key`` those
    of one key and the keys under it, ``rule_id`` those one alert rule
    raised, ``subject_kind`` / ``subject_ref`` those about one thing and
    ``dedup_keys`` those of exactly those keys (``_alerts_where``),
    ``search`` those whose hostname, message or metric contains it
    (case-insensitive, wildcards literal), and ``seen_since`` /
    ``seen_until`` those last seen in that window, to the whole second.
    Each row carries ``rule_name``, the name of the rule that raised it
    (empty for none), and the subject columns; an alert with no host
    (``host_id`` and ``hostname`` NULL) is kept out by ``group_ids``, so
    only unrestricted callers list it, except a service's: listed when
    every member of the service is in those groups
    (``_alert_scope_condition``). ``count_monitoring_alerts`` counts
    them."""
    db = await _dbcore.get_db(read_only=True)
    try:
        where, params = _alerts_where(
            host_id,
            acknowledged,
            severity,
            group_ids,
            search,
            metric,
            seen_since,
            seen_until,
            source,
            dedup_key=dedup_key,
            rule_id=rule_id,
            state=state,
            owner=owner,
            incident_id=incident_id,
            subject_kind=subject_kind,
            subject_ref=subject_ref,
            dedup_keys=dedup_keys,
            max_id=max_id,
            group_by=group_by,
            group_key=group_key,
        )
        page_sql = _limit_offset(limit, offset, params)
        cursor = await db.execute(
            f"""SELECT a.*, {_STILL_ACTIVE_SQL}, h.hostname, h.ip_address, h.device_type,
                       COALESCE(r.name, '') AS rule_name
                FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                LEFT JOIN alert_rules r ON r.id = a.rule_id
                WHERE {where}
                ORDER BY a.created_at DESC, a.id DESC{page_sql}""",
            tuple(params),
        )
        return [_alert_row(row) for row in await cursor.fetchall()]
    finally:
        await db.close()


async def count_monitoring_alerts(
    host_id: int | None = None,
    acknowledged: bool | None = None,
    severity: str | None = None,
    *,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    metric: str | None = None,
    seen_since: datetime | None = None,
    seen_until: datetime | None = None,
    source: str = "",
    rule_id: int | None = None,
    state: str = "",
    owner: str | None = None,
    incident_id: int | None = None,
    dedup_key: str = "",
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
    group_by: str = "",
    group_key: str = "",
) -> int:
    """How many alerts ``get_monitoring_alerts`` returns with the same
    filters and no limit."""
    where, params = _alerts_where(
        host_id,
        acknowledged,
        severity,
        group_ids,
        search,
        metric,
        seen_since,
        seen_until,
        source,
        dedup_key=dedup_key,
        rule_id=rule_id,
        state=state,
        owner=owner,
        incident_id=incident_id,
        subject_kind=subject_kind,
        subject_ref=subject_ref,
        dedup_keys=dedup_keys,
        group_by=group_by,
        group_key=group_key,
    )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT COUNT(*) FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE {where}""",
            tuple(params),
        )
        return int(await fetch_scalar(cursor, 0))
    finally:
        await db.close()


async def group_monitoring_alerts(
    group_by: str,
    *,
    host_id: int | None = None,
    acknowledged: bool | None = None,
    severity: str | None = None,
    group_ids: Iterable[int] | None = None,
    search: str = "",
    metric: str | None = None,
    source: str = "",
    rule_id: int | None = None,
    state: str = "",
    owner: str | None = None,
    dedup_key: str = "",
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
) -> list[dict]:
    """The alerts ``get_monitoring_alerts`` lists with these filters, every
    page, counted by ``group_by`` (one of ``ALERT_GROUP_BYS``), the largest
    group first: ``key`` (what the list takes as ``group_key``), ``name``
    (the site's or device's, else empty), ``total``, ``critical``,
    ``warning``, ``info`` and ``oldest`` (when the oldest was raised).

    By site and by device type, an alert with no inventory host about a
    collected item (``_COLLECTED_SUBJECTS_SQL``) is in the group of the site
    or type its integration reports, keyed ``collected:<value>``."""
    key_sql = _alert_group_key_sql(group_by)
    name_sql = {"site": "s.name", "device": "h.hostname"}.get(group_by, "''")
    where, params = _alerts_where(
        host_id,
        acknowledged,
        severity,
        group_ids,
        search,
        metric,
        source=source,
        dedup_key=dedup_key,
        rule_id=rule_id,
        state=state,
        owner=owner,
        subject_kind=subject_kind,
        subject_ref=subject_ref,
        dedup_keys=dedup_keys,
    )
    collected_join = ""
    if group_by in _COLLECTED_GROUP_BYS:
        value = f"SUBSTR(c.{group_by}, 1, {_COLLECTED_KEY_CHARS})"
        key_sql = f"CASE WHEN c.{group_by} <> '' THEN '{_COLLECTED_KEY_PREFIX}' || {value} ELSE {key_sql} END"
        if group_by == "site":
            name_sql = f"COALESCE(s.name, {value})"
        collected_join = (
            f"LEFT JOIN ({_COLLECTED_SUBJECTS_SQL}) c"  # nosec B608 - a module constant
            " ON a.host_id IS NULL AND c.kind = a.subject_kind AND c.ref = a.subject_ref"
        )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT {key_sql} AS key, COALESCE(MAX({name_sql}), '') AS name, COUNT(*) AS total,
                       COUNT(CASE WHEN a.severity = 'critical' THEN 1 END) AS critical,
                       COUNT(CASE WHEN a.severity = 'warning' THEN 1 END) AS warning,
                       COUNT(CASE WHEN a.severity = 'info' THEN 1 END) AS info,
                       MIN(a.created_at) AS oldest
                FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                LEFT JOIN geo_sites s ON s.id = h.site_id
                {collected_join}
                WHERE {where}
                GROUP BY 1
                ORDER BY total DESC, name, key""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_alert_subjects(*, alert_id: int | None = None, **filters) -> list[dict]:
    """What the alerts of these filters (``_alerts_where`` keywords, or the
    one alert ``alert_id``) are about, each combination once: ``host_id``,
    ``dedup_key``, ``subject_kind``, ``subject_ref`` and, for a vendor feed
    alert about an integration entity, that entity's ``org_ref``,
    ``entity_type`` and ``entity_id`` (else NULL)."""
    if alert_id is not None:
        where, params = "a.id = ?", [int(alert_id)]
    else:
        args = {
            "host_id": None,
            "acknowledged": None,
            "severity": None,
            "group_ids": None,
            "search": "",
            "metric": None,
            **filters,
        }
        where, params = _alerts_where(**args)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT DISTINCT a.host_id, a.dedup_key, a.subject_kind, a.subject_ref,
                       COALESCE(v.org_ref, m.org_ref) AS org_ref,
                       COALESCE(v.entity_type, CASE WHEN m.device_serial <> '' THEN 'device' END) AS entity_type,
                       COALESCE(v.entity_id, CASE WHEN m.device_serial <> '' THEN 'd:' || m.device_serial END)
                           AS entity_id
                FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                LEFT JOIN vendor_alerts v
                  ON a.subject_kind = 'vendor_alert' AND a.subject_ref = v.provider || ':' || v.alert_key
                LEFT JOIN meraki_alerts m
                  ON a.subject_kind = 'vendor_alert' AND a.subject_ref = 'meraki:' || m.alert_key
                WHERE {where}""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_open_alerts_by_rule(*, group_ids: Iterable[int] | None = None) -> dict:
    """The unacknowledged alerts of each rule, for Configure > Rules:
    ``by_rule`` maps an alert rule id to its count, ``by_metric`` the metric
    of the alerts no alert rule raised (``syslog_<key>``, ``trap_<key>``)
    to theirs. ``group_ids`` keeps the alerts of hosts in those inventory
    groups (object scope, ``_alerts_where``), as the alert list does."""
    where, params = _alerts_where(None, False, None, group_ids, None, None)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.rule_id, a.metric, COUNT(*) AS n FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE {where}
                GROUP BY a.rule_id, a.metric""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    by_rule: dict[str, int] = {}
    by_metric: dict[str, int] = {}
    for row in rows:
        count = int(row["n"] or 0)
        if row["rule_id"] is not None:
            key = str(row["rule_id"])
            by_rule[key] = by_rule.get(key, 0) + count
        else:
            metric = row["metric"] or ""
            by_metric[metric] = by_metric.get(metric, 0) + count
    return {"by_rule": by_rule, "by_metric": by_metric}


async def search_monitoring_alerts(search: str, *, host_ids: Iterable[int] | None = None, limit: int = 8) -> list[dict]:
    """Alerts whose message, metric, type, subject or host name contains ``search`` (any
    case), unresolved ones first and then the newest. ``host_ids`` keeps only
    the alerts of those inventory hosts (object scope; an empty set matches
    nothing and so does an alert with no host; ``None``: every alert, hostless
    ones too). Rows of ``id``, ``host_id``, ``alert_type``, ``metric``,
    ``message``, ``severity``, ``state``, ``created_at``, ``hostname`` and
    ``ip_address``."""
    text = str(search or "").strip().lower()
    if not text:
        return []
    params: list[Any] = []
    clauses = [_search_clause(("a.message", "a.metric", "a.alert_type", "a.subject_name", "h.hostname"), text, params)]
    cond, cond_params = group_ids_condition("a.host_id", host_ids)
    if cond:
        clauses.append(cond)
        params.extend(cond_params)
    params.append(max(1, int(limit)))
    sql = (  # nosec B608 - fixed columns and clauses, placeholders only
        "SELECT a.id, a.host_id, a.alert_type, a.metric, a.message, a.severity, a.state, a.created_at,"
        " h.hostname, h.ip_address FROM monitoring_alerts a LEFT JOIN hosts h ON h.id = a.host_id WHERE "
        + " AND ".join(clauses)
        + " ORDER BY (a.state = 'resolved'), a.created_at DESC, a.id DESC LIMIT ?"
    )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, tuple(params))
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_monitoring_alert(alert_id: int) -> dict | None:
    """Return a single monitoring alert by ID."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.*, {_STILL_ACTIVE_SQL}, h.hostname, h.ip_address
               FROM monitoring_alerts a
               LEFT JOIN hosts h ON h.id = a.host_id
               WHERE a.id = ?""",  # nosec B608 - a fixed expression
            (alert_id,),
        )
        row = await cursor.fetchone()
        return _alert_row(row) if row else None
    finally:
        await db.close()


# The lifecycle states of an alert (``monitoring_alerts.state``, migration
# 0205). ``acknowledged`` (the column) is 0 exactly when the state is open.
ALERT_STATES: tuple[str, ...] = ("open", "acknowledged", "resolved")
# The state filters of the alert list: a state, or ``unresolved`` (open or
# acknowledged).
ALERT_STATE_FILTERS: tuple[str, ...] = (*ALERT_STATES, "unresolved")
# The longest an acknowledgement may be set to last before it runs out (30 days).
MAX_ACK_EXPIRY_MINUTES = 30 * 24 * 60


def _ack_expiry_sql(expires_minutes: int | None) -> tuple[str, tuple]:
    """The ``ack_expires_at`` value of an acknowledgement that runs out after
    ``expires_minutes`` (None or 0: never) and its parameters."""
    minutes = int(expires_minutes or 0)
    if minutes <= 0:
        return "NULL", ()
    return "datetime('now', '+' || ? || ' minutes')", (str(min(minutes, MAX_ACK_EXPIRY_MINUTES)),)


async def acknowledge_monitoring_alert(
    alert_id: int,
    acknowledged_by: str,
    *,
    expires_minutes: int | None = None,
) -> bool:
    """Acknowledge an open or acknowledged alert as ``acknowledged_by``
    (acknowledging it again restarts its expiry); ``expires_minutes`` > 0:
    the acknowledgement runs out after that long and the alert opens again
    (``expire_alert_acknowledgements``). A resolved alert is left alone.
    Returns whether the alert was acknowledged."""
    expiry_sql, expiry_params = _ack_expiry_sql(expires_minutes)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE monitoring_alerts
               SET acknowledged = 1, state = 'acknowledged', acknowledged_by = ?,
                   acknowledged_at = datetime('now'), ack_expires_at = {expiry_sql}
               WHERE id = ? AND state <> 'resolved'""",  # nosec B608 - a fixed expression
            (acknowledged_by, *expiry_params, int(alert_id)),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


# What an operator's resolve writes; its two parameters are the username, twice.
# An open alert counts as acknowledged by them too.
_OPERATOR_RESOLVE_SET = """acknowledged_by = CASE WHEN acknowledged = 0 THEN ? ELSE acknowledged_by END,
                    acknowledged_at = CASE WHEN acknowledged = 0 THEN datetime('now') ELSE acknowledged_at END,
                    acknowledged = 1, state = 'resolved', ack_expires_at = NULL,
                    resolved_at = datetime('now'), resolved_by = ?,
                    cleared_at = COALESCE(cleared_at, datetime('now'))"""


async def resolve_alerts_by_operator(
    alert_ids: list[int], resolved_by: str, *, host_ids: Iterable[int] | None = None
) -> int:
    """An operator resolves these open or acknowledged alerts: they are
    resolved as ``resolved_by`` and cleared, so the next occurrence of the
    condition is a new alert (and notice). An open alert counts as
    acknowledged by them too. ``host_ids`` resolves only the alerts of those
    hosts (object scope). No recovery notice: the source did not see the
    condition clear. Returns how many were resolved."""
    if not alert_ids:
        return 0
    scope_sql, scope_params = group_ids_condition("host_id", host_ids)
    scope_sql = f" AND {scope_sql}" if scope_sql else ""
    placeholders = ",".join("?" for _ in alert_ids)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE monitoring_alerts
                SET {_OPERATOR_RESOLVE_SET}
                WHERE id IN ({placeholders}) AND state <> 'resolved'{scope_sql}""",  # nosec B608 - placeholders only
            (resolved_by, resolved_by, *[int(i) for i in alert_ids], *scope_params),
        )
        await db.commit()
        return int(cursor.rowcount or 0)
    finally:
        await db.close()


async def set_alert_owner(alert_id: int, owner: str) -> bool:
    """Make ``owner`` (a username; '' for none) the alert's owner. Returns
    whether the alert exists."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE monitoring_alerts SET owner = ? WHERE id = ?", (str(owner or "")[:150], int(alert_id))
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


# The longest note an operator may keep on an alert.
MAX_ALERT_NOTE_LENGTH = 4000


async def add_alert_note(alert_id: int, author: str, body: str) -> dict | None:
    """Keep an operator's note on an alert; None when the alert is gone.
    Returns the note (``id``, ``alert_id``, ``author``, ``body``,
    ``created_at``)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO monitoring_alert_notes (alert_id, author, body, created_at)
               SELECT id, ?, ?, datetime('now') FROM monitoring_alerts WHERE id = ?
               RETURNING id, alert_id, author, body, created_at""",
            (str(author or "")[:150], str(body)[:MAX_ALERT_NOTE_LENGTH], int(alert_id)),
        )
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return row or None
    finally:
        await db.close()


async def list_alert_notes(alert_id: int, limit: int = 500) -> list[dict]:
    """The notes kept on an alert, oldest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, alert_id, author, body, created_at FROM monitoring_alert_notes
               WHERE alert_id = ? ORDER BY id LIMIT ?""",
            (int(alert_id), int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def expire_alert_acknowledgements() -> int:
    """Open again the acknowledged alerts whose acknowledgement ran out
    (``ack_expires_at`` passed): they need attention again, so escalation
    and escalation policies take them up as open alerts. Of a key with an
    alert already open (one open alert per key), the expired one is
    resolved as ``auto-resolved (acknowledgement expired)`` instead, as is
    every older expired alert of a key but its newest. Returns how many
    alerts opened again."""
    db = await _dbcore.get_db()
    reopened = 0
    try:
        cursor = await db.execute(
            """SELECT a.id, a.dedup_key,
                      EXISTS (SELECT 1 FROM monitoring_alerts o
                              WHERE o.dedup_key = a.dedup_key AND o.acknowledged = 0) AS key_open
               FROM monitoring_alerts a
               WHERE a.state = 'acknowledged' AND a.ack_expires_at IS NOT NULL
                 AND a.ack_expires_at <= datetime('now')
               ORDER BY a.id DESC"""
        )
        rows = rows_to_list(await cursor.fetchall())
        seen: set[str] = set()
        for row in rows:
            key = str(row.get("dedup_key") or "")
            if row.get("key_open") or key in seen:
                await db.execute(
                    """UPDATE monitoring_alerts
                       SET state = 'resolved', ack_expires_at = NULL, resolved_at = datetime('now'),
                           resolved_by = ?, cleared_at = COALESCE(cleared_at, datetime('now'))
                       WHERE id = ? AND state = 'acknowledged'""",
                    (ACK_EXPIRED_RESOLVED_BY, int(row["id"])),
                )
                continue
            seen.add(key)
            cursor = await db.execute(
                """UPDATE monitoring_alerts
                   SET acknowledged = 0, state = 'open', acknowledged_by = '', acknowledged_at = NULL,
                       ack_expires_at = NULL
                   WHERE id = ? AND state = 'acknowledged'""",
                (int(row["id"]),),
            )
            reopened += int(cursor.rowcount or 0)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            # Another server opened the key meanwhile: the next pass resolves it.
            return 0
        raise
    finally:
        await db.close()
    return reopened


async def resolve_cleared_vendor_alerts(provider: str, org_ref: int) -> int:
    """Finish committed vendor clears in one pass, including after a restart."""
    closed = await _resolve_alerts_where(
        """subject_kind = 'vendor_alert' AND subject_ref IN (
             SELECT provider || ':' || alert_key FROM vendor_alerts
             WHERE provider = ? AND org_ref = ? AND status = 'resolved'
           )""",
        (provider, org_ref), "auto-resolved", notify=True,
    )
    return len(closed)


async def resolve_monitoring_alerts(
    dedup_key: str,
    resolved_by: str = "auto-resolved",
    *,
    alert_type: str = "",
    host_id: int | None = None,
    notify: bool = True,
) -> int:
    """Acknowledge the open alerts with ``dedup_key`` as ``resolved_by``: the
    condition that raised them has cleared. With ``alert_type`` and
    ``host_id`` (always both), only the open alerts of that type on that
    host: a source that may only clear its own alerts (syslog). Returns how
    many were open.

    Each of them, and each alert of the key an operator acknowledged that
    has not cleared yet (held, ``create_monitoring_alert``), gets
    ``cleared_at``: the next occurrence is a new alert.

    Each open alert it closes, with a host or a subject, is handed to the
    resolved hook after the commit: the recovery notice. ``notify=False``
    for a resolve that is not a recovery (a mute, an entity gone at its
    vendor, a tier replaced by a worse one): no notice."""
    if not dedup_key:
        return 0
    if bool(alert_type) != (host_id is not None):
        raise ValueError("alert_type and host_id go together")
    where = "dedup_key = ?"
    params: tuple = (dedup_key,)
    if alert_type:
        where += " AND alert_type = ? AND host_id = ?"
        params = (dedup_key, alert_type, int(host_id or 0))
    closed = await _resolve_alerts_where(where, params, resolved_by, notify=notify)
    return len(closed)


async def _resolve_alerts_where(
    where: str, params: tuple, resolved_by: str, *, held_where: str = "", notify: bool = False
) -> list[dict]:
    """The one resolve statement every alert source uses: the open alerts
    matching ``where`` are acknowledged as ``resolved_by`` and cleared;
    those an operator acknowledged that are not cleared yet (``held_where``
    narrows them further, same ``params``) get ``cleared_at``, so the next
    occurrence is a new alert. Returns the closed (open) alerts. With
    ``notify`` each closed alert is handed to the resolved hook after the
    commit (``_notify_resolved``, the recovery notice).

    ``where`` and ``held_where`` are fixed SQL fragments of the callers in
    this package, with ``?`` placeholders only."""
    held = f"{where} AND {held_where}" if held_where else where
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE monitoring_alerts
                SET acknowledged = 1, acknowledged_by = ?, acknowledged_at = datetime('now'),
                    cleared_at = datetime('now'), state = 'resolved', ack_expires_at = NULL,
                    resolved_at = datetime('now'), resolved_by = ?
                WHERE {where} AND acknowledged = 0
                RETURNING id, host_id, rule_id, alert_type, metric, message, severity, value,
                          threshold, dedup_key, subject_kind, subject_ref, subject_name,
                          (SELECT h.hostname FROM hosts h WHERE h.id = monitoring_alerts.host_id) AS hostname,
                          (SELECT r.channel_ids FROM alert_rules r WHERE r.id = monitoring_alerts.rule_id)
                              AS channel_ids""",  # nosec B608 - fixed clauses, placeholders only
            (resolved_by, resolved_by, *params),
        )
        closed = rows_to_list(await cursor.fetchall())
        # The acknowledged ones: their condition cleared, so they are resolved.
        await db.execute(
            f"""UPDATE monitoring_alerts
                SET cleared_at = datetime('now'), state = 'resolved', ack_expires_at = NULL,
                    resolved_at = COALESCE(resolved_at, datetime('now')),
                    resolved_by = CASE WHEN resolved_by = '' THEN ? ELSE resolved_by END
                WHERE {held} AND acknowledged = 1 AND cleared_at IS NULL""",  # nosec B608 - as above
            (resolved_by, *params),
        )
        await mark_closed_since(db, where, params)
        await db.commit()
    finally:
        await db.close()
    if notify:
        await _notify_resolved(closed, resolved_by)
    return closed


async def _notify_resolved(rows: list[dict], resolved_by: str) -> None:
    """Hand each closed alert to the resolved hook (the recovery notice),
    named as its raise was (its host's name, else its subject's) and routed
    as it was (the owning rule's ``channel_ids``). Never raises."""
    if _alert_resolved_hook is None:
        return
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for row in rows:
        event = {
            "event": "resolved",
            "alert_id": row.get("id"),
            "host_id": row.get("host_id"),
            "hostname": row.get("hostname") or row.get("subject_name") or "",
            "subject_kind": row.get("subject_kind") or "",
            "subject_ref": row.get("subject_ref") or "",
            "subject_name": row.get("subject_name") or "",
            "poll_id": None,
            "rule_id": row.get("rule_id"),
            "alert_type": row.get("alert_type") or "",
            "metric": row.get("metric") or "",
            "message": row.get("message") or "",
            "severity": row.get("severity") or "warning",
            "value": row.get("value"),
            "threshold": row.get("threshold"),
            "dedup_key": row.get("dedup_key") or "",
            "resolved_by": resolved_by,
            "channel_ids": row.get("channel_ids") or "",
            "timestamp": now,
        }
        try:
            await _alert_resolved_hook(event)
        except Exception as exc:  # noqa: BLE001 - a notice must never break a resolve
            _LOGGER.warning("Recovery notice failed for alert %s: %s", row.get("id"), type(exc).__name__)


async def resolve_rule_alerts(rule_id: int, resolved_by: str = RULE_REMOVED_RESOLVED_BY) -> int:
    """Resolve the alerts an alert rule raised, as ``resolve_monitoring_alerts``
    does (open ones acknowledged, held ones cleared): the rule was disabled
    or is being deleted (not a recovery: no notice). Returns how many were
    open."""
    return len(await _resolve_alerts_where("rule_id = ?", (int(rule_id),), resolved_by))


# The alerts a resolve still has work on: the open ones, and those an
# operator acknowledged that are held until their source clears them.
_OPEN_OR_HELD_SQL = "(acknowledged = 0 OR (acknowledged = 1 AND auto_clear = 1 AND cleared_at IS NULL))"


async def resolve_alerts_of_metric(
    alert_type: str, metric: str, resolved_by: str, *, host_ids: Iterable[int] | None = None
) -> int:
    """Resolve the alerts of one source (``alert_type`` and ``metric``), on
    ``host_ids`` only when given: what raised them was changed, removed or no
    longer covers the host (not a recovery: no notice). Returns how many were
    open."""
    where, params = "alert_type = ? AND metric = ?", (alert_type, metric)
    if host_ids is not None:
        ids = sorted({int(h) for h in host_ids})
        if not ids:
            return 0
        where += f" AND host_id IN ({', '.join('?' * len(ids))})"
        params = (*params, *ids)  # type: ignore[assignment]
    return len(await _resolve_alerts_where(where, params, resolved_by))


async def list_open_monitoring_alert_keys(
    host_id: int | None, metric: str | None = None, *, alert_type: str = "", include_held: bool = False
) -> list[str]:
    """The dedup keys of a host's open alerts of one metric (``metric``
    None: of every metric; ``host_id`` None: of every host; ``alert_type``:
    of that type only): the alerts a source that raises one alert per item
    (a module) may have to clear. ``include_held``: also the alerts an
    operator acknowledged whose condition has not cleared (the keys
    ``resolve_monitoring_alerts`` still has work on)."""
    clauses: list[str] = []
    params: list = []
    if host_id is not None:
        clauses.append("host_id = ?")
        params.append(int(host_id))
    if metric is not None:
        clauses.append("metric = ?")
        params.append(metric)
    if alert_type:
        clauses.append("alert_type = ?")
        params.append(alert_type)
    state = _OPEN_OR_HELD_SQL if include_held else "acknowledged = 0"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT DISTINCT dedup_key FROM monitoring_alerts
                WHERE {" AND ".join([*clauses, state])}""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return [str(r["dedup_key"]) for r in rows_to_list(await cursor.fetchall()) if r["dedup_key"]]
    finally:
        await db.close()


# Open or acknowledged, its condition still going on; worded for the two
# indexes on ``dedup_key``.
_GOING_ON = "(acknowledged = 0 OR (acknowledged = 1 AND cleared_at IS NULL)) AND state <> 'resolved'"


async def list_open_alert_causes(dedup_keys: Iterable[str]) -> list[dict]:
    """``id``, ``dedup_key`` and ``outage_cause`` (JSON text or None) of the
    alerts of these keys that are not resolved, acknowledged ones included."""
    keys = sorted({str(k) for k in dedup_keys})
    if not keys:
        return []
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT id, dedup_key, outage_cause FROM monitoring_alerts
                WHERE {_GOING_ON} AND dedup_key = ANY(CAST(? AS text[]))
                ORDER BY id""",  # nosec B608 - a fixed clause
            (keys,),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def set_alert_causes(causes: Mapping[int, str]) -> None:
    """Set the ``outage_cause`` (JSON text) of each alert by id, unless it
    was resolved meanwhile. One statement; no notice is sent."""
    if not causes:
        return
    ids = sorted(causes)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"""UPDATE monitoring_alerts SET outage_cause = t.cause
                FROM unnest(CAST(? AS bigint[]), CAST(? AS text[])) AS t(alert_id, cause)
                WHERE monitoring_alerts.id = t.alert_id AND {_GOING_ON}""",  # nosec B608 - a fixed clause
            (ids, [causes[i] for i in ids]),
        )
        await db.commit()
    finally:
        await db.close()


async def list_open_monitoring_alerts_by_metric(metrics: Iterable[str], *, include_held: bool = False) -> list[dict]:
    """The open alerts of these metrics on every host, in one query:
    ``id``, ``host_id``, ``hostname`` (the host's name), ``metric``,
    ``dedup_key`` and ``message``.
    ``include_held``: also the alerts an operator acknowledged whose
    condition has not cleared, as ``list_open_monitoring_alert_keys``."""
    wanted = sorted({str(m) for m in metrics})
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    state = _OPEN_OR_HELD_SQL if include_held else "acknowledged = 0"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT id, host_id, metric, dedup_key, message,
                       (SELECT h.hostname FROM hosts h WHERE h.id = monitoring_alerts.host_id) AS hostname
                FROM monitoring_alerts
                WHERE {state} AND metric IN ({marks})
                ORDER BY id""",  # nosec B608 - a fixed clause, placeholders only
            tuple(wanted),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_flapping_alerts(metrics: Iterable[str], *, host_id: int | None = None) -> list[dict]:
    """The flapping alerts of these metrics that are open, or acknowledged
    and not cleared: ``dedup_key``, ``host_id``, ``created_at``, ``message``."""
    wanted = sorted({str(m) for m in metrics})
    marks = ", ".join("?" for _ in wanted)
    host_sql, host_params = (" AND host_id = ?", (int(host_id),)) if host_id is not None else ("", ())
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT dedup_key, host_id, created_at, message FROM monitoring_alerts
                WHERE {_OPEN_OR_HELD_SQL} AND metric IN ({marks}){host_sql}
                ORDER BY id""",  # nosec B608 - fixed clauses, placeholders only
            (*wanted, *host_params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_open_alert_message(dedup_key: str) -> str:
    """The message of the open alert of a key, '' when none is open."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT message FROM monitoring_alerts WHERE dedup_key = ? AND acknowledged = 0", (dedup_key,)
        )
        rows = rows_to_list(await cursor.fetchall())
        return str(rows[0]["message"] or "") if rows else ""
    finally:
        await db.close()


async def update_open_alert_text(dedup_key: str, message: str, value: float | None = None) -> bool:
    """Bring the open alert of a key up to what its source reads now: its
    ``message`` and ``value`` (a source with one alert about several things,
    whose list changes while it is open). No notice, and no count. False
    when none is open or it already says so."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE monitoring_alerts SET message = ?, value = ?
                WHERE dedup_key = ? AND acknowledged = 0 AND message <> ? RETURNING id""",
            (message, value, dedup_key, message),
        )
        changed = bool(await cursor.fetchall())
        await db.commit()
        return changed
    finally:
        await db.close()


async def get_interface_state_changes(host_id: int, since: str) -> dict[str, list[str]]:
    """The times each interface of a host changed between up and down, from
    ``since``, by stored ifIndex. The first sighting is not a change, nor is a
    change into or out of ``admin_down`` (an operator's doing)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT entity_id, transition_at FROM availability_transitions
               WHERE host_id = ? AND entity_type = 'interface' AND old_state NOT IN ('unknown', 'admin_down')
                 AND new_state <> 'admin_down' AND transition_at >= ?""",
            (int(host_id), since),
        )
        changes: dict[str, list[str]] = {}
        for row in rows_to_list(await cursor.fetchall()):
            changes.setdefault(str(row["entity_id"]), []).append(str(row["transition_at"]))
        return changes
    finally:
        await db.close()


async def get_alert_closed_times(dedup_keys: Iterable[str]) -> dict[str, str]:
    """When the newest resolved alert of each key was resolved."""
    keys = sorted({str(k) for k in dedup_keys})
    if not keys:
        return {}
    marks = ", ".join("?" for _ in keys)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT dedup_key, MAX(resolved_at) AS closed_at FROM monitoring_alerts
                WHERE state = 'resolved' AND dedup_key IN ({marks})
                GROUP BY dedup_key""",  # nosec B608 - placeholders only
            tuple(keys),
        )
        return {str(r["dedup_key"]): str(r["closed_at"] or "") for r in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def list_resolved_flapping_to_follow_up(dedup_keys: Iterable[str] | None = None) -> list[dict]:
    """Of each collected entity (or of each of ``dedup_keys``) whose newest
    flapping alert is resolved and not yet followed up
    (``mark_flapping_resolve_followed_up``): ``id``, ``host_id``,
    ``dedup_key``, ``resolved_at``, ``resolved_by``."""
    if dedup_keys is None:
        # The literal metric: what the partial index of migration 0253 covers.
        where, params = "metric = 'topology flapping'", []
    else:
        params = sorted({str(k) for k in dedup_keys})
        if not params:
            return []
        # A resolved alert is an acknowledged one: the index of those by key.
        where = f"acknowledged = 1 AND dedup_key IN ({', '.join('?' for _ in params)})"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT id, host_id, dedup_key, resolved_at, resolved_by FROM monitoring_alerts
               WHERE id IN (SELECT MAX(id) FROM monitoring_alerts WHERE {where} GROUP BY dedup_key)
                 AND state = 'resolved' AND COALESCE(resolve_followed_up, '') <> resolved_at""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def mark_flapping_resolve_followed_up(alert_id: int, resolved_at: str) -> None:
    """The resolve of this flapping alert at ``resolved_at`` is dealt with.
    Resolved again after an undo, it is followed up again."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE monitoring_alerts SET resolve_followed_up = ? WHERE id = ?", (resolved_at, int(alert_id))
        )
        await db.commit()
    finally:
        await db.close()


async def get_entity_up_or_worse_changes(provider: str, org_ref: int, entity_type: str, entity_id: str) -> list[str]:
    """The times a collected entity was seen to leave or reach up, or to go
    from degraded to down: the changes that alert or recover by themselves."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT transition_at FROM topology_availability_transitions
               WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?
                 AND (old_state = 'up' OR new_state = 'up' OR (old_state = 'degraded' AND new_state = 'down'))""",
            (str(provider), int(org_ref), str(entity_type), str(entity_id)),
        )
        return [str(r["transition_at"]) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_host_state_changes(since: str, down_after: int) -> dict[int, list[str]]:
    """The times each host changed between up and down, from ``since``, for
    the outages that were reported: ``down_after`` polls in a row failed,
    counted from the poll that went down, or up to the one that came back."""
    after = max(1, int(down_after))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT t.host_id, t.transition_at FROM availability_transitions t
               JOIN monitoring_polls p ON p.id = t.poll_id
               WHERE t.entity_type = 'host' AND t.entity_id = '' AND t.transition_at >= ?
                 AND ((t.old_state = 'up' AND t.new_state = 'down' AND ? = (
                           SELECT COUNT(*) FROM (
                               SELECT q.poll_status FROM monitoring_polls q
                               WHERE q.host_id = t.host_id AND (q.polled_at, q.id) >= (p.polled_at, p.id)
                               ORDER BY q.polled_at, q.id LIMIT ?
                           ) r WHERE r.poll_status <> 'ok'))
                   OR (t.old_state = 'down' AND t.new_state = 'up' AND ? = (
                           SELECT COUNT(*) FROM (
                               SELECT q.poll_status FROM monitoring_polls q
                               WHERE q.host_id = t.host_id AND (q.polled_at, q.id) < (p.polled_at, p.id)
                               ORDER BY q.polled_at DESC, q.id DESC LIMIT ?
                           ) r WHERE r.poll_status <> 'ok')))""",
            (since, after, after, after, after),
        )
        changes: dict[int, list[str]] = {}
        for row in rows_to_list(await cursor.fetchall()):
            changes.setdefault(int(row["host_id"]), []).append(str(row["transition_at"]))
        return changes
    finally:
        await db.close()


async def get_entity_state_changes(
    since: str, provider: str | None = None, org_ref: int | None = None
) -> dict[tuple[str, int, str, str], list[str]]:
    """The times each collected entity went down or came back from down, from
    ``since``, by ``(provider, org_ref, entity_type, entity_id)``."""
    where, params = "", [since]
    if provider is not None and org_ref is not None:
        where = " AND provider = ? AND org_ref = ?"
        params += [provider, int(org_ref)]
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT provider, org_ref, entity_type, entity_id, transition_at
                FROM topology_availability_transitions
                WHERE transition_at >= ?{where}
                  AND ((new_state = 'down' AND old_state IN ('up', 'degraded'))
                    OR (old_state = 'down' AND new_state IN ('up', 'degraded')))""",  # nosec B608 - fixed clause
            tuple(params),
        )
        changes: dict[tuple[str, int, str, str], list[str]] = {}
        for row in rows_to_list(await cursor.fetchall()):
            key = (str(row["provider"]), int(row["org_ref"]), str(row["entity_type"]), str(row["entity_id"]))
            changes.setdefault(key, []).append(str(row["transition_at"]))
        return changes
    finally:
        await db.close()


async def resolve_stale_monitoring_alerts(
    alert_type: str,
    metric: str,
    older_than_minutes: int,
    resolved_by: str = "auto-resolved",
    *,
    notify: bool = True,
) -> int:
    """Acknowledge the open ``alert_type`` / ``metric`` alerts last seen
    more than ``older_than_minutes`` ago as ``resolved_by`` (0: every open
    one): the event that raises them has not been seen again. Returns how
    many were open. Those an operator acknowledged that are held until the
    event stops (``create_monitoring_alert``) get ``cleared_at``. Each
    closed alert sends its recovery notice unless ``notify`` is False (its
    rule was deleted or disabled)."""
    closed = await _resolve_alerts_where(
        "alert_type = ? AND metric = ? AND last_seen_at <= datetime('now', '-' || ? || ' minutes')",
        (alert_type, metric, max(0, int(older_than_minutes))),
        resolved_by,
        held_where="auto_clear = 1",
        notify=notify,
    )
    return len(closed)


async def delete_old_monitoring_alerts(retention_days: int) -> int:
    """Delete the alerts that closed more than ``retention_days`` ago.

    An open alert, and one an operator acknowledged that its source still
    holds (``auto_clear`` and not cleared), is kept however old it is:
    deleting it would raise it again at the next poll. A closed alert is
    aged by when it closed: ``cleared_at`` for an alert its source clears,
    otherwise its acknowledgement (rows from before those columns were
    filled fall back to the last time it was seen, then its creation)."""
    return await _dbcore.chunked_delete(
        "monitoring_alerts",
        "acknowledged = 1 AND NOT (auto_clear = 1 AND cleared_at IS NULL)"
        " AND COALESCE(CASE WHEN auto_clear = 1 THEN cleared_at END,"
        " acknowledged_at, cleared_at, last_seen_at, created_at)"
        " < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )


async def record_alert_notification(
    alert_id: int,
    *,
    channel_id: str,
    channel_name: str,
    channel_type: str,
    event: str,
    ok: bool,
    attempts: int,
    error: str = "",
) -> None:
    """Keep one notice a notification channel was sent for an alert
    (``event`` ``raised`` or ``resolved``), delivered (``ok``) or given up
    on with ``error`` (already free of the channel's secrets). An alert
    removed meanwhile is skipped: the insert selects it."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO monitoring_alert_notifications
               (alert_id, channel_id, channel_name, channel_type, event, ok, attempts, error, sent_at)
               SELECT id, ?, ?, ?, ?, ?, ?, ?, datetime('now') FROM monitoring_alerts WHERE id = ?""",
            (
                channel_id[:200],
                channel_name[:200],
                channel_type[:40],
                event[:20],
                1 if ok else 0,
                int(attempts),
                error[:500],
                int(alert_id),
            ),
        )
        await db.commit()
    finally:
        await db.close()


async def list_alert_notifications(alert_id: int, limit: int = 200) -> list[dict]:
    """The notices ``record_alert_notification`` kept for an alert, oldest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT channel_id, channel_name, channel_type, event, ok, attempts, error, sent_at
               FROM monitoring_alert_notifications
               WHERE alert_id = ?
               ORDER BY id
               LIMIT ?""",
            (int(alert_id), int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Route Snapshots (churn detection)
# ═════════════════════════════════════════════════════════════════════════════


async def create_route_snapshot(
    host_id: int,
    route_count: int,
    routes_text: str,
    routes_hash: str,
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO route_snapshots
               (host_id, route_count, routes_text, routes_hash, captured_at)
               VALUES (?, ?, ?, ?, datetime('now'))""",
            (host_id, route_count, routes_text, routes_hash),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def confirm_route_snapshot(snapshot_id: int) -> None:
    """Record that a read just found the host's table as this snapshot
    holds it: a snapshot is stored only when the table changed, so this is
    how old an unchanged table is known to be."""
    db = await _dbcore.get_db()
    try:
        await db.execute("UPDATE route_snapshots SET checked_at = datetime('now') WHERE id = ?", (int(snapshot_id),))
        await db.commit()
    finally:
        await db.close()


async def get_route_snapshots(
    host_id: int,
    limit: int = 50,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT r.*, h.hostname, h.ip_address
               FROM route_snapshots r
               JOIN hosts h ON h.id = r.host_id
               WHERE r.host_id = ?
               ORDER BY r.captured_at DESC LIMIT ?""",
            (host_id, limit),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_latest_route_snapshot(host_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM route_snapshots WHERE host_id = ? ORDER BY id DESC LIMIT 1",
            (host_id,),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def get_route_snapshot_ids_as_of(host_ids: list[int], as_of: str) -> dict[int, int]:
    """``host_id -> id of the route snapshot in force at as_of`` (``YYYY-MM-DD
    HH:MM:SS`` UTC): the newest one captured by then, since one is stored
    only when it changed. A host with none that old is left out."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT host_id, MAX(id) AS id FROM route_snapshots
                WHERE host_id IN ({",".join("?" * len(wanted))}) AND captured_at <= ?
                GROUP BY host_id""",  # nosec B608 - placeholders only
            (*wanted, as_of),
        )
        return {int(row["host_id"]): int(row["id"]) for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_route_snapshots_by_ids(snapshot_ids: list[int]) -> dict[int, dict]:
    """``host_id -> route snapshot`` of these snapshots, one per host."""
    if not snapshot_ids:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        marks = ",".join("?" * len(snapshot_ids))
        cursor = await db.execute(
            f"SELECT * FROM route_snapshots WHERE id IN ({marks})",  # nosec B608 - placeholders only
            tuple(snapshot_ids),
        )
        return {int(row["host_id"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_latest_route_snapshots_for_hosts(host_ids: list[int]) -> dict[int, dict]:
    """``host_id -> newest route snapshot`` for many hosts in one query.
    A host with no capture is left out."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        placeholders = ",".join("?" * len(wanted))
        cursor = await db.execute(
            f"""SELECT r.* FROM route_snapshots r
                JOIN (SELECT host_id, MAX(id) AS id FROM route_snapshots
                      WHERE host_id IN ({placeholders}) GROUP BY host_id) newest
                  ON newest.id = r.id""",
            tuple(wanted),
        )
        return {int(row["host_id"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_latest_route_snapshot_ids_for_hosts(host_ids: list[int]) -> dict[int, int]:
    """``host_id -> id of its newest route snapshot``, without the route
    text: what a cache keyed by capture checks before reading the text of
    the hosts that changed. A host with no capture is left out."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        placeholders = ",".join("?" * len(wanted))
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, r.id AS id FROM hosts h
                {_LATEST_ROUTE_SNAPSHOT_JOIN}
                WHERE h.id IN ({placeholders})""",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        return {int(row["host_id"]): int(row["id"]) for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_latest_route_snapshot_times_for_hosts(host_ids: list[int]) -> dict[int, Any]:
    """``host_id -> when its newest route snapshot was last read``: the last
    read that found it unchanged (``checked_at``), else when it was captured.
    Without the route text. A host with no capture is left out."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        placeholders = ",".join("?" * len(wanted))
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, r.checked_at AS checked_at, r.captured_at AS captured_at FROM hosts h
                {_LATEST_ROUTE_SNAPSHOT_JOIN}
                WHERE h.id IN ({placeholders})""",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        return {
            int(row["host_id"]): row["checked_at"] or row["captured_at"]
            for row in rows_to_list(await cursor.fetchall())
        }
    finally:
        await db.close()


async def delete_old_route_snapshots(retention_days: int) -> int:
    """Delete the route snapshots older than ``retention_days``, except the
    newest of those of each host: an unchanged table is never written again,
    so that row is the table the host had when the kept period starts. The
    path trace reads it until the table changes and, as of a past date,
    after that too."""
    # "A newer row of the same host exists" rather than NOT IN (MAX(id)
    # GROUP BY host_id): each chunk probes idx_route_snapshots_host_id
    # instead of aggregating the whole table again.
    return await _dbcore.chunked_delete(
        "route_snapshots",
        "captured_at < datetime('now', '-' || ? || ' days')"
        " AND EXISTS (SELECT 1 FROM route_snapshots n"
        " WHERE n.host_id = route_snapshots.host_id AND n.id > route_snapshots.id"
        " AND n.captured_at < datetime('now', '-' || ? || ' days'))",
        (retention_days, retention_days),
    )


# ═════════════════════════════════════════════════════════════════════════════
# Alert Rules
# ═════════════════════════════════════════════════════════════════════════════


async def create_alert_rule(
    name: str,
    metric: str,
    rule_type: str = "threshold",
    operator: str = ">=",
    value: float = 0,
    severity: str = "warning",
    consecutive: int = 1,
    cooldown_minutes: int = 15,
    escalate_after_minutes: int = 0,
    escalate_to: str = "critical",
    host_id: int | None = None,
    group_id: int | None = None,
    description: str = "",
    created_by: str = "",
    channel_ids: str = "",
    interface_scope: str = "",
    interface_match: str = "",
    critical_value: float | None = None,
    reset_value: float | None = None,
    duration_minutes: int = 0,
    conditions: str = "",
    site_id: int | None = None,
    tag_id: int | None = None,
    device_type: str = "",
    schedule_days: int = 0,
    schedule_start: str = "",
    schedule_end: str = "",
    schedule_time_zone: str = "",
    escalation_policy_id: int | None = None,
    capacity_threshold_pct: float | None = None,
) -> int:
    """``capacity_threshold_pct``: the utilization percent an
    ``if_days_to_threshold`` rule counts the days to (None for every other
    metric). ``escalation_policy_id``: the escalation policy its alerts follow
    (None: the default policy; ``netcontrol.escalation_policies``).
    ``interface_scope`` / ``interface_match``: which interfaces a rule on
    a per-interface metric evaluates (``netcontrol.interface_rules``); ''
    for a whole-host metric. ``critical_value``, ``reset_value``,
    ``duration_minutes``, ``conditions`` (JSON text) and the schedule:
    ``netcontrol.alert_rule_conditions``. ``site_id``, ``tag_id`` and
    ``device_type`` narrow the hosts it covers (``alert_rule_scope_hosts``)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO alert_rules
               (name, description, metric, rule_type, operator, value, severity,
                consecutive, cooldown_minutes, escalate_after_minutes, escalate_to,
                host_id, group_id, channel_ids, interface_scope, interface_match,
                critical_value, reset_value, duration_minutes,
                conditions, site_id, tag_id, device_type,
                schedule_days, schedule_start, schedule_end, schedule_time_zone,
                escalation_policy_id, capacity_threshold_pct, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       datetime('now'), datetime('now'))""",
            (
                name,
                description,
                metric,
                rule_type,
                operator,
                value,
                severity,
                consecutive,
                cooldown_minutes,
                escalate_after_minutes,
                escalate_to,
                host_id,
                group_id,
                channel_ids,
                interface_scope,
                interface_match,
                critical_value,
                reset_value,
                duration_minutes,
                conditions,
                site_id,
                tag_id,
                device_type,
                schedule_days,
                schedule_start,
                schedule_end,
                schedule_time_zone,
                escalation_policy_id,
                capacity_threshold_pct,
                created_by,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


# A rule row with the names of its scope: host, group, site and tag.
_ALERT_RULE_SELECT = """SELECT r.*, h.hostname, h.ip_address, g.name as group_name,
                               s.name as site_name, t.name as tag_name
                        FROM alert_rules r
                        LEFT JOIN hosts h ON h.id = r.host_id
                        LEFT JOIN inventory_groups g ON g.id = r.group_id
                        LEFT JOIN geo_sites s ON s.id = r.site_id
                        LEFT JOIN tags t ON t.id = r.tag_id"""


def _alert_rule_row(row: dict) -> dict:
    """A stored rule with its compound conditions parsed (None for none)."""
    raw = row.get("conditions")
    parsed = None
    if raw:
        try:
            parsed = json.loads(str(raw))
        except ValueError:
            parsed = None
    row["conditions"] = parsed if isinstance(parsed, dict) and parsed.get("groups") else None
    return row


def alert_rule_narrowed(rule: dict) -> bool:
    """Whether a rule's scope names a site, tag or device type."""
    return bool(rule.get("site_id") or rule.get("tag_id") or rule.get("device_type"))


async def _scope_hosts(db, site_id: Any, tag_id: Any, device_type: Any) -> list[int]:
    where: list[str] = []
    params: list[Any] = []
    if site_id:
        where.append("h.site_id = ?")
        params.append(int(site_id))
    if device_type:
        where.append("h.device_type = ?")
        params.append(str(device_type))
    if tag_id:
        where.append(
            "EXISTS (SELECT 1 FROM tag_assignments ta WHERE ta.tag_id = ? "
            "AND ta.object_type = 'host' AND ta.object_key = CAST(h.id AS TEXT))"
        )
        params.append(int(tag_id))
    if not where:
        return []
    cursor = await db.execute(f"SELECT h.id FROM hosts h WHERE {' AND '.join(where)}", tuple(params))  # nosec B608 - fixed clauses, values bound
    return [int(r["id"]) for r in rows_to_list(await cursor.fetchall())]


async def alert_rule_scope_hosts(site_id: Any = None, tag_id: Any = None, device_type: Any = None) -> set[int] | None:
    """The ids of the hosts at ``site_id``, carrying ``tag_id`` and of
    ``device_type`` (each when set); None when none is set (any host)."""
    if not (site_id or tag_id or device_type):
        return None
    db = await _dbcore.get_db(read_only=True)
    try:
        return set(await _scope_hosts(db, site_id, tag_id, device_type))
    finally:
        await db.close()


async def get_alert_rules(enabled_only: bool = False, *, with_scope_hosts: bool | None = None) -> list[dict]:
    """Every rule (``enabled_only``: the enabled ones). ``with_scope_hosts``
    (default: with ``enabled_only``, the poll's read): a rule scoped by
    site, tag or device type carries ``scope_host_ids``, the set of hosts
    it covers now; read once per poll cycle."""
    db = await _dbcore.get_db(read_only=True)
    try:
        where = "WHERE r.enabled = 1" if enabled_only else ""
        cursor = await db.execute(f"{_ALERT_RULE_SELECT} {where} ORDER BY r.created_at DESC")  # nosec B608 - fixed text
        rules = [_alert_rule_row(r) for r in rows_to_list(await cursor.fetchall())]
        if enabled_only if with_scope_hosts is None else with_scope_hosts:
            resolved: dict[tuple, set[int]] = {}
            for rule in rules:
                if not alert_rule_narrowed(rule):
                    continue
                key = (rule.get("site_id"), rule.get("tag_id"), rule.get("device_type"))
                if key not in resolved:
                    resolved[key] = set(await _scope_hosts(db, *key))
                rule["scope_host_ids"] = resolved[key]
        return rules
    finally:
        await db.close()


async def get_alert_rule(rule_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_ALERT_RULE_SELECT} WHERE r.id = ?", (rule_id,))  # nosec B608 - fixed text
        row = row_to_dict(await cursor.fetchone())
        return _alert_rule_row(row) if row is not None else None
    finally:
        await db.close()


async def update_alert_rule(rule_id: int, **kwargs) -> None:
    allowed = {
        "name",
        "description",
        "metric",
        "rule_type",
        "operator",
        "value",
        "severity",
        "enabled",
        "consecutive",
        "cooldown_minutes",
        "escalate_after_minutes",
        "escalate_to",
        "host_id",
        "group_id",
        "channel_ids",
        "interface_scope",
        "interface_match",
        "critical_value",
        "reset_value",
        "duration_minutes",
        "conditions",
        "site_id",
        "tag_id",
        "device_type",
        "schedule_days",
        "schedule_start",
        "schedule_end",
        "schedule_time_zone",
        "escalation_policy_id",
        "capacity_threshold_pct",
    }
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    sets = []
    params: list = []
    for k, v in updates.items():
        sets.append(f"{k} = ?")
        params.append(v)
    sets.append("updated_at = datetime('now')")
    sql, sql_params = _safe_dynamic_update("alert_rules", sets, params, "id = ?", rule_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, sql_params)
        await db.commit()
    finally:
        await db.close()


async def get_alert_rule_holds(host_id: int) -> dict[int, str]:
    """Since when each rule's condition has held on a host: rule id ->
    time text (``alert_rule_holds``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT rule_id, since FROM alert_rule_holds WHERE host_id = ?", (int(host_id),))
        return {int(r["rule_id"]): str(r["since"]) for r in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def set_alert_rule_hold(host_id: int, rule_id: int, since: str | None) -> None:
    """Record since when a rule's condition has held on a host, or with
    ``since`` None that it no longer holds."""
    db = await _dbcore.get_db()
    try:
        if since is None:
            await db.execute(
                "DELETE FROM alert_rule_holds WHERE host_id = ? AND rule_id = ?", (int(host_id), int(rule_id))
            )
        else:
            await db.execute(
                """INSERT INTO alert_rule_holds (host_id, rule_id, since) VALUES (?, ?, ?)
                   ON CONFLICT (host_id, rule_id) DO UPDATE SET since = excluded.since""",
                (int(host_id), int(rule_id), since),
            )
        await db.commit()
    finally:
        await db.close()


async def clear_alert_rule_holds(rule_id: int) -> None:
    """Forget a rule's holds on hosts and tracked entities after a condition or scope change."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM alert_rule_holds WHERE rule_id = ?", (int(rule_id),))
        await db.execute("DELETE FROM topology_rule_holds WHERE rule_id = ?", (int(rule_id),))
        await db.commit()
    finally:
        await db.close()


async def delete_alert_rule(rule_id: int) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
        await db.commit()
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Alert Suppressions
# ═════════════════════════════════════════════════════════════════════════════


async def create_alert_suppression(
    name: str,
    ends_at: str,
    host_id: int | None = None,
    group_id: int | None = None,
    metric: str = "",
    reason: str = "",
    starts_at: str = "",
    created_by: str = "",
    recurrence: str = "none",
    weekday_mask: int = 0,
) -> int:
    """Add a suppression: ``starts_at``..``ends_at`` (``starts_at`` empty:
    from now), repeated ``recurrence`` (``none``, ``daily``, ``weekly`` on
    the weekdays of ``weekday_mask``, ``monthly``;
    ``netcontrol.maintenance_schedule``)."""
    if recurrence not in RECURRENCES:
        raise ValueError(f"invalid recurrence '{recurrence}'")
    db = await _dbcore.get_db()
    try:
        if starts_at:
            cursor = await db.execute(
                """INSERT INTO alert_suppressions
                   (name, host_id, group_id, metric, reason, starts_at, ends_at,
                    recurrence, weekday_mask, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                (
                    name,
                    host_id,
                    group_id,
                    metric,
                    reason,
                    starts_at,
                    ends_at,
                    recurrence,
                    int(weekday_mask),
                    created_by,
                ),
            )
        else:
            cursor = await db.execute(
                """INSERT INTO alert_suppressions
                   (name, host_id, group_id, metric, reason, starts_at, ends_at,
                    recurrence, weekday_mask, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, datetime('now'), ?, ?, ?, ?, datetime('now'))""",
                (name, host_id, group_id, metric, reason, ends_at, recurrence, int(weekday_mask), created_by),
            )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_alert_suppressions(active_only: bool = False) -> list[dict]:
    """Every suppression row, newest end first; ``active_only``: those not
    over yet (a repeating one never is). Each row has ``is_active``: in
    force now."""
    db = await _dbcore.get_db(read_only=True)
    try:
        where = "WHERE s.ends_at > datetime('now') OR s.recurrence <> 'none'" if active_only else ""
        cursor = await db.execute(
            f"""SELECT s.*, h.hostname, h.ip_address, g.name as group_name
                FROM alert_suppressions s
                LEFT JOIN hosts h ON h.id = s.host_id
                LEFT JOIN inventory_groups g ON g.id = s.group_id
                {where}
                ORDER BY s.ends_at DESC""",  # nosec B608 - fixed fragment
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    now = datetime.now(UTC)
    for r in rows:
        r["is_active"] = _suppression_in_force(r, now)
    return rows


def _suppression_in_force(row: dict, now: datetime) -> bool:
    try:
        return row_active(row, now, start_key="starts_at", end_key="ends_at")
    except KeyError, TypeError, ValueError:
        _LOGGER.debug("alert suppression %s: unreadable times", row.get("id"))
        return False


async def get_active_alert_suppressions() -> list[dict]:
    """The suppressions in force now, as rows ``(host_id, group_id,
    metric)`` for in-memory matching (``maintenance_schedule.suppression_matches``):
    one-shot rows with ``starts_at <= now < ends_at``, repeating rows in an
    occurrence, and the rows an active maintenance window that silences
    alerts stands for (``window_suppression_rows``: those carry
    ``window_id``).

    The monitoring poll loop preloads these once per cycle instead of
    issuing one is_alert_suppressed() query per firing check per host.
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT host_id, group_id, metric FROM alert_suppressions
               WHERE recurrence = 'none' AND starts_at <= datetime('now') AND ends_at > datetime('now')"""
        )
        rows = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            """SELECT id, host_id, group_id, metric, starts_at, ends_at, recurrence, weekday_mask
               FROM alert_suppressions WHERE recurrence <> 'none'"""
        )
        repeating = rows_to_list(await cursor.fetchall())
        windows = await list_monitoring_windows(db)
    finally:
        await db.close()
    now = datetime.now(UTC)
    for r in repeating:
        if _suppression_in_force(r, now):
            rows.append({"host_id": r["host_id"], "group_id": r["group_id"], "metric": r["metric"]})
    for w in windows:
        if not w.get("silence_alerts"):
            continue
        try:
            if row_active(w, now):
                rows.extend(window_suppression_rows(w))
        except KeyError, TypeError, ValueError:
            _LOGGER.debug("maintenance window %s: unreadable times", w.get("id"))
    return rows


async def is_alert_suppressed(
    host_id: int,
    metric: str,
    group_id: int | None = None,
) -> bool:
    """Check if alerts for this host+metric are currently suppressed (a
    suppression or a maintenance window that silences alerts)."""
    return suppression_matches(await get_active_alert_suppressions(), host_id, metric, group_id)


async def delete_alert_suppression(suppression_id: int) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM alert_suppressions WHERE id = ?", (suppression_id,))
        await db.commit()
    finally:
        await db.close()


async def delete_expired_suppressions() -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM alert_suppressions WHERE recurrence = 'none' AND ends_at < datetime('now', '-7 days')",
        )
        await db.commit()
        return cursor.rowcount
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Alert Escalation Queries
# ═════════════════════════════════════════════════════════════════════════════


# Metrics whose alerts are never escalated: they record a state another
# alert already reports (a host unreachable behind one that is down).
NO_ESCALATION_METRICS: tuple[str, ...] = ("host_unreachable",)


async def get_alerts_for_escalation(escalate_after_minutes: int) -> list[dict]:
    """Return unacknowledged, non-escalated alerts older than the escalation
    threshold (never those of ``NO_ESCALATION_METRICS``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        marks = ", ".join("?" for _ in NO_ESCALATION_METRICS)
        cursor = await db.execute(
            f"""SELECT a.*, h.hostname, h.ip_address
               FROM monitoring_alerts a
               LEFT JOIN hosts h ON h.id = a.host_id
               WHERE a.acknowledged = 0
                 AND a.escalated = 0
                 AND a.severity != 'critical'
                 AND a.metric NOT IN ({marks})
                 AND a.created_at < datetime('now', '-' || ? || ' minutes')
               ORDER BY a.created_at ASC""",  # nosec B608 - placeholders only
            (*NO_ESCALATION_METRICS, str(int(escalate_after_minutes))),
        )
        return [_alert_row(row) for row in await cursor.fetchall()]
    finally:
        await db.close()


async def escalate_alert(
    alert_id: int,
    new_severity: str,
    *,
    message: str | None = None,
    value: float | None = None,
    notify: bool = True,
) -> bool:
    """Raise an alert to ``new_severity`` and send its ``escalated`` notice.

    The row is marked escalated (count and time); ``message`` and ``value``,
    when given, replace the alert's (the source's newer text). An alert
    already escalated to that severity is left alone, so two passes (or two
    processes) escalating the same alert change it, and notify, once.
    Returns whether this call escalated it. ``notify=False`` sends no notice.

    The notice goes through the alert-created hook (the notification
    channels) with ``event: escalated``, the new severity (each channel's
    severity floor is checked against it), ``previous_severity`` and the
    owning rule's ``channel_ids``; the channels keep it on the alert's
    notice timeline. Fire-and-forget, after the commit."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            _NOTICE_SELECT,
            (int(alert_id),),
        )
        before = row_to_dict(await cursor.fetchone())
        if not before:
            return False
        cursor = await db.execute(
            """UPDATE monitoring_alerts
               SET severity = ?, escalated = 1,
                   escalation_count = escalation_count + 1,
                   escalated_at = datetime('now'),
                   message = COALESCE(?, message),
                   value = COALESCE(?, value)
               WHERE id = ? AND (severity != ? OR escalated = 0)
               RETURNING id""",
            (new_severity, message, value, int(alert_id), new_severity),
        )
        changed = await cursor.fetchone() is not None
        await db.commit()
    finally:
        await db.close()
    if changed and notify:
        await _notify_escalated(int(alert_id), before, new_severity, message=message, value=value)
    return changed


async def _notify_escalated(
    alert_id: int, before: dict, new_severity: str, *, message: str | None, value: float | None
) -> None:
    """Hand an escalated alert to the alert-created hook as an ``escalated``
    notice. Never raises: a notice must never break an escalation."""
    event = _notice_from_row(alert_id, before)
    event.update(
        {
            "event": "escalated",
            "message": message if message is not None else before.get("message") or "",
            "severity": new_severity,
            "previous_severity": before.get("severity") or "",
            "value": value if value is not None else before.get("value"),
        }
    )
    await _fire_notice(alert_id, event)


# An alert row as a notice is built from (``_notice_from_row``).
_NOTICE_SELECT = """SELECT a.severity, a.host_id, a.rule_id, a.alert_type, a.metric, a.message,
                      a.value, a.threshold, a.dedup_key, a.subject_kind, a.subject_ref,
                      a.subject_name, a.poll_id, a.outage_cause, h.hostname, r.channel_ids
               FROM monitoring_alerts a
               LEFT JOIN hosts h ON h.id = a.host_id
               LEFT JOIN alert_rules r ON r.id = a.rule_id
               WHERE a.id = ?"""


def _notice_from_row(alert_id: int, row: dict) -> dict:
    """The notice of an alert (a ``_NOTICE_SELECT`` row) as the
    notification channels take it; the caller sets ``event``."""
    return {
        "alert_id": alert_id,
        "host_id": row.get("host_id"),
        "hostname": row.get("hostname") or row.get("subject_name") or "",
        "subject_kind": row.get("subject_kind") or "",
        "subject_ref": row.get("subject_ref") or "",
        "subject_name": row.get("subject_name") or "",
        "poll_id": row.get("poll_id"),
        "rule_id": row.get("rule_id"),
        "alert_type": row.get("alert_type") or "",
        "metric": row.get("metric") or "",
        "message": row.get("message") or "",
        "severity": row.get("severity") or "warning",
        "value": row.get("value"),
        "threshold": row.get("threshold"),
        "dedup_key": row.get("dedup_key") or "",
        "channel_ids": row.get("channel_ids") or "",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # The stored JSON text; NULL on an alert with no cause.
        **({"outage_cause": row["outage_cause"]} if row.get("outage_cause") else {}),
    }


async def _fire_notice(alert_id: int, event: dict) -> None:
    """Hand a notice to the alert-created hook. Never raises."""
    if _alert_created_hook is None:
        return
    try:
        await _alert_created_hook(event)
    except Exception as exc:  # noqa: BLE001 - a notice must never break its caller
        _LOGGER.warning("Notice failed for alert %s: %s", alert_id, type(exc).__name__)


async def send_alert_notice(alert_id: int, channel_ids: list[str], extra: dict) -> bool:
    """Send an alert's notice to ``channel_ids`` (not the rule's or the
    default channels) with the fields of ``extra`` (its ``event`` among
    them) through the alert-created hook; each channel's severity floor is
    checked against the alert's severity. An escalation policy step
    (``netcontrol.escalation_policies``). Returns whether the alert exists
    and a channel was named. Never raises on the hook."""
    if not channel_ids:
        return False
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_NOTICE_SELECT, (int(alert_id),))
        row = row_to_dict(await cursor.fetchone())
    finally:
        await db.close()
    if not row:
        return False
    event = _notice_from_row(int(alert_id), row)
    event.update(extra)
    event["channel_ids"] = json.dumps([str(c) for c in channel_ids])
    await _fire_notice(int(alert_id), event)
    return True


async def bulk_acknowledge_alerts(
    alert_ids: list[int],
    acknowledged_by: str,
    *,
    host_ids: Iterable[int] | None = None,
    expires_minutes: int | None = None,
) -> int:
    """Acknowledge multiple open alerts at once. Returns count updated.
    ``host_ids`` acknowledges only the alerts of those hosts (object scope);
    ``expires_minutes`` as ``acknowledge_monitoring_alert``."""
    if not alert_ids:
        return 0
    scope_sql, scope_params = group_ids_condition("host_id", host_ids)
    scope_sql = f" AND {scope_sql}" if scope_sql else ""
    expiry_sql, expiry_params = _ack_expiry_sql(expires_minutes)
    db = await _dbcore.get_db()
    try:
        placeholders = ",".join("?" for _ in alert_ids)
        cursor = await db.execute(
            f"""UPDATE monitoring_alerts
                SET acknowledged = 1, state = 'acknowledged', acknowledged_by = ?,
                    acknowledged_at = datetime('now'), ack_expires_at = {expiry_sql}
                WHERE id IN ({placeholders}) AND acknowledged = 0{scope_sql}""",
            (acknowledged_by, *expiry_params, *alert_ids, *scope_params),
        )
        await db.commit()
        return cursor.rowcount
    finally:
        await db.close()


async def acknowledge_matching_alerts(
    acknowledged_by: str,
    *,
    host_id: int | None = None,
    severity: str | None = None,
    search: str = "",
    metric: str | None = None,
    source: str = "",
    group_ids: Iterable[int] | None = None,
    rule_id: int | None = None,
    owner: str | None = None,
    expires_minutes: int | None = None,
    dedup_key: str = "",
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
    group_by: str = "",
    group_key: str = "",
) -> tuple[int, int | None]:
    """Acknowledge every unacknowledged alert ``get_monitoring_alerts``
    lists with these filters, on every page (``_alerts_where``, so the list,
    its count and this update agree on what matches); ``group_ids`` keeps
    the alerts of hosts in those inventory groups (object scope);
    ``expires_minutes`` as ``acknowledge_monitoring_alert``. Returns how
    many were acknowledged and the id to undo it by (None: none)."""
    where, params = _alerts_where(
        host_id,
        False,
        severity,
        group_ids,
        search,
        metric,
        None,
        None,
        source,
        rule_id=rule_id,
        owner=owner,
        dedup_key=dedup_key,
        subject_kind=subject_kind,
        subject_ref=subject_ref,
        dedup_keys=dedup_keys,
        group_by=group_by,
        group_key=group_key,
    )
    expiry_sql, expiry_params = _ack_expiry_sql(expires_minutes)
    db = await _dbcore.get_db()
    try:
        result = await record_bulk_change(
            db,
            "acknowledge",
            acknowledged_by,
            matching=f"""acknowledged = 0 AND id IN (
                SELECT a.id FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE {where})""",  # nosec B608 - fixed clauses, placeholders only
            params=params,
            set_sql=f"""acknowledged = 1, state = 'acknowledged', acknowledged_by = ?,
                acknowledged_at = datetime('now'), ack_expires_at = {expiry_sql}""",
            set_params=(acknowledged_by, *expiry_params),
        )
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


def _resolvable_where(
    state: str,
    *,
    host_id: int | None = None,
    severity: str | None = None,
    search: str = "",
    metric: str | None = None,
    source: str = "",
    group_ids: Iterable[int] | None = None,
    rule_id: int | None = None,
    owner: str | None = None,
    dedup_key: str = "",
    subject_kind: str = "",
    subject_ref: str = "",
    dedup_keys: Iterable[str] | None = None,
    max_id: int | None = None,
    group_by: str = "",
    group_key: str = "",
) -> tuple[str, list]:
    """``_alerts_where`` for the alerts a resolve may change: those the list's
    filters match whose state is not ``resolved``. ``state`` is the list's
    state filter ('' : every state)."""
    return _alerts_where(
        host_id,
        None,
        severity,
        group_ids,
        search,
        metric,
        source=source,
        state=state or "unresolved",
        rule_id=rule_id,
        owner=owner,
        dedup_key=dedup_key,
        subject_kind=subject_kind,
        subject_ref=subject_ref,
        dedup_keys=dedup_keys,
        max_id=max_id,
        group_by=group_by,
        group_key=group_key,
    )


async def count_resolvable_alerts(state: str = "", **filters: Any) -> tuple[int, int]:
    """How many alerts ``resolve_matching_alerts`` would resolve with these
    filters, and the newest of their ids (0: none), to pass to it as
    ``max_id`` so alerts raised meanwhile are left alone."""
    where, params = _resolvable_where(state, **filters)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT COUNT(*) AS n, COALESCE(MAX(a.id), 0) AS newest FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE ({where}) AND a.state <> 'resolved'""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        row = row_to_dict(await cursor.fetchone())
        return int(row["n"]), int(row["newest"])
    finally:
        await db.close()


async def resolve_matching_alerts(resolved_by: str, state: str = "", **filters: Any) -> tuple[int, int | None]:
    """``resolve_alerts_by_operator`` for every alert the list's filters
    match, on every page, in one statement (``_resolvable_where``; ``group_ids``
    keeps the alerts of hosts in those inventory groups). Returns how many
    were resolved and the id to undo it by (None: none)."""
    where, params = _resolvable_where(state, **filters)
    # Checked again on the row itself: one that someone else resolved or
    # acknowledged while this ran is left as they set it.
    state_sql = "state = ?" if state in ("open", "acknowledged") else "state <> 'resolved'"
    state_params = (state,) if state in ("open", "acknowledged") else ()
    db = await _dbcore.get_db()
    try:
        result = await record_bulk_change(
            db,
            "resolve",
            resolved_by,
            matching=f"""{state_sql} AND id IN (
                SELECT a.id FROM monitoring_alerts a
                LEFT JOIN hosts h ON h.id = a.host_id
                WHERE {where})""",  # nosec B608 - fixed clauses, placeholders only
            params=(*state_params, *params),
            set_sql=_OPERATOR_RESOLVE_SET,
            set_params=(resolved_by, resolved_by),
        )
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# ── SLA Targets ──────────────────────────────────────────────────────────────

# The metrics an SLA target can track, and the rollup rows written for them.
SLA_METRIC_NAMES = ("uptime", "latency", "jitter", "packet_loss")

# Worst first: a host's SLA status is the worst status of its targets.
_SLA_STATUS_RANK = {"breach": 3, "warn": 2, "met": 1, "no_data": 0}


async def get_sla_targets(
    host_id: int | None = None,
    group_id: int | None = None,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        where = ["1=1"]
        params: list = []
        if host_id is not None:
            where.append("t.host_id = ?")
            params.append(host_id)
        if group_id is not None:
            where.append("t.group_id = ?")
            params.append(group_id)
        cursor = await db.execute(
            f"""SELECT t.*,
                       h.hostname AS host_name,
                       g.name AS group_name
                FROM sla_targets t
                LEFT JOIN hosts h ON h.id = t.host_id
                LEFT JOIN inventory_groups g ON g.id = t.group_id
                WHERE {" AND ".join(where)}
                ORDER BY t.name""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_sla_target(target_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT t.*, h.hostname AS host_name, g.name AS group_name
               FROM sla_targets t
               LEFT JOIN hosts h ON h.id = t.host_id
               LEFT JOIN inventory_groups g ON g.id = t.group_id
               WHERE t.id = ?""",
            (target_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def create_sla_target(
    name: str,
    metric: str,
    target_value: float,
    warning_value: float,
    host_id: int | None = None,
    group_id: int | None = None,
    created_by: str = "",
    window_days: int = 30,
    *,
    provider: str = "",
    org_ref: int | None = None,
    entity_type: str = "",
    entity_id: str = "",
) -> int:
    """Create an SLA target. With ``provider`` it applies to the tracked
    topology entities of that provider (narrowed by ``org_ref``,
    ``entity_type`` and ``entity_id`` when set) instead of inventory hosts."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO sla_targets
               (name, metric, target_value, warning_value, host_id, group_id, created_by, window_days,
                provider, org_ref, entity_type, entity_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name,
                metric,
                target_value,
                warning_value,
                host_id,
                group_id,
                created_by,
                window_days,
                provider,
                org_ref,
                entity_type,
                entity_id,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def update_sla_target(target_id: int, **kwargs) -> None:
    allowed = {
        "name",
        "metric",
        "target_value",
        "warning_value",
        "enabled",
        "host_id",
        "group_id",
        "window_days",
        "provider",
        "org_ref",
        "entity_type",
        "entity_id",
    }
    fields = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not fields:
        return
    fields["updated_at"] = datetime.now(UTC).isoformat()
    sets = [f"{k} = ?" for k in fields]
    sql, sql_params = _safe_dynamic_update("sla_targets", sets, list(fields.values()), "id = ?", target_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, sql_params)
        await db.commit()
    finally:
        await db.close()


async def delete_sla_target(target_id: int) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM sla_targets WHERE id = ?", (target_id,))
        await db.commit()
    finally:
        await db.close()


# ── SLA windows: raw polls + hourly/daily rollups ────────────────────────────
#
# Raw ``monitoring_polls`` are purged after ``retention_days`` (default 30),
# so a longer SLA window cannot be computed from them. The SLA rollup job
# (``rollup_sla_metrics``) writes one ``sla_metrics`` row per host, metric and
# completed hour, then one per completed day from the hourly rows. Each row
# carries the sums needed to recombine it exactly:
#
#   uptime       sample_count = polls,            sum_value = ok polls
#   latency      sample_count = response samples, sum_value = sum, sum_sq = sum of squares
#   jitter       same sums as latency; value = population stddev of the hour/day
#   packet_loss  sample_count = loss samples,     sum_value = sum
#
# A window [now - days, now) is then read as: daily rows for the whole days up
# to the daily watermark (the end of the last daily rollup), hourly rows for
# the hours after that (and for the partial first day) up to the hourly
# watermark, and raw polls for the rest (the partial first hour and the hours
# not rolled up yet). Without rollups this is the raw-poll computation.

_SLA_TS_FORMAT = "%Y-%m-%d %H:%M:%S"
# Hours (and days) before the watermark that a rollup pass re-reads. Rows that
# exist are kept (ON CONFLICT DO NOTHING); this only fills a period a host
# had no row for, e.g. polls committed just after the previous pass.
_SLA_HOURLY_LOOKBACK = timedelta(hours=2)
_SLA_DAILY_LOOKBACK = timedelta(days=1)


def _sla_ts(dt: datetime) -> str:
    return dt.strftime(_SLA_TS_FORMAT)


def _sla_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def _sla_parse_ts(value: str) -> datetime:
    return datetime.strptime(value[:19], _SLA_TS_FORMAT).replace(tzinfo=UTC)


def _ceil_hour(dt: datetime) -> datetime:
    floor = dt.replace(minute=0, second=0, microsecond=0)
    return floor if floor == dt else floor + timedelta(hours=1)


def _ceil_day(dt: datetime) -> datetime:
    floor = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return floor if floor == dt else floor + timedelta(days=1)


async def _sla_watermark(db, time_window: str) -> str | None:
    """End of the newest ``time_window`` rollup period (all hosts are rolled
    up together, so every period before it is complete)."""
    cursor = await db.execute(
        "SELECT MAX(period_end) FROM sla_metrics WHERE time_window = ?",
        (time_window,),
    )
    row = await cursor.fetchone()
    return row[0] if row and row[0] else None


async def _sla_host_aggregates(
    db,
    days: int,
    now: datetime,
    *,
    host_id: int | None = None,
    group_id: int | None = None,
    by_day: bool = False,
    group_ids: Iterable[int] | None = None,
) -> tuple[list[dict], str, str]:
    """Per-host (and per-day with ``by_day``) poll counts and sums over the
    window ``[now - days, now)``, combining raw polls and rollups (see the
    comment above); ``group_ids`` keeps the hosts of those inventory groups
    (object scope). Returns ``(rows, window_start, window_end)``."""
    hourly_mark = await _sla_watermark(db, "hourly")
    daily_mark = await _sla_watermark(db, "daily")
    start = now - timedelta(days=days)
    start_s = _sla_ts(start)
    start_hour = _sla_ts(_ceil_hour(start))
    start_day = _sla_ts(_ceil_day(start))
    # Raw polls: the partial first hour, then everything after the hourly
    # watermark (everything at all when nothing is rolled up yet).
    raw_from = max(hourly_mark, start_hour) if hourly_mark else start_s
    # Hourly rows: the partial first day, then the hours after the daily
    # watermark; daily rows cover the whole days in between.
    hourly_after = max(daily_mark, start_day) if daily_mark else start_day

    raw_filter = ""
    roll_filter = ""
    filter_params: list = []
    if host_id is not None:
        raw_filter += " AND p.host_id = ?"
        roll_filter += " AND m.host_id = ?"
        filter_params.append(host_id)
    if group_id is not None:
        raw_filter += " AND p.host_id IN (SELECT id FROM hosts WHERE group_id = ?)"
        roll_filter += " AND m.host_id IN (SELECT id FROM hosts WHERE group_id = ?)"
        filter_params.append(group_id)

    raw_day = "substr(p.polled_at, 1, 10) AS day," if by_day else ""
    raw_day_group = ", substr(p.polled_at, 1, 10)" if by_day else ""
    roll_day = "substr(m.period_start, 1, 10) AS day," if by_day else ""
    roll_day_group = ", substr(m.period_start, 1, 10)" if by_day else ""
    outer_day = "x.day," if by_day else ""
    outer_day_group = ", x.day" if by_day else ""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    # Only the hosts polled now: a host set to ``source`` or ``off`` has no
    # inventory SLA (a source host's is its entity's).
    outer_where = f"WHERE {POLLED_HOST_SQL}" + (f" AND {scope_sql}" if scope_sql else "")

    cursor = await db.execute(
        f"""SELECT h.id AS host_id, h.hostname, h.ip_address, h.group_id, {outer_day}
                   SUM(x.total) AS total_polls,
                   SUM(x.ok) AS ok_polls,
                   SUM(x.rt_n) AS rt_n,
                   SUM(x.rt_sum) AS rt_sum,
                   SUM(x.rt_sq) AS rt_sq,
                   SUM(x.pl_n) AS pl_n,
                   SUM(x.pl_sum) AS pl_sum
            FROM (
                SELECT p.host_id, {raw_day}
                       COUNT(*) AS total,
                       SUM(CASE WHEN p.poll_status = 'ok' THEN 1 ELSE 0 END) AS ok,
                       COUNT(p.response_time_ms) AS rt_n,
                       COALESCE(SUM(p.response_time_ms), 0) AS rt_sum,
                       COALESCE(SUM(p.response_time_ms * p.response_time_ms), 0) AS rt_sq,
                       COUNT(p.packet_loss_pct) AS pl_n,
                       COALESCE(SUM(p.packet_loss_pct), 0) AS pl_sum
                FROM monitoring_polls p
                WHERE p.polled_at >= ? AND (p.polled_at < ? OR p.polled_at >= ?){raw_filter}
                GROUP BY p.host_id{raw_day_group}
                UNION ALL
                SELECT m.host_id, {roll_day}
                       SUM(CASE WHEN m.metric = 'uptime' THEN m.sample_count ELSE 0 END) AS total,
                       SUM(CASE WHEN m.metric = 'uptime' THEN m.sum_value ELSE 0 END) AS ok,
                       SUM(CASE WHEN m.metric = 'latency' THEN m.sample_count ELSE 0 END) AS rt_n,
                       SUM(CASE WHEN m.metric = 'latency' THEN m.sum_value ELSE 0 END) AS rt_sum,
                       SUM(CASE WHEN m.metric = 'latency' THEN m.sum_sq ELSE 0 END) AS rt_sq,
                       SUM(CASE WHEN m.metric = 'packet_loss' THEN m.sample_count ELSE 0 END) AS pl_n,
                       SUM(CASE WHEN m.metric = 'packet_loss' THEN m.sum_value ELSE 0 END) AS pl_sum
                FROM sla_metrics m
                WHERE m.metric IN ('uptime', 'latency', 'packet_loss')
                  AND ((m.time_window = 'hourly' AND m.period_start >= ? AND m.period_end <= ?
                        AND (m.period_start < ? OR m.period_start >= ?))
                    OR (m.time_window = 'daily' AND m.period_start >= ? AND m.period_end <= ?)){roll_filter}
                GROUP BY m.host_id{roll_day_group}
            ) x
            JOIN hosts h ON h.id = x.host_id
            {outer_where}
            GROUP BY h.id{outer_day_group}
            HAVING SUM(x.total) > 0
            ORDER BY h.hostname{outer_day_group}""",
        (
            start_s,
            start_hour,
            raw_from,
            *filter_params,
            start_hour,
            hourly_mark or "",
            start_day,
            hourly_after,
            start_day,
            daily_mark or "",
            *filter_params,
            *scope_params,
        ),
    )
    return rows_to_list(await cursor.fetchall()), start_s, _sla_ts(now)


def _sla_values(r: dict, uptime: dict | None = None) -> dict:
    """Uptime %, mean latency, jitter (population stddev of the response
    time across the polls) and mean packet loss from one aggregate row's
    counts and sums. ``uptime``: the host's time-weighted uptime over the
    window (``_sla_uptime``); its ``uptime_pct`` is the SLA uptime (the
    Availability summary's figure), with ``down_seconds`` and
    ``unknown_seconds`` (time with no state, left out) and
    ``maintenance_seconds`` (maintenance windows left out of SLA). Without it the
    uptime is unknown (``None``); the poll counts are kept either way."""
    total = int(r.get("total_polls") or 0)
    ok = int(round(float(r.get("ok_polls") or 0)))
    rt_n = int(r.get("rt_n") or 0)
    pl_n = int(r.get("pl_n") or 0)
    latency = jitter = packet_loss = None
    if rt_n:
        mean = float(r.get("rt_sum") or 0) / rt_n
        variance = float(r.get("rt_sq") or 0) / rt_n - mean * mean
        latency = round(mean, 2)
        jitter = round(max(0.0, variance) ** 0.5, 2)
    if pl_n:
        packet_loss = round(float(r.get("pl_sum") or 0) / pl_n, 2)
    return {
        "total_polls": total,
        "ok_polls": ok,
        "uptime_pct": uptime.get("uptime_pct") if uptime else None,
        "down_seconds": uptime.get("down_seconds") if uptime else None,
        "unknown_seconds": uptime.get("unknown_seconds") if uptime else None,
        "maintenance_seconds": uptime.get("maintenance_seconds") if uptime else None,
        "avg_latency_ms": latency,
        "jitter_ms": jitter,
        "avg_packet_loss_pct": packet_loss,
        "latency_samples": rt_n,
        "packet_loss_samples": pl_n,
    }


async def _sla_uptime(db, rows: list[dict], window_start: str, window_end: str) -> dict[int, dict]:
    """The time-weighted uptime (``routes.db.metrics.get_host_uptime``'s
    figure) of each host of ``rows`` over ``[window_start, window_end)``."""
    ids = sorted({int(r["host_id"]) for r in rows})
    before, inside, excluded = await host_state_history(db, window_start, window_end, ids)
    return {h: host_uptime_from_history(h, before, inside, window_start, window_end, excluded=excluded) for h in ids}


async def get_sla_host_metrics(
    days: int = 30,
    *,
    now: datetime | None = None,
    host_id: int | None = None,
    group_id: int | None = None,
) -> dict:
    """SLA values of every host with data in the window ``[now - days, now)``:
    ``{"window_start", "window_end", "hosts": {host_id: values}}``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        rows, window_start, window_end = await _sla_host_aggregates(
            db, days, _sla_now(now), host_id=host_id, group_id=group_id
        )
        uptime = await _sla_uptime(db, rows, window_start, window_end)
    finally:
        await db.close()
    return {
        "window_start": window_start,
        "window_end": window_end,
        "hosts": {
            int(r["host_id"]): {**_sla_values(r, uptime.get(int(r["host_id"]))), "hostname": r["hostname"]}
            for r in rows
        },
    }


# ── SLA Summary & Host Detail ────────────────────────────────────────────────


def _worst_sla_status(statuses: list[str]) -> str | None:
    if not statuses:
        return None
    return max(statuses, key=lambda s: _SLA_STATUS_RANK.get(s, 0))


async def _sla_compliance(db, host_filter: str, params: tuple) -> tuple[dict[int, str | None], dict]:
    """The latest target evaluation per host (worst status across its
    targets) and the compliance counts over them: hosts per worst status,
    ``hosts`` (with an evaluated target) and the newest ``evaluated_at``.
    ``host_filter`` is ``" AND ..."`` on the ``hosts h`` columns."""
    cursor = await db.execute(
        f"""SELECT s.host_id, s.status, s.evaluated_at
            FROM sla_target_status s
            JOIN hosts h ON h.id = s.host_id
            WHERE 1=1 {host_filter}""",  # nosec B608 - fixed SQL, placeholders only
        params,
    )
    host_statuses: dict[int, list[str]] = {}
    evaluated_at = None
    for srow in rows_to_list(await cursor.fetchall()):
        host_statuses.setdefault(int(srow["host_id"]), []).append(srow["status"])
        if srow["evaluated_at"] and (evaluated_at is None or srow["evaluated_at"] > evaluated_at):
            evaluated_at = srow["evaluated_at"]
    worst_by_host = {hid: _worst_sla_status(sts) for hid, sts in host_statuses.items()}
    compliance: dict = {"met": 0, "warn": 0, "breach": 0, "no_data": 0}
    for status in worst_by_host.values():
        if status in compliance:
            compliance[status] += 1
    return worst_by_host, {**compliance, "hosts": len(worst_by_host), "evaluated_at": evaluated_at}


async def count_sla_compliance(*, group_ids: Iterable[int] | None = None) -> dict:
    """The ``compliance`` of ``get_sla_summary`` alone (hosts per worst SLA
    status, from the stored evaluations), without its poll aggregates;
    ``group_ids`` keeps the hosts of those inventory groups (object scope)."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        _worst, compliance = await _sla_compliance(db, f"AND {scope_sql}" if scope_sql else "", tuple(scope_params))
        return compliance
    finally:
        await db.close()


# When an alert ended, for MTTR: its clear time, or, for an alert no source
# clears (``auto_clear`` 0), the acknowledgement that closed it. A held alert
# (acknowledged, still going on) has not ended.
_ALERT_ENDED_AT_SQL = (
    "CASE WHEN a.cleared_at IS NOT NULL THEN a.cleared_at "
    "WHEN a.acknowledged = 1 AND a.auto_clear = 0 THEN a.acknowledged_at END"
)


def _alert_response_columns() -> str:
    """The SELECT columns of the alert response times of a period, over
    ``monitoring_alerts a``: ``avg_mttr_minutes`` (alert to its end),
    ``avg_mtta_minutes`` (alert to an operator's acknowledgement; an
    automatic resolve is no acknowledgement), ``resolved_alerts`` (ended)
    and ``total_alerts``."""
    mttr = _dbcore._minutes_between_expr(_ALERT_ENDED_AT_SQL, "a.created_at")
    mtta = _dbcore._minutes_between_expr("a.acknowledged_at", "a.created_at")
    operator_ack = (
        f"a.acknowledged = 1 AND a.acknowledged_at IS NOT NULL AND a.acknowledged_by NOT LIKE '{AUTO_RESOLVED}%'"
    )
    return f"""AVG(CASE WHEN ({_ALERT_ENDED_AT_SQL}) IS NOT NULL THEN {mttr} END) AS avg_mttr_minutes,
               AVG(CASE WHEN {operator_ack} THEN {mtta} END) AS avg_mtta_minutes,
               COUNT(CASE WHEN ({_ALERT_ENDED_AT_SQL}) IS NOT NULL THEN 1 END) AS resolved_alerts,
               COUNT(*) AS total_alerts"""


def _minutes(value: Any) -> float | None:
    return round(float(value), 1) if value is not None else None


async def get_sla_summary(
    group_id: int | None = None,
    days: int = 30,
    now: datetime | None = None,
    *,
    group_ids: Iterable[int] | None = None,
) -> dict:
    """SLA summary over the last ``days``: raw polls combined with the SLA
    rollups (so windows longer than the poll retention are complete), with
    the latest server-side target evaluation per host. ``group_ids`` keeps
    the hosts of those inventory groups (object scope)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        group_filter = ""
        params: list = [days]
        if group_id is not None:
            group_filter = "AND h.group_id = ?"
            params.append(group_id)
        scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
        if scope_sql:
            group_filter += f" AND {scope_sql}"
            params.extend(scope_params)

        rows, window_start, window_end = await _sla_host_aggregates(
            db, days, _sla_now(now), group_id=group_id, group_ids=group_ids
        )
        uptime = await _sla_uptime(db, rows, window_start, window_end)

        worst_by_host, compliance = await _sla_compliance(db, group_filter, tuple(params[1:]))

        hosts = []
        uptimes: list[float] = []
        total_latency = 0.0
        total_packet_loss = 0.0
        latency_count = 0
        pkt_count = 0

        for r in rows:
            values = _sla_values(r, uptime.get(int(r["host_id"])))
            uptime_pct = values["uptime_pct"]
            lat = values["avg_latency_ms"]
            pkt = values["avg_packet_loss_pct"]
            if uptime_pct is not None:
                uptimes.append(uptime_pct)
            if lat is not None:
                total_latency += lat
                latency_count += 1
            if pkt is not None:
                total_packet_loss += pkt
                pkt_count += 1

            hosts.append(
                {
                    "host_id": r["host_id"],
                    "hostname": r["hostname"],
                    "ip_address": r["ip_address"],
                    "group_id": r["group_id"],
                    "total_polls": values["total_polls"],
                    "ok_polls": values["ok_polls"],
                    "uptime_pct": uptime_pct,
                    "down_seconds": values["down_seconds"],
                    "unknown_seconds": values["unknown_seconds"],
                    "avg_latency_ms": lat,
                    "avg_packet_loss_pct": pkt,
                    "jitter_ms": values["jitter_ms"],
                    "sla_status": worst_by_host.get(int(r["host_id"])),
                }
            )

        # MTTR / MTTA / MTTD from alerts
        cursor = await db.execute(
            f"""SELECT {_alert_response_columns()}
                FROM monitoring_alerts a
                JOIN hosts h ON h.id = a.host_id
                WHERE a.created_at >= datetime('now', '-' || ? || ' days')
                {group_filter}""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        alert_row = await cursor.fetchone()
        mttr = _minutes(alert_row[0]) if alert_row else None
        mtta = _minutes(alert_row[1]) if alert_row else None
        resolved_alerts = alert_row[2] if alert_row else 0
        total_alerts = alert_row[3] if alert_row else 0

        # MTTD: time from first failed poll to alert creation
        mttd_earlier = (
            "COALESCE("
            "(SELECT MIN(p2.polled_at) FROM monitoring_polls p2 "
            "WHERE p2.host_id = a.host_id AND p2.poll_status = 'error' "
            "AND p2.polled_at <= a.created_at "
            "AND p2.polled_at >= datetime(a.created_at, '-1 day')), "
            "a.created_at)"
        )
        mttd_expr = _dbcore._minutes_between_expr("a.created_at", mttd_earlier)
        cursor = await db.execute(
            f"""SELECT AVG({mttd_expr}) AS avg_mttd_minutes
                FROM monitoring_alerts a
                JOIN hosts h ON h.id = a.host_id
                WHERE a.created_at >= datetime('now', '-' || ? || ' days')
                {group_filter}""",
            tuple(params),
        )
        mttd_row = await cursor.fetchone()
        mttd = round(mttd_row[0], 1) if mttd_row and mttd_row[0] is not None else None

        avg_jitter_vals = [h["jitter_ms"] for h in hosts if h["jitter_ms"] is not None]
        avg_jitter = round(sum(avg_jitter_vals) / len(avg_jitter_vals), 2) if avg_jitter_vals else None

        return {
            "period_days": days,
            "host_count": len(hosts),
            "avg_uptime_pct": round(sum(uptimes) / len(uptimes), 3) if uptimes else None,
            "avg_latency_ms": round(total_latency / latency_count, 2) if latency_count else None,
            "avg_jitter_ms": avg_jitter,
            "avg_packet_loss_pct": round(total_packet_loss / pkt_count, 2) if pkt_count else None,
            "mttr_minutes": mttr,
            "mtta_minutes": mtta,
            "mttd_minutes": mttd,
            "total_alerts": total_alerts,
            "resolved_alerts": resolved_alerts,
            "compliance": compliance,
            "hosts": hosts,
        }
    finally:
        await db.close()


async def get_sla_host_detail(
    host_id: int,
    days: int = 30,
    now: datetime | None = None,
) -> dict:
    """Detailed SLA metrics for a single host over time (one point per day,
    from raw polls and the SLA rollups)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        rows, window_start, window_end = await _sla_host_aggregates(
            db, days, _sla_now(now), host_id=host_id, by_day=True
        )
        before, inside, excluded = await host_state_history(db, window_start, window_end, [host_id])
        opening = before.get(host_id, "unknown")
        changes = inside.get(host_id, [])
        daily = []
        for r in rows:
            # The day's time-weighted uptime: the part of the day inside the
            # window, opening with the state the host was in at its start.
            day_start = max(f"{r['day']} 00:00:00", window_start)
            day_end = min(_sla_ts(_sla_parse_ts(f"{r['day']} 00:00:00") + timedelta(days=1)), window_end)
            day_before = {host_id: next((st for at, st in reversed(changes) if at < day_start), opening)}
            day_inside = {host_id: [(at, st) for at, st in changes if day_start <= at < day_end]}
            values = _sla_values(
                r, host_uptime_from_history(host_id, day_before, day_inside, day_start, day_end, excluded=excluded)
            )
            daily.append(
                {
                    "day": r["day"],
                    "uptime_pct": values["uptime_pct"],
                    "unknown_seconds": values["unknown_seconds"],
                    "maintenance_seconds": values["maintenance_seconds"],
                    "avg_latency_ms": values["avg_latency_ms"],
                    "avg_packet_loss_pct": values["avg_packet_loss_pct"],
                    "jitter_ms": values["jitter_ms"],
                    "total_polls": values["total_polls"],
                    "ok_polls": values["ok_polls"],
                }
            )

        # MTTR / MTTA for this host
        cursor = await db.execute(
            f"""SELECT {_alert_response_columns()}
               FROM monitoring_alerts a
               WHERE a.host_id = ?
                 AND a.created_at >= datetime('now', '-' || ? || ' days')""",  # nosec B608 - fixed columns
            (host_id, days),
        )
        ar = await cursor.fetchone()

        # Host info
        cursor = await db.execute(
            "SELECT hostname, ip_address, device_type, group_id FROM hosts WHERE id = ?",
            (host_id,),
        )
        host_row = await cursor.fetchone()

        return {
            "host_id": host_id,
            "hostname": host_row[0] if host_row else "",
            "ip_address": host_row[1] if host_row else "",
            "device_type": host_row[2] if host_row else "",
            "group_id": host_row[3] if host_row else None,
            "period_days": days,
            "daily": daily,
            "mttr_minutes": _minutes(ar[0]) if ar else None,
            "mtta_minutes": _minutes(ar[1]) if ar else None,
            "resolved_alerts": ar[2] if ar else 0,
            "total_alerts": ar[3] if ar else 0,
        }
    finally:
        await db.close()


# ── SLA Rollups ──────────────────────────────────────────────────────────────

# One row per host, metric and completed hour of raw polls. ``to_char`` of the
# truncated hour writes the same ``YYYY-MM-DD HH:MM:SS`` text the window
# reader compares against (the session time zone is UTC).
_SLA_HOURLY_ROLLUP_SQL = """
INSERT INTO sla_metrics
    (host_id, metric, time_window, value, sample_count, sum_value, sum_sq, period_start, period_end)
SELECT a.host_id, m.metric, 'hourly',
       CASE m.metric
           WHEN 'uptime' THEN 100.0 * a.ok / a.total
           WHEN 'latency' THEN a.rt_sum / a.rt_n
           WHEN 'jitter' THEN sqrt(GREATEST(0, a.rt_sq / a.rt_n - (a.rt_sum / a.rt_n) * (a.rt_sum / a.rt_n)))
           ELSE a.pl_sum / a.pl_n
       END,
       CASE m.metric WHEN 'uptime' THEN a.total WHEN 'packet_loss' THEN a.pl_n ELSE a.rt_n END,
       CASE m.metric WHEN 'uptime' THEN a.ok WHEN 'packet_loss' THEN a.pl_sum ELSE a.rt_sum END,
       CASE WHEN m.metric IN ('latency', 'jitter') THEN a.rt_sq ELSE 0 END,
       a.period_start, a.period_end
FROM (
    SELECT p.host_id,
           to_char(date_trunc('hour', p.polled_at::timestamptz), 'YYYY-MM-DD HH24:MI:SS') AS period_start,
           to_char(date_trunc('hour', p.polled_at::timestamptz) + INTERVAL '1 hour', 'YYYY-MM-DD HH24:MI:SS')
               AS period_end,
           COUNT(*) AS total,
           SUM(CASE WHEN p.poll_status = 'ok' THEN 1 ELSE 0 END) AS ok,
           COUNT(p.response_time_ms) AS rt_n,
           COALESCE(SUM(p.response_time_ms), 0) AS rt_sum,
           COALESCE(SUM(p.response_time_ms * p.response_time_ms), 0) AS rt_sq,
           COUNT(p.packet_loss_pct) AS pl_n,
           COALESCE(SUM(p.packet_loss_pct), 0) AS pl_sum
    FROM monitoring_polls p
    WHERE p.polled_at >= ? AND p.polled_at < ?
    GROUP BY p.host_id, 2, 3
) a
CROSS JOIN (VALUES ('uptime'), ('latency'), ('jitter'), ('packet_loss')) AS m (metric)
WHERE m.metric = 'uptime'
   OR (m.metric IN ('latency', 'jitter') AND a.rt_n > 0)
   OR (m.metric = 'packet_loss' AND a.pl_n > 0)
ON CONFLICT (host_id, metric, time_window, period_start) DO NOTHING
"""

# One row per host, metric and completed day, recombined from the hourly rows.
_SLA_DAILY_ROLLUP_SQL = """
INSERT INTO sla_metrics
    (host_id, metric, time_window, value, sample_count, sum_value, sum_sq, period_start, period_end)
SELECT d.host_id, d.metric, 'daily',
       CASE d.metric
           WHEN 'uptime' THEN 100.0 * d.s / d.n
           WHEN 'jitter' THEN sqrt(GREATEST(0, d.q / d.n - (d.s / d.n) * (d.s / d.n)))
           ELSE d.s / d.n
       END,
       d.n, d.s, d.q,
       d.day || ' 00:00:00',
       to_char(d.day::date + 1, 'YYYY-MM-DD') || ' 00:00:00'
FROM (
    SELECT host_id, metric, substr(period_start, 1, 10) AS day,
           SUM(sample_count) AS n, SUM(sum_value) AS s, SUM(sum_sq) AS q
    FROM sla_metrics
    WHERE time_window = 'hourly' AND period_start >= ? AND period_start < ?
    GROUP BY host_id, metric, substr(period_start, 1, 10)
) d
WHERE d.n > 0
ON CONFLICT (host_id, metric, time_window, period_start) DO NOTHING
"""


async def rollup_sla_metrics(now: datetime | None = None) -> dict:
    """Write the SLA rollups for every completed hour and day not rolled up
    yet. Idempotent: a (host, metric, window, period_start) is never written
    twice. The first pass rolls up every raw poll still retained."""
    current = _sla_now(now)
    hour_end = current.replace(minute=0, second=0, microsecond=0)
    day_end = current.replace(hour=0, minute=0, second=0, microsecond=0)
    db = await _dbcore.get_db()
    try:
        mark = await _sla_watermark(db, "hourly")
        hourly_from = _sla_ts(min(_sla_parse_ts(mark) - _SLA_HOURLY_LOOKBACK, hour_end)) if mark else ""
        cursor = await db.execute(_SLA_HOURLY_ROLLUP_SQL, (hourly_from, _sla_ts(hour_end)))
        hourly = cursor.rowcount

        mark = await _sla_watermark(db, "daily")
        daily_from = _sla_ts(min(_sla_parse_ts(mark) - _SLA_DAILY_LOOKBACK, day_end)) if mark else ""
        cursor = await db.execute(_SLA_DAILY_ROLLUP_SQL, (daily_from, _sla_ts(day_end)))
        daily = cursor.rowcount
        await db.commit()
    finally:
        await db.close()
    return {"hourly_rows": hourly, "daily_rows": daily}


async def delete_old_sla_metrics(retention_days: int) -> int:
    """Drop SLA rollups (and SLA status history) older than ``retention_days``.
    Returns the number of rollup rows deleted."""
    deleted = await _dbcore.chunked_delete(
        "sla_metrics",
        "period_start < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )
    await _dbcore.chunked_delete(
        "sla_target_status_history",
        "evaluated_at < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )
    return deleted


async def delete_old_availability_transitions(retention_days: int) -> int:
    """Drop availability transitions older than ``retention_days``, except
    the newest of those per (host, entity type, entity). That row carries
    the entity's current state (``get_last_availability_states``) and the
    state an availability window opens with (the reports read the newest
    transition before the window), so it is kept however old. Returns the
    number of rows deleted."""
    return await _dbcore.chunked_delete(
        "availability_transitions",
        "transition_at < datetime('now', '-' || ? || ' days')"
        " AND EXISTS (SELECT 1 FROM availability_transitions n"
        " WHERE n.host_id = availability_transitions.host_id"
        " AND n.entity_type = availability_transitions.entity_type"
        " AND n.entity_id = availability_transitions.entity_id"
        " AND n.id > availability_transitions.id"
        " AND n.transition_at < datetime('now', '-' || ? || ' days'))",
        (retention_days, retention_days),
    )


# ── SLA Target Evaluation ────────────────────────────────────────────────────


async def get_sla_target_hosts(host_id: int | None = None, group_id: int | None = None) -> list[dict]:
    """The hosts a target scoped to ``host_id`` / ``group_id`` applies to: the
    host, every host of the group and of its sub-groups, or (neither set)
    every host. Only the hosts polled now (monitoring mode ``full`` or
    ``ping``): a ``source`` or ``off`` host is not evaluated, so it raises
    no "no data" status."""
    if host_id is not None:
        where, params = "h.id = ?", (host_id,)
    elif group_id is not None:
        where, params = f"h.group_id IN {_GROUP_SUBTREE_SQL}", (group_id,)
    else:
        where, params = "1=1", ()
    where = f"{where} AND {POLLED_HOST_SQL}"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT h.id AS host_id, h.hostname, h.group_id FROM hosts h WHERE {where} ORDER BY h.hostname",
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


_SLA_STATUS_COLUMNS = (
    "target_id",
    "host_id",
    "metric",
    "value",
    "target_value",
    "warning_value",
    "status",
    "sample_count",
    "window_days",
    "window_start",
    "window_end",
)


async def record_sla_target_statuses(results: list[dict], evaluated_at: str) -> list[dict]:
    """Store one evaluation pass: upsert the latest status of every
    (target, host), append a history row where the status changed (or was
    never recorded), and drop the latest-status rows this pass did not
    evaluate (a disabled or deleted target, a host that left the group).

    Returns ``results`` with ``previous_status`` ('' when new) on each."""
    return await record_target_statuses(
        results,
        evaluated_at,
        table="sla_target_status",
        history_table="sla_target_status_history",
        key_columns=("target_id", "host_id"),
        status_columns=_SLA_STATUS_COLUMNS,
    )


# Key columns compared as integers; every other key column is text.
_INT_KEY_COLUMNS = ("target_id", "host_id", "org_ref")


def _status_key(row: dict, key_columns: tuple[str, ...]) -> tuple:
    return tuple(int(row[c]) if c in _INT_KEY_COLUMNS else str(row[c]) for c in key_columns)


async def record_target_statuses(
    results: list[dict],
    evaluated_at: str,
    *,
    table: str,
    history_table: str,
    key_columns: tuple[str, ...],
    status_columns: tuple[str, ...],
    preserve_sources: frozenset[tuple[str, int]] = frozenset(),
) -> list[dict]:
    """One SLA evaluation pass into a latest-status table and its history
    (``sla_target_status`` for inventory hosts, ``topology_sla_target_status``
    for topology entities; the table names are constants of the callers).
    ``key_columns`` identify one (target, subject) row and lead
    ``status_columns``; the history rows carry the key, the metric, value,
    status, previous status and window. Returns ``results`` with
    ``previous_status`` ('' when new) and ``status_since`` on each.
    A source skipped because its access changed may already have results
    from the new login. Leave those rows out of the stale-row sweep."""
    keys = ", ".join(key_columns)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(f"SELECT {keys}, status, status_since FROM {table}")
        previous = {
            _status_key(r, key_columns): r for r in rows_to_list(await cursor.fetchall())
            if not preserve_sources or (r["provider"], r["org_ref"]) not in preserve_sources
        }
        upserts = []
        history = []
        out = []
        for res in results:
            key = _status_key(res, key_columns)
            prev = previous.get(key)
            prev_status = prev["status"] if prev else ""
            changed = prev_status != res["status"]
            since = evaluated_at if changed or not prev or not prev["status_since"] else prev["status_since"]
            upserts.append((*(res[c] for c in status_columns), evaluated_at, since))
            if changed:
                history.append(
                    (
                        *(res[c] for c in key_columns),
                        res["metric"],
                        res["value"],
                        res["status"],
                        prev_status,
                        res["window_start"],
                        res["window_end"],
                        evaluated_at,
                    )
                )
            out.append({**res, "previous_status": prev_status, "status_since": since})
        if upserts:
            updates = ", ".join(
                f"{c} = excluded.{c}" for c in (*status_columns, "evaluated_at", "status_since") if c not in key_columns
            )
            await db.executemany(
                f"""INSERT INTO {table}
                    ({", ".join(status_columns)}, evaluated_at, status_since)
                    VALUES ({", ".join("?" for _ in range(len(status_columns) + 2))})
                    ON CONFLICT ({keys}) DO UPDATE SET {updates}""",
                upserts,
            )
        if history:
            await db.executemany(
                f"""INSERT INTO {history_table}
                   ({keys}, metric, value, status, previous_status, window_start, window_end, evaluated_at)
                   VALUES ({", ".join("?" for _ in range(len(key_columns) + 7))})""",
                history,
            )
        current = {_status_key(res, key_columns) for res in results}
        stale = [key for key in previous if key not in current]
        if stale:
            where = " AND ".join(f"{c} = ?" for c in key_columns)
            await db.executemany(f"DELETE FROM {table} WHERE {where}", stale)
        await db.commit()
    finally:
        await db.close()
    return out


async def get_sla_compliance(
    group_id: int | None = None,
    host_id: int | None = None,
    target_id: int | None = None,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Latest evaluation of every (target, host). ``group_id`` keeps the hosts
    of the group and of its sub-groups; ``group_ids`` the hosts of those
    inventory groups (object scope)."""
    where = ["1=1"]
    params: list = []
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        where.append(scope_sql)
        params.extend(scope_params)
    if group_id is not None:
        where.append(f"h.group_id IN {_GROUP_SUBTREE_SQL}")
        params.append(group_id)
    if host_id is not None:
        where.append("s.host_id = ?")
        params.append(host_id)
    if target_id is not None:
        where.append("s.target_id = ?")
        params.append(target_id)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT s.*, t.name AS target_name,
                       h.hostname, h.ip_address, h.group_id
                FROM sla_target_status s
                JOIN sla_targets t ON t.id = s.target_id
                JOIN hosts h ON h.id = s.host_id
                WHERE {" AND ".join(where)}
                ORDER BY h.hostname, t.name""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_sla_compliance_history(
    target_id: int | None = None,
    host_id: int | None = None,
    limit: int = 100,
    *,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Status changes of SLA targets, newest first; ``group_ids`` keeps the
    hosts of those inventory groups (object scope)."""
    where = ["1=1"]
    params: list = []
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        where.append(scope_sql)
        params.extend(scope_params)
    if target_id is not None:
        where.append("x.target_id = ?")
        params.append(target_id)
    if host_id is not None:
        where.append("x.host_id = ?")
        params.append(host_id)
    params.append(limit)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT x.*, t.name AS target_name, h.hostname
                FROM sla_target_status_history x
                JOIN sla_targets t ON t.id = x.target_id
                JOIN hosts h ON h.id = x.host_id
                WHERE {" AND ".join(where)}
                ORDER BY x.id DESC
                LIMIT ?""",
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
