"""Baselines persistence helpers.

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

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    _time_compare,
    row_to_dict,
    rows_to_list,
)
from routes.db.inventory import group_ids_condition
from routes.db.scalars import fetch_required_scalar

__all__ = [
    "get_upgrade_activity",
    "upsert_metric_baseline",
    "get_metric_baseline",
    "get_baselines_for_host",
    "list_baseline_alert_rules",
    "get_baseline_alert_rule",
    "create_baseline_alert_rule",
    "update_baseline_alert_rule",
    "delete_baseline_alert_rule",
    "create_upgrade_image",
    "get_all_upgrade_images",
    "get_upgrade_image",
    "get_upgrade_image_by_filename",
    "update_upgrade_image",
    "delete_upgrade_image",
    "create_upgrade_campaign",
    "get_all_upgrade_campaigns",
    "get_upgrade_campaign",
    "update_upgrade_campaign",
    "delete_upgrade_campaign",
    "delete_upgrade_devices_by_campaign",
    "create_upgrade_operation",
    "update_upgrade_operation",
    "get_upgrade_operations",
    "get_latest_upgrade_operation",
    "add_upgrade_device",
    "get_upgrade_devices",
    "get_upgrade_device_counts",
    "get_upgrade_device",
    "get_upgrade_pair_devices",
    "get_upgrade_pair_rows_of",
    "update_upgrade_device",
    "claim_upgrade_device_commit",
    "set_upgrade_commit_timer",
    "get_interrupted_boot_changes",
    "get_recorded_boot_checksums",
    "fail_interrupted_upgrade_step",
    "reset_interrupted_upgrade_commits",
    "add_upgrade_event",
    "add_upgrade_events",
    "get_upgrade_events",
]

# ═════════════════════════════════════════════════════════════════════════════
# METRIC BASELINES  (statistical learning for baseline deviation alerting)
# ═════════════════════════════════════════════════════════════════════════════


async def upsert_metric_baseline(
    host_id: int,
    metric_name: str,
    day_of_week: int,
    hour_of_day: int,
    baseline_avg: float,
    baseline_stddev: float,
    baseline_min: float,
    baseline_max: float,
    baseline_p95: float,
    sample_count: int,
    labels_json: str = "{}",
    learning_window_days: int = 14,
) -> int:
    """Atomic upsert using INSERT ... ON CONFLICT DO UPDATE (SQLite 3.24+)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO metric_baselines
               (host_id, metric_name, labels_json, day_of_week, hour_of_day,
                baseline_avg, baseline_stddev, baseline_min, baseline_max,
                baseline_p95, sample_count, learning_window_days)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(host_id, metric_name, labels_json, day_of_week, hour_of_day) DO UPDATE SET
                baseline_avg = excluded.baseline_avg,
                baseline_stddev = excluded.baseline_stddev,
                baseline_min = excluded.baseline_min,
                baseline_max = excluded.baseline_max,
                baseline_p95 = excluded.baseline_p95,
                sample_count = excluded.sample_count,
                learning_window_days = excluded.learning_window_days,
                last_computed = datetime('now')
               RETURNING id""",
            (
                host_id,
                metric_name,
                labels_json,
                day_of_week,
                hour_of_day,
                baseline_avg,
                baseline_stddev,
                baseline_min,
                baseline_max,
                baseline_p95,
                sample_count,
                learning_window_days,
            ),
        )
        baseline_id = int(await fetch_required_scalar(cursor, "baseline upsert"))
        await db.commit()
        return baseline_id
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def get_metric_baseline(
    host_id: int, metric_name: str, day_of_week: int, hour_of_day: int, labels_json: str = "{}"
) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM metric_baselines
               WHERE host_id = ? AND metric_name = ? AND labels_json = ?
                     AND day_of_week = ? AND hour_of_day = ?""",
            (host_id, metric_name, labels_json, day_of_week, hour_of_day),
        )
        row = await cursor.fetchone()
        return row_to_dict(row) if row else None
    finally:
        await db.close()


async def get_baselines_for_host(host_id: int, metric_name: str | None = None) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        if metric_name:
            cursor = await db.execute(
                "SELECT * FROM metric_baselines WHERE host_id = ? AND metric_name = ? ORDER BY day_of_week, hour_of_day",
                (host_id, metric_name),
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM metric_baselines WHERE host_id = ? ORDER BY metric_name, day_of_week, hour_of_day",
                (host_id,),
            )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── Baseline Alert Rules ──


async def list_baseline_alert_rules(enabled_only: bool = False) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        q = "SELECT * FROM baseline_alert_rules"
        if enabled_only:
            q += " WHERE enabled = 1"
        q += " ORDER BY name"
        cursor = await db.execute(q)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_baseline_alert_rule(rule_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM baseline_alert_rules WHERE id = ?", (rule_id,))
        row = await cursor.fetchone()
        return row_to_dict(row) if row else None
    finally:
        await db.close()


async def create_baseline_alert_rule(**kwargs) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO baseline_alert_rules
               (name, description, metric_name, host_id, group_id,
                sensitivity, min_samples, learning_days, enabled,
                severity, cooldown_minutes, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                kwargs.get("name", ""),
                kwargs.get("description", ""),
                kwargs.get("metric_name", ""),
                kwargs.get("host_id"),
                kwargs.get("group_id"),
                kwargs.get("sensitivity", 2.0),
                kwargs.get("min_samples", 100),
                kwargs.get("learning_days", 14),
                kwargs.get("enabled", 1),
                kwargs.get("severity", "warning"),
                kwargs.get("cooldown_minutes", 30),
                kwargs.get("created_by", ""),
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def update_baseline_alert_rule(rule_id: int, **kwargs) -> bool:
    db = await _dbcore.get_db()
    try:
        sets = []
        vals = []
        allowed = (
            "name",
            "description",
            "metric_name",
            "host_id",
            "group_id",
            "sensitivity",
            "min_samples",
            "learning_days",
            "enabled",
            "severity",
            "cooldown_minutes",
        )
        for k, v in kwargs.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return False
        sets.append("updated_at = datetime('now')")
        sql, sql_params = _safe_dynamic_update("baseline_alert_rules", sets, vals, "id = ?", rule_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return True
    finally:
        await db.close()


async def delete_baseline_alert_rule(rule_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM baseline_alert_rules WHERE id = ?", (rule_id,))
        await db.commit()
        return True
    finally:
        await db.close()


# ── IOS-XE Upgrade System ──────────────────────────────────────────────────


async def create_upgrade_image(
    filename,
    original_name,
    file_size,
    md5_hash,
    model_pattern,
    version,
    platform,
    notes,
    uploaded_by,
    sha512_hash="",
    sha256_hash="",
):
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO upgrade_images (filename, original_name, file_size, md5_hash, "
            "model_pattern, version, platform, notes, uploaded_by, sha512_hash, sha256_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                filename,
                original_name,
                file_size,
                md5_hash,
                model_pattern,
                version,
                platform,
                notes,
                uploaded_by,
                sha512_hash,
                sha256_hash,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_all_upgrade_images():
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM upgrade_images ORDER BY created_at DESC")
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_upgrade_image(image_id):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM upgrade_images WHERE id = ?", (image_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def get_upgrade_image_by_filename(filename):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_images WHERE filename = ?",
            (filename,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def update_upgrade_image(image_id, **kwargs):
    db = await _dbcore.get_db()
    try:
        sets, vals = [], []
        for k, v in kwargs.items():
            if k in ("model_pattern", "version", "platform", "notes", "sha512_hash", "sha256_hash"):
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return False
        sql, sql_params = _safe_dynamic_update("upgrade_images", sets, vals, "id = ?", image_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return True
    finally:
        await db.close()


async def delete_upgrade_image(image_id):
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM upgrade_images WHERE id = ?", (image_id,))
        await db.commit()
        return True
    finally:
        await db.close()


async def create_upgrade_campaign(name, description, image_map, options, created_by):
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO upgrade_campaigns (name, description, image_map, options, created_by) VALUES (?, ?, ?, ?, ?)",
            (name, description, json.dumps(image_map), json.dumps(options), created_by),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_all_upgrade_campaigns(*, group_ids: Iterable[int] | None = None):
    """Every upgrade campaign, newest first. ``group_ids`` (object scope):
    only campaigns with devices that are all inventory hosts in those
    groups (an ad-hoc device or a host in another group hides it)."""
    if group_ids is None:
        query, params = "SELECT * FROM upgrade_campaigns ORDER BY created_at DESC", ()
    else:
        group_sql, params = group_ids_condition("scope_h.group_id", group_ids)
        query = (
            "SELECT c.* FROM upgrade_campaigns c"
            " WHERE EXISTS (SELECT 1 FROM upgrade_devices scope_d WHERE scope_d.campaign_id = c.id)"
            " AND NOT EXISTS (SELECT 1 FROM upgrade_devices scope_d"
            " LEFT JOIN hosts scope_h ON scope_h.id = scope_d.host_id"
            f" WHERE scope_d.campaign_id = c.id AND (scope_h.id IS NULL OR NOT ({group_sql})))"
            " ORDER BY c.created_at DESC"
        )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(query, params)  # nosec B608
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_upgrade_activity(
    host_ids: Iterable[int], start: datetime, end: datetime, *, campaign_ids: Iterable[int] | None = None
) -> list[dict]:
    """The upgrade work logged on these hosts from ``start`` to ``end`` (both
    kept; no zone: UTC), one row per campaign and host, newest first:
    ``campaign_id``, ``name``, ``host_id`` and ``at``, the last event's time.
    ``campaign_ids``: only these campaigns."""
    ids = sorted({int(h) for h in host_ids})
    wanted = None if campaign_ids is None else sorted({int(c) for c in campaign_ids})
    if not ids or wanted == []:
        return []
    from_sql, from_args = _time_compare("e.timestamp", ">=", start)
    to_sql, to_args = _time_compare("e.timestamp", "<=", end)
    campaign_sql = "" if wanted is None else f" AND c.id IN ({','.join('?' for _ in wanted)})"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT c.id AS campaign_id, c.name, d.host_id, MAX(e.timestamp::timestamptz) AS at
               FROM upgrade_events e
               JOIN upgrade_devices d ON d.id = e.device_id
               JOIN upgrade_campaigns c ON c.id = d.campaign_id
               WHERE d.host_id IN ({",".join("?" for _ in ids)})
                 AND {from_sql} AND {to_sql}{campaign_sql}
               GROUP BY c.id, c.name, d.host_id
               ORDER BY at DESC""",  # nosec B608 - placeholders and _time_compare fragments only
            (*ids, *from_args, *to_args, *(wanted or ())),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_upgrade_campaign(campaign_id):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM upgrade_campaigns WHERE id = ?", (campaign_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def update_upgrade_campaign(campaign_id, **kwargs):
    db = await _dbcore.get_db()
    try:
        sets, vals = [], []
        for k, v in kwargs.items():
            if k in ("name", "description", "status", "image_map", "options", "scheduled_at"):
                if k in ("image_map", "options"):
                    v = json.dumps(v)
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return False
        sets.append("updated_at = datetime('now')")
        sql, sql_params = _safe_dynamic_update("upgrade_campaigns", sets, vals, "id = ?", campaign_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return True
    finally:
        await db.close()


async def delete_upgrade_campaign(campaign_id):
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM upgrade_campaigns WHERE id = ?", (campaign_id,))
        await db.commit()
        return True
    finally:
        await db.close()


async def delete_upgrade_devices_by_campaign(campaign_id, keep_ips=None):
    """Delete a campaign's idle devices, except those in ``keep_ips``.

    A device with a phase running, or waiting for Commit (``awaiting_commit``,
    ``committing``), is never deleted: its row holds what Commit needs.

    Kept rows retain their per-phase status and event history (events
    cascade-delete with the device row), so a campaign edit passes the IPs
    still selected to avoid resetting work already done on them.
    """
    keep = sorted({ip for ip in (keep_ips or ()) if ip})
    keep_clause = f" AND ip_address NOT IN ({', '.join('?' for _ in keep)})" if keep else ""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "DELETE FROM upgrade_devices WHERE campaign_id = ? "
            "AND COALESCE(phase, 'pending') NOT IN ('running', 'awaiting_commit', 'committing') "
            "AND COALESCE(prestage_status, 'pending') != 'running' "
            "AND COALESCE(transfer_status, 'pending') != 'running' "
            "AND COALESCE(activate_status, 'pending') != 'running' "
            "AND COALESCE(verify_status, 'pending') != 'running' "
            "AND COALESCE(cpld_status, 'pending') != 'running' "
            "AND COALESCE(epld_status, 'pending') != 'running'" + keep_clause,
            (campaign_id, *keep),
        )
        await db.commit()
        return True
    finally:
        await db.close()


async def create_upgrade_operation(
    campaign_id,
    phase,
    status,
    requested_by="",
    device_count=0,
    scheduled_at=None,
    started_at=None,
):
    db = await _dbcore.get_db()
    try:
        now = datetime.now(UTC).isoformat()
        cursor = await db.execute(
            "INSERT INTO upgrade_operations "
            "(campaign_id, phase, status, requested_by, device_count, scheduled_at, started_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                campaign_id,
                phase,
                status,
                requested_by,
                device_count,
                scheduled_at,
                started_at,
                now,
                now,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def update_upgrade_operation(operation_id, **kwargs):
    db = await _dbcore.get_db()
    try:
        allowed = {
            "status",
            "device_count",
            "succeeded",
            "failed",
            "cancelled",
            "scheduled_at",
            "started_at",
            "completed_at",
            "error_message",
        }
        sets, vals = [], []
        for k, v in kwargs.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return False
        sets.append("updated_at = ?")
        vals.append(datetime.now(UTC).isoformat())
        sql, sql_params = _safe_dynamic_update("upgrade_operations", sets, vals, "id = ?", operation_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return True
    finally:
        await db.close()


async def get_upgrade_operations(campaign_id, limit=20):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_operations WHERE campaign_id = ? "
            "ORDER BY COALESCE(started_at, scheduled_at, created_at) DESC, id DESC LIMIT ?",
            (campaign_id, limit),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_latest_upgrade_operation(campaign_id, phase=None, statuses=None):
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses = ["campaign_id = ?"]
        params = [campaign_id]
        if phase is not None:
            clauses.append("phase = ?")
            params.append(phase)
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        cursor = await db.execute(
            "SELECT * FROM upgrade_operations WHERE "
            + " AND ".join(clauses)
            + " ORDER BY COALESCE(started_at, scheduled_at, created_at) DESC, id DESC LIMIT 1",
            tuple(params),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def add_upgrade_device(campaign_id, host_id, ip_address, hostname):
    """Add a device to a campaign. ``from_inventory`` records that it was
    added as an inventory host (``host_id`` given): it stays set when the
    host is deleted later and ``host_id`` becomes NULL, so the device is
    not taken for an address typed into the campaign."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO upgrade_devices (campaign_id, host_id, ip_address, hostname, from_inventory)"
            " VALUES (?, ?, ?, ?, ?)",
            (campaign_id, host_id, ip_address, hostname, 1 if host_id is not None else 0),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def get_upgrade_devices(campaign_id):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_devices WHERE campaign_id = ? ORDER BY hostname, ip_address",
            (campaign_id,),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


# One rule for "this device's upgrade succeeded": the verify step completed and
# the Firmware (CPLD) and Upgrade EPLD steps neither failed nor are still running
# (nor, for EPLD, wait for the vPC peer: ``held``).  It reads the
# status columns, not a phase name, because a finished device ends in
# ``completed``, ``verified`` or a ``cpld_*`` phase depending on the steps run.
UPGRADE_DEVICE_DONE_SQL = (
    "(verify_status = 'completed' AND cpld_status NOT IN ('failed', 'running') "
    "AND epld_status NOT IN ('failed', 'running', 'held'))"
)
UPGRADE_DEVICE_FAILED_SQL = (
    f"(NOT {UPGRADE_DEVICE_DONE_SQL} AND (phase = 'failed' OR cpld_status = 'failed' OR epld_status = 'failed'))"
)


async def get_upgrade_device_counts():
    """Per-campaign device tallies via a single grouped query.

    Lets the campaigns list compute device_count / devices_completed /
    devices_failed without an N+1 over get_upgrade_devices (which fetched and
    materialized every device row of every campaign just to count them).
    A device counts as completed by ``UPGRADE_DEVICE_DONE_SQL``.
    Returns ``{campaign_id: {device_count, devices_completed, devices_failed}}``.
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT campaign_id, "
            "COUNT(*) AS device_count, "
            f"SUM(CASE WHEN {UPGRADE_DEVICE_DONE_SQL} THEN 1 ELSE 0 END) AS devices_completed, "
            f"SUM(CASE WHEN {UPGRADE_DEVICE_FAILED_SQL} THEN 1 ELSE 0 END) AS devices_failed "
            "FROM upgrade_devices GROUP BY campaign_id"
        )
        out = {}
        for r in await cursor.fetchall():
            row = dict(r)
            out[row["campaign_id"]] = {
                "device_count": row["device_count"] or 0,
                "devices_completed": row["devices_completed"] or 0,
                "devices_failed": row["devices_failed"] or 0,
            }
        return out
    finally:
        await db.close()


async def get_upgrade_device(device_id):
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM upgrade_devices WHERE id = ?", (device_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def get_upgrade_pair_devices(group: str) -> list[dict]:
    """The campaign devices, of every campaign, whose ``pair_key`` is
    ``group`` or starts with it and a slash; the last one started first. The
    caller has checked the campaign it works for and shows no more of
    another one's device than its name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_devices WHERE pair_key = ? OR substr(pair_key, 1, ?) = ? "
            "ORDER BY COALESCE(started_at, '') DESC, id DESC",
            (group, len(group) + 1, f"{group}/"),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_upgrade_pair_rows_of(ip_address: str) -> list[dict]:
    """The campaign devices, of every campaign, at ``ip_address`` that were
    seen in a pair. The same rule for callers as ``get_upgrade_pair_devices``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_devices WHERE ip_address = ? AND pair_key <> '' ORDER BY id", (ip_address,)
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def update_upgrade_device(device_id, **kwargs):
    db = await _dbcore.get_db()
    try:
        allowed = {
            "model",
            "current_version",
            "target_image",
            "phase",
            "phase_detail",
            "health_status",
            "boot_mode",
            "prestage_status",
            "transfer_status",
            "activate_status",
            "verify_status",
            "cpld_status",
            "epld_status",
            "epld_state",
            "error_message",
            "state_verdict",
            "state_reasons",
            "commit_deadline",
            "held_at",
            "commit_override_by",
            "commit_override_reason",
            "pair_key",
            "pair_state",
            "previous_image",
            "previous_boot",
            "previous_boot_sha512",
            "restart_note",
            "stack_members",
            "scp_server_enabled",
            "started_at",
            "completed_at",
            # APC Smart-UPS devices (netcontrol.integrations.apc.upgrade)
            "ups_id",
            "logic_reset_confirmed_by",
            "logic_reset_confirmed_at",
        }
        sets, vals = [], []
        for k, v in kwargs.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return False
        sql, sql_params = _safe_dynamic_update("upgrade_devices", sets, vals, "id = ?", device_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return True
    finally:
        await db.close()


async def claim_upgrade_device_commit(device_id: int) -> bool:
    """Move a device that waits for Commit to ``committing``. Only one caller
    wins: two clicks, or two servers, cannot both send the commit."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE upgrade_devices SET phase = 'committing' WHERE id = ? AND phase = 'awaiting_commit'",
            (device_id,),
        )
        await db.commit()
        return (cursor.rowcount or 0) == 1
    finally:
        await db.close()


async def set_upgrade_commit_timer(
    device_id: int, commit_deadline: str | None, phase_detail: str, read_at: str
) -> bool:
    """Store a fresh read of a held device's auto-abort timer. ``read_at``
    goes to ``held_at``, which the held row shows as when the timer was read.
    ``False`` when the device no longer waits for Commit: a Commit that
    started meanwhile keeps its own state."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE upgrade_devices SET commit_deadline = ?, phase_detail = ?, held_at = ? "
            "WHERE id = ? AND phase = 'awaiting_commit'",
            (commit_deadline, phase_detail, read_at, device_id),
        )
        await db.commit()
        return (cursor.rowcount or 0) == 1
    finally:
        await db.close()


async def get_recorded_boot_checksums(device_id: int, image_path: str) -> set[str]:
    """The SHA-512 values recorded, in any campaign, for the image at
    ``image_path`` while the switch of this campaign device ran it. The
    inventory host tells the switch, or the address where there is no host."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT DISTINCT p.previous_boot_sha512 FROM upgrade_devices p"
            " JOIN upgrade_devices d ON d.id = ?"
            " WHERE p.previous_image = ? AND p.previous_boot_sha512 <> ''"
            " AND (p.host_id = d.host_id"
            " OR (d.host_id IS NULL AND p.host_id IS NULL AND p.ip_address = d.ip_address))",
            (device_id, image_path),
        )
        return {row[0] for row in await cursor.fetchall()}
    finally:
        await db.close()


async def get_interrupted_boot_changes() -> list[dict]:
    """At start-up: every device whose Activate a stopped server left running
    after it recorded the image the device booted before, and that no start
    has told of it yet."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM upgrade_devices WHERE activate_status = 'running' AND previous_image <> ''"
            " AND restart_note <> 'told' ORDER BY id"
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


_INTERRUPTIBLE_STEPS = ("prestage_status", "transfer_status", "activate_status", "verify_status")


async def fail_interrupted_upgrade_step(device_id: int, status_key: str, message: str) -> bool:
    """Fail the step a stopped server left running on a device. ``False`` when
    it no longer runs: a row that has moved on is left alone."""
    if status_key not in _INTERRUPTIBLE_STEPS:
        raise ValueError(f"not an upgrade step: {status_key}")
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE upgrade_devices SET {status_key} = 'failed', phase = 'failed', error_message = ?"  # noqa: S608  # nosec B608 - fixed names
            f" WHERE id = ? AND {status_key} = 'running'",
            (message, device_id),
        )
        await db.commit()
        return (cursor.rowcount or 0) == 1
    finally:
        await db.close()


async def reset_interrupted_upgrade_commits() -> list[dict]:
    """At start-up: every device left ``committing`` by a stopped server
    waits for Commit again. Returns the devices reset."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id, campaign_id, ip_address FROM upgrade_devices WHERE phase = 'committing' ORDER BY id"
        )
        rows = [dict(r) for r in await cursor.fetchall()]
        for row in rows:
            await db.execute(
                "UPDATE upgrade_devices SET phase = 'awaiting_commit', verify_status = 'pending'"
                " WHERE id = ? AND phase = 'committing'",
                (row["id"],),
            )
        await db.commit()
        return rows
    finally:
        await db.close()


async def add_upgrade_event(campaign_id, device_id, level, message, host=""):
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO upgrade_events (campaign_id, device_id, level, message, host) VALUES (?, ?, ?, ?, ?)",
            (campaign_id, device_id, level, message, host),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def add_upgrade_events(rows: list[tuple]) -> int:
    """Insert many upgrade events in one transaction.

    ``rows`` are (campaign_id, device_id, level, message, host) tuples.
    Used by the campaign runner's buffered writer so eight concurrent
    device workflows don't pay one commit per log line.
    """
    if not rows:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            "INSERT INTO upgrade_events (campaign_id, device_id, level, message, host) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        await db.commit()
        return len(rows)
    finally:
        await db.close()


async def get_upgrade_events(campaign_id, device_id=None, limit=1000):
    """Return up to ``limit`` of the most recent events, oldest-first.

    Takes the newest ``limit`` rows (tail) then re-sorts ascending for display.
    Long-running campaigns can emit far more events than any viewer needs, so
    capping the tail keeps the payload and the DB scan bounded while still
    showing the latest activity. ``id`` breaks ties on same-second timestamps.
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        if device_id:
            cursor = await db.execute(
                "SELECT * FROM ("
                "SELECT * FROM upgrade_events WHERE campaign_id = ? AND device_id = ? "
                "ORDER BY timestamp DESC, id DESC LIMIT ?"
                ") AS recent ORDER BY timestamp ASC, id ASC",
                (campaign_id, device_id, limit),
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM ("
                "SELECT * FROM upgrade_events WHERE campaign_id = ? "
                "ORDER BY timestamp DESC, id DESC LIMIT ?"
                ") AS recent ORDER BY timestamp ASC, id ASC",
                (campaign_id, limit),
            )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()
