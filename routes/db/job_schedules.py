"""Job schedules (``job_schedules``): a saved job run once or on a calendar
as the person who made the schedule (``netcontrol/routes/job_schedules.py``).

``revision`` goes up by one with every saved change; a change names the
revision it was made from and does nothing when the row has moved on.
``next_due_utc`` is set only while ``state`` is ``enabled``. Deleting is
archiving: the row stays, never runs again and is left out of lists. A
schedule belongs to its creator; nobody else's is listed for a user who is
not an admin, and an admin limited to some inventory groups is given only
those whose saved job has every target readable (filtered in SQL).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.jobs import target_scope_condition

__all__ = [
    "JOB_SCHEDULE_STATES",
    "create_job_schedule",
    "database_utc_now",
    "get_job_schedule",
    "list_job_schedules",
    "update_job_schedule",
]

JOB_SCHEDULE_STATES = ("enabled", "paused", "archived")

# The columns a create or a change may write.
_COLUMNS = (
    "name",
    "saved_job_id",
    "saved_job_name",
    "saved_job_version",
    "playbook_id",
    "template_sha256",
    "credential_id",
    "time_zone",
    "rule_json",
    "state",
    "reason",
    "next_due_utc",
)

# A schedule with its credential's name and what its saved job is now.
_SELECT = (
    "SELECT js.*, c.name AS credential_name, s.version AS saved_job_current_version, "
    "s.commit_mode AS saved_job_commit_mode "
    "FROM job_schedules js "
    "LEFT JOIN credentials c ON c.id = js.credential_id "
    "LEFT JOIN saved_jobs s ON s.id = js.saved_job_id"
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _value(column: str, value):
    if column == "rule_json":
        return json.dumps(value or {}, sort_keys=True)
    return value


def _decode(row: dict | None) -> dict | None:
    if row is None:
        return None
    try:
        rule = json.loads(row.pop("rule_json", None) or "{}")
    except TypeError, ValueError:
        rule = {}
    row["rule"] = rule if isinstance(rule, dict) else {}
    row["saved_job_commit"] = bool(row.pop("saved_job_commit_mode", 0))
    return row


async def database_utc_now() -> datetime:
    """The database server's clock, in UTC. Schedules count from this one
    clock so that two app servers agree on what is due."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp()) AS epoch")
        row = row_to_dict(await cursor.fetchone()) or {}
        return datetime.fromtimestamp(float(row["epoch"]), UTC)
    finally:
        await db.close()


async def get_job_schedule(schedule_id: int) -> dict | None:
    """One schedule (archived ones too) with ``rule`` decoded,
    ``credential_name``, ``saved_job_current_version`` and
    ``saved_job_commit``; ``None`` when unknown. Access is the caller's to
    check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT} WHERE js.id = ?", (int(schedule_id),))  # nosec B608 - fixed text
        return _decode(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


async def list_job_schedules(
    *,
    creator_id: int | None = None,
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """The schedules that are not archived, by name. ``creator_id``: only
    that user's (``None``: everyone's, for an admin). ``group_ids``: the
    caller's readable inventory groups (object-level permissions; ``None``:
    unrestricted): every stored target of the saved job must be in them, as
    for the saved job itself."""
    conditions = ["js.state <> 'archived'"]
    params: list = []
    if creator_id is not None:
        conditions.append("js.creator_id = ?")
        params.append(int(creator_id))
    if group_ids is not None:
        ids = tuple(group_ids)
        if not ids:
            return []
        scope_sql, scope_params = target_scope_condition(ids, "1 = 1", (), "s")
        conditions.append(scope_sql)
        params.extend(scope_params)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_SELECT} WHERE {' AND '.join(conditions)} ORDER BY LOWER(js.name), js.id",  # nosec B608 - fixed clauses, values bound
            tuple(params),
        )
        return [row for row in (_decode(r) for r in rows_to_list(await cursor.fetchall())) if row is not None]
    finally:
        await db.close()


async def create_job_schedule(fields: dict, *, creator_id: int, creator_name: str) -> int:
    """Store a schedule (``fields``: the columns a change may write) owned
    by user ``creator_id``. Returns its id."""
    now = _now()
    columns = [c for c in _COLUMNS if c in fields]
    names = (*columns, "creator_id", "creator_name", "updated_by", "created_at", "updated_at")
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO job_schedules ({', '.join(names)}) "  # nosec B608 - fixed column names
            f"VALUES ({','.join('?' * len(names))}) RETURNING id",
            (*(_value(c, fields[c]) for c in columns), int(creator_id), creator_name, creator_name, now, now),
        )
        schedule_id = int(cursor.lastrowid)
        await db.commit()
        return schedule_id
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def update_job_schedule(
    schedule_id: int,
    fields: dict,
    *,
    updated_by: str,
    expected_revision: int | None = None,
    from_states: Iterable[str] = (),
) -> bool:
    """Write ``fields`` and raise the revision by one. With
    ``expected_revision`` only when the row still has that revision; with
    ``from_states`` only while it is in one of them. False, and nothing
    changed, otherwise (or when the schedule is unknown)."""
    columns = [c for c in _COLUMNS if c in fields]
    assignments = [f"{c} = ?" for c in columns] + ["updated_by = ?", "updated_at = ?", "revision = revision + 1"]
    params: list = [*(_value(c, fields[c]) for c in columns), updated_by, _now(), int(schedule_id)]
    where = "id = ?"
    if expected_revision is not None:
        where += " AND revision = ?"
        params.append(int(expected_revision))
    states = [s for s in from_states if s in JOB_SCHEDULE_STATES]
    if states:
        where += f" AND state IN ({','.join('?' * len(states))})"
        params.extend(states)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE job_schedules SET {', '.join(assignments)} WHERE {where}",  # nosec B608 - fixed column names
            tuple(params),
        )
        await db.commit()
        return bool(cursor.rowcount)
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
