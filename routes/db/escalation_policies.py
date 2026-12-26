"""Escalation policies, on-call rotations and the steps alerts reached
(migration 0204, ``netcontrol.escalation_policies``).

A policy's ``steps`` and a rotation's ``members`` are stored as JSON text
and handed back parsed. ``alert_escalation_steps`` holds one row per alert,
repeat (``cycle``) and step: a unique key, so a step is sent once even when
two passes reach it.
"""

from __future__ import annotations

import json
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.monitoring import NO_ESCALATION_METRICS

__all__ = [
    "create_escalation_policy",
    "create_oncall_rotation",
    "delete_escalation_policy",
    "delete_oncall_rotation",
    "get_escalation_policy",
    "get_oncall_rotation",
    "list_alert_escalation_steps",
    "list_escalation_policies",
    "list_last_escalation_steps",
    "list_oncall_rotations",
    "list_open_alerts_for_policies",
    "record_escalation_step",
    "update_escalation_policy",
    "update_oncall_rotation",
]


def _json_list(text: Any) -> list:
    try:
        value = json.loads(text or "[]")
    except TypeError, ValueError:
        return []
    return value if isinstance(value, list) else []


def _policy(row: dict | None) -> dict | None:
    if row is None:
        return None
    row["steps"] = _json_list(row.get("steps"))
    row["is_default"] = bool(row.get("is_default"))
    row["enabled"] = bool(row.get("enabled"))
    return row


def _rotation(row: dict | None) -> dict | None:
    if row is None:
        return None
    row["members"] = _json_list(row.get("members"))
    return row


# ── Policies ─────────────────────────────────────────────────────────────────


async def list_escalation_policies() -> list[dict]:
    """Every policy, the default first, then by name. Each carries
    ``rule_count``: the alert rules that name it."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM alert_rules r WHERE r.escalation_policy_id = p.id) AS rule_count
               FROM escalation_policies p
               ORDER BY p.is_default DESC, LOWER(p.name), p.id"""
        )
        return [p for p in (_policy(r) for r in rows_to_list(await cursor.fetchall())) if p is not None]
    finally:
        await db.close()


async def get_escalation_policy(policy_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM escalation_policies WHERE id = ?", (int(policy_id),))
        return _policy(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


async def _clear_other_defaults(db, policy_id: int) -> None:
    await db.execute("UPDATE escalation_policies SET is_default = 0 WHERE id != ? AND is_default = 1", (policy_id,))


async def create_escalation_policy(
    *,
    name: str,
    description: str,
    steps: list[dict],
    repeat_after_minutes: int,
    repeat_count: int,
    is_default: bool,
    enabled: bool,
    created_by: str,
) -> int:
    """Store a policy (``steps`` already checked). Made the default, it
    stops being any other policy's."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO escalation_policies
               (name, description, steps, repeat_after_minutes, repeat_count, is_default, enabled,
                created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
               RETURNING id""",
            (
                name,
                description,
                json.dumps(steps),
                int(repeat_after_minutes),
                int(repeat_count),
                1 if is_default else 0,
                1 if enabled else 0,
                created_by,
            ),
        )
        policy_id = int(cursor.lastrowid)
        if is_default:
            await _clear_other_defaults(db, policy_id)
        await db.commit()
        return policy_id
    finally:
        await db.close()


_POLICY_FIELDS = ("name", "description", "steps", "repeat_after_minutes", "repeat_count", "is_default", "enabled")


async def update_escalation_policy(policy_id: int, fields: dict) -> None:
    """Change the given fields of a policy (``steps`` already checked)."""
    sets: list[str] = []
    params: list[Any] = []
    for key in _POLICY_FIELDS:
        if key not in fields:
            continue
        value = fields[key]
        if key == "steps":
            value = json.dumps(value)
        elif key in ("is_default", "enabled"):
            value = 1 if value else 0
        sets.append(f"{key} = ?")
        params.append(value)
    if not sets:
        return
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE escalation_policies SET {', '.join(sets)}, updated_at = datetime('now') WHERE id = ?",  # nosec B608 - columns from _POLICY_FIELDS
            (*params, int(policy_id)),
        )
        if fields.get("is_default"):
            await _clear_other_defaults(db, int(policy_id))
        await db.commit()
    finally:
        await db.close()


async def delete_escalation_policy(policy_id: int) -> int:
    """Remove a policy; the rules that named it follow the default policy
    again. Returns how many rules that was."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE alert_rules SET escalation_policy_id = NULL WHERE escalation_policy_id = ? RETURNING id",
            (int(policy_id),),
        )
        rules = len(await cursor.fetchall())
        await db.execute("DELETE FROM escalation_policies WHERE id = ?", (int(policy_id),))
        await db.commit()
        return rules
    finally:
        await db.close()


# ── Rotations ────────────────────────────────────────────────────────────────


async def list_oncall_rotations() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM oncall_rotations ORDER BY LOWER(name), id")
        return [r for r in (_rotation(x) for x in rows_to_list(await cursor.fetchall())) if r is not None]
    finally:
        await db.close()


async def get_oncall_rotation(rotation_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM oncall_rotations WHERE id = ?", (int(rotation_id),))
        return _rotation(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


async def create_oncall_rotation(
    *, name: str, description: str, members: list[dict], shift_hours: int, starts_at: str, created_by: str
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO oncall_rotations
               (name, description, members, shift_hours, starts_at, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
               RETURNING id""",
            (name, description, json.dumps(members), int(shift_hours), starts_at, created_by),
        )
        rotation_id = int(cursor.lastrowid)
        await db.commit()
        return rotation_id
    finally:
        await db.close()


_ROTATION_FIELDS = ("name", "description", "members", "shift_hours", "starts_at")


async def update_oncall_rotation(rotation_id: int, fields: dict) -> None:
    sets: list[str] = []
    params: list[Any] = []
    for key in _ROTATION_FIELDS:
        if key not in fields:
            continue
        sets.append(f"{key} = ?")
        params.append(json.dumps(fields[key]) if key == "members" else fields[key])
    if not sets:
        return
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE oncall_rotations SET {', '.join(sets)}, updated_at = datetime('now') WHERE id = ?",  # nosec B608 - columns from _ROTATION_FIELDS
            (*params, int(rotation_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_oncall_rotation(rotation_id: int) -> None:
    """Remove a rotation. A policy step that named it notifies its own
    channels only (``escalation_policies`` treats an unknown rotation as none)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM oncall_rotations WHERE id = ?", (int(rotation_id),))
        await db.commit()
    finally:
        await db.close()


# ── Alerts and their steps ───────────────────────────────────────────────────


async def list_open_alerts_for_policies() -> list[dict]:
    """Open, unacknowledged alerts (never those of ``NO_ESCALATION_METRICS``)
    with the escalation policy their rule names (``rule_policy_id``, None:
    the default), oldest first: what the policy pass walks."""
    marks = ", ".join("?" for _ in NO_ESCALATION_METRICS)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.id, a.created_at, a.rule_id, a.notices_quiet_before,
                      r.escalation_policy_id AS rule_policy_id
               FROM monitoring_alerts a
               LEFT JOIN alert_rules r ON r.id = a.rule_id
               WHERE a.acknowledged = 0
                 AND a.metric NOT IN ({marks})
               ORDER BY a.created_at, a.id""",  # nosec B608 - placeholders only
            NO_ESCALATION_METRICS,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_last_escalation_steps() -> dict[int, dict]:
    """The newest step each open, unacknowledged alert reached, by alert id:
    ``policy_id``, ``cycle``, ``step``, ``cycle_started_at``, ``fired_at``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT DISTINCT ON (s.alert_id) s.alert_id, s.policy_id, s.cycle, s.step,
                      s.cycle_started_at, s.fired_at
               FROM alert_escalation_steps s
               JOIN monitoring_alerts a ON a.id = s.alert_id AND a.acknowledged = 0
               ORDER BY s.alert_id, s.cycle DESC, s.step DESC"""
        )
        return {int(r["alert_id"]): r for r in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def record_escalation_step(
    alert_id: int,
    *,
    policy_id: int,
    policy_name: str,
    cycle: int,
    step: int,
    cycle_started_at: str,
    fired_at: str,
    channel_ids: list[str],
    rotation_name: str = "",
    oncall_name: str = "",
    note: str = "",
) -> bool:
    """Keep a step an alert reached. Returns False when the alert already
    has that step (another pass got there first) or is gone: the caller
    then sends nothing."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO alert_escalation_steps
               (alert_id, policy_id, policy_name, cycle, step, cycle_started_at, channel_ids,
                rotation_name, oncall_name, note, fired_at)
               SELECT id, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? FROM monitoring_alerts WHERE id = ?
               ON CONFLICT (alert_id, cycle, step) DO NOTHING
               RETURNING id""",
            (
                int(policy_id),
                policy_name[:200],
                int(cycle),
                int(step),
                cycle_started_at,
                json.dumps(channel_ids),
                rotation_name[:200],
                oncall_name[:200],
                note[:500],
                fired_at,
                int(alert_id),
            ),
        )
        inserted = await cursor.fetchone() is not None
        await db.commit()
        return inserted
    finally:
        await db.close()


async def list_alert_escalation_steps(alert_id: int, limit: int = 200) -> list[dict]:
    """The escalation policy steps an alert reached, oldest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT policy_id, policy_name, cycle, step, channel_ids, rotation_name, oncall_name, note, fired_at
               FROM alert_escalation_steps
               WHERE alert_id = ?
               ORDER BY cycle, step
               LIMIT ?""",
            (int(alert_id), int(limit)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        row["channel_ids"] = _json_list(row.get("channel_ids"))
    return rows
