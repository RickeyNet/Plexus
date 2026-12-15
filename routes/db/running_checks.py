"""Checks of running state (migration 0219): what is compared, on which
devices, and the newest result per device
(``netcontrol/routes/running_checks.py``).

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

A check row decodes to ``params`` (dict) and ``on_alerts`` (list). Readers
for a user take ``group_ids`` (the caller's readable inventory groups;
``None``: no limit) and count only results of hosts in them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.inventory import group_ids_condition
from routes.db.monitoring_modes import EFFECTIVE_MODE_SQL

__all__ = [
    "claim_due_running_checks",
    "count_running_checks",
    "create_running_check",
    "delete_running_check",
    "get_newest_metric_values",
    "get_running_check",
    "list_alert_running_checks",
    "list_running_check_results",
    "list_running_checks",
    "prune_running_check_results",
    "record_running_check_result",
    "running_check_hosts",
    "update_running_check",
]

_FIELDS = (
    "name",
    "description",
    "enabled",
    "host_id",
    "group_id",
    "read",
    "params",
    "operator",
    "expected",
    "severity",
    "interval_seconds",
    "on_alerts",
)
_COLUMNS = {"params": "params_json", "on_alerts": "on_alerts_json"}
_COLUMN_LIST = ", ".join(_COLUMNS.get(f, f) for f in _FIELDS)


def _decode(row: dict) -> dict:
    row["params"] = json.loads(row.pop("params_json") or "{}")
    row["on_alerts"] = json.loads(row.pop("on_alerts_json") or "[]")
    row["enabled"] = bool(row["enabled"])
    return row


def _values(fields: dict[str, Any]) -> tuple:
    values = []
    for name in _FIELDS:
        value = fields[name]
        values.append(json.dumps(value) if name in _COLUMNS else int(value) if name == "enabled" else value)
    return tuple(values)


async def _read(sql: str, params: tuple = ()) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _write(sql: str, params: tuple) -> list[dict]:
    """Run one ``... RETURNING`` statement and commit it."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, params)
        rows = rows_to_list(await cursor.fetchall())
        await db.commit()
        return rows
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_running_checks(*, group_ids: Iterable[int] | None = None) -> list[dict]:
    """Every check by name, with how many devices ``passing``, ``failing``
    and ``unread`` it has among the readable ones, and when one was last
    checked (``last_checked_at``)."""
    readable, params = group_ids_condition("h.group_id", group_ids)
    rows = await _read(
        f"""SELECT c.*, t.hostname, g.name AS group_name,
                   COALESCE(n.passing, 0) AS passing, COALESCE(n.failing, 0) AS failing,
                   COALESCE(n.unread, 0) AS unread, n.last_checked_at
              FROM running_checks c
              LEFT JOIN hosts t ON t.id = c.host_id
              LEFT JOIN inventory_groups g ON g.id = c.group_id
              LEFT JOIN (SELECT r.check_id, MAX(r.checked_at) AS last_checked_at,
                                SUM(CASE WHEN r.status = 'pass' THEN 1 ELSE 0 END) AS passing,
                                SUM(CASE WHEN r.status = 'fail' THEN 1 ELSE 0 END) AS failing,
                                SUM(CASE WHEN r.status = 'unread' THEN 1 ELSE 0 END) AS unread
                           FROM running_check_results r JOIN hosts h ON h.id = r.host_id
                          WHERE {readable or "1 = 1"} GROUP BY r.check_id) n ON n.check_id = c.id
             ORDER BY LOWER(c.name), c.id""",  # nosec B608 - fixed fragments, values bound
        tuple(params),
    )
    return [_decode(row) for row in rows]


async def get_running_check(check_id: int) -> dict | None:
    rows = await _read("SELECT * FROM running_checks WHERE id = ?", (int(check_id),))
    return _decode(rows[0]) if rows else None


async def count_running_checks() -> int:
    return int((await _read("SELECT COUNT(*) AS n FROM running_checks"))[0]["n"])


async def list_alert_running_checks() -> list[dict]:
    """The enabled checks that run when an alert is raised."""
    rows = await _read("SELECT * FROM running_checks WHERE enabled = 1 AND on_alerts_json <> '[]' ORDER BY id")
    return [_decode(row) for row in rows]


async def create_running_check(fields: dict[str, Any], created_by: str) -> int:
    marks = ", ".join("?" for _ in _FIELDS)
    rows = await _write(
        f"INSERT INTO running_checks ({_COLUMN_LIST}, created_by) VALUES ({marks}, ?) RETURNING id",  # nosec B608 - fixed columns
        (*_values(fields), created_by),
    )
    return int(rows[0]["id"])


async def update_running_check(check_id: int, fields: dict[str, Any], *, reset: bool) -> bool:
    """Store a check's fields. ``reset``: what it checks changed, so its
    results go, runs under way store nothing, and it is due at once."""
    sets = ", ".join(f"{_COLUMNS.get(f, f)} = ?" for f in _FIELDS)
    if reset:
        sets += ", revision = revision + 1, last_run_at = NULL"
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE running_checks SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",  # nosec B608 - fixed columns
            (*_values(fields), int(check_id)),
        )
        if reset:
            await db.execute("DELETE FROM running_check_results WHERE check_id = ?", (int(check_id),))
        await db.commit()
        return (cursor.rowcount or 0) > 0
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_running_check(check_id: int) -> bool:
    """Delete a check and its results; whether it existed."""
    return bool(await _write("DELETE FROM running_checks WHERE id = ? RETURNING id", (int(check_id),)))


async def claim_due_running_checks(now: datetime, exclude_ids: Iterable[int] = ()) -> list[dict]:
    """The enabled checks whose interval has passed, marked as run at
    ``now``: one statement, so two servers never claim the same run.
    ``exclude_ids``: the checks whose last run is still going here."""
    skip = sorted({int(i) for i in exclude_ids})
    skip_sql = f" AND id NOT IN ({', '.join('?' for _ in skip)})" if skip else ""
    rows = await _write(
        f"""UPDATE running_checks SET last_run_at = ?
             WHERE id IN (SELECT id FROM running_checks
                           WHERE enabled = 1 AND interval_seconds > 0
                             AND (last_run_at IS NULL
                                  OR last_run_at + make_interval(secs => interval_seconds) <= ?){skip_sql}
                           ORDER BY last_run_at NULLS FIRST, id
                           FOR UPDATE SKIP LOCKED)
            RETURNING *""",  # nosec B608 - placeholders only
        (now, now, *skip),
    )
    return [_decode(row) for row in rows]


async def running_check_hosts(
    *, host_id: int | None = None, group_id: int | None = None, only_host_id: int | None = None
) -> list[dict]:
    """The devices a check covers (its ``host_id``, else its ``group_id``,
    else all), each with its ``effective_mode`` and its group's poll interval
    (``group_poll_interval_seconds``); a host whose monitoring is off is left
    out. ``only_host_id``: that one, when it is covered."""
    where, params = ["1 = 1"], []
    if host_id is not None:
        where.append("h.id = ?")
        params.append(int(host_id))
    elif group_id is not None:
        where.append("h.group_id = ?")
        params.append(int(group_id))
    if only_host_id is not None:
        where.append("h.id = ?")
        params.append(int(only_host_id))
    return await _read(
        f"""SELECT * FROM (
                SELECT h.*, {EFFECTIVE_MODE_SQL} AS effective_mode,
                       g.poll_interval_seconds AS group_poll_interval_seconds
                  FROM hosts h LEFT JOIN inventory_groups g ON g.id = h.group_id
                 WHERE {" AND ".join(where)}) t
             WHERE t.effective_mode <> 'off' ORDER BY t.id""",  # nosec B608 - fixed fragments, values bound
        tuple(params),
    )


async def get_newest_metric_values(metric: str, host_ids: Iterable[int], since: datetime) -> dict[int, dict]:
    """The newest whole-device sample of ``metric`` (no labels) since
    ``since`` of each host: ``{host_id: {"value", "sampled_at"}}``."""
    ids = sorted({int(h) for h in host_ids})
    if not ids:
        return {}
    rows = await _read(
        f"""SELECT DISTINCT ON (host_id) host_id, value, sampled_at FROM metric_samples
             WHERE metric_name = ? AND labels_json = '{{}}' AND sampled_at >= ?
               AND host_id IN ({", ".join("?" for _ in ids)})
             ORDER BY host_id, sampled_at DESC""",  # nosec B608 - placeholders only
        (metric, since, *ids),
    )
    return {int(row["host_id"]): row for row in rows}


async def record_running_check_result(
    check: dict, host_id: int, *, status: str, value: float | None, detail: str, run_on: str, checked_at: datetime
) -> bool:
    """Store a device's newest result; ``status_since`` moves only when the
    status changes. False, storing nothing, when the check was deleted,
    disabled or changed since ``check`` was read, or the host is gone."""
    rows = await _write(
        """INSERT INTO running_check_results
               (check_id, host_id, status, value, detail, run_on, checked_at, status_since)
           SELECT c.id, h.id, CAST(? AS TEXT), CAST(? AS DOUBLE PRECISION), CAST(? AS TEXT), CAST(? AS TEXT),
                  CAST(? AS TIMESTAMPTZ), CAST(? AS TIMESTAMPTZ)
             FROM running_checks c, hosts h
            WHERE c.id = ? AND c.revision = ? AND c.enabled = 1 AND h.id = ?
           ON CONFLICT (check_id, host_id) DO UPDATE SET
               status_since = CASE WHEN running_check_results.status = excluded.status
                                   THEN running_check_results.status_since ELSE excluded.status_since END,
               status = excluded.status, value = excluded.value, detail = excluded.detail,
               run_on = excluded.run_on, checked_at = excluded.checked_at
           RETURNING check_id""",
        (status, value, detail, run_on, checked_at, checked_at, int(check["id"]), int(check["revision"]), int(host_id)),
    )
    return bool(rows)


async def prune_running_check_results(check: dict, keep_host_ids: Iterable[int]) -> list[int]:
    """Delete the results of devices the check no longer covers; returns
    their host ids."""
    keep = sorted({int(h) for h in keep_host_ids})
    kept = f" AND host_id NOT IN ({', '.join('?' for _ in keep)})" if keep else ""
    rows = await _write(
        f"DELETE FROM running_check_results WHERE check_id = ?{kept} RETURNING host_id",  # nosec B608 - placeholders only
        (int(check["id"]), *keep),
    )
    return [int(row["host_id"]) for row in rows]


async def list_running_check_results(check_id: int, *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The readable devices' newest results, failures first, then those not
    read, then by name."""
    readable, params = group_ids_condition("h.group_id", group_ids)
    return await _read(
        f"""SELECT r.host_id, h.hostname, h.ip_address, h.device_type, r.status, r.value, r.detail, r.run_on,
                   r.checked_at, r.status_since
              FROM running_check_results r JOIN hosts h ON h.id = r.host_id
             WHERE r.check_id = ?{f" AND {readable}" if readable else ""}
             ORDER BY CASE r.status WHEN 'fail' THEN 0 WHEN 'unread' THEN 1 ELSE 2 END,
                      LOWER(h.hostname), h.id""",  # nosec B608 - fixed fragments, values bound
        (int(check_id), *params),
    )
