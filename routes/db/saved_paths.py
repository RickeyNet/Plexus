"""Saved paths: storage only (the API, the runs and the scheduler are
``netcontrol.routes.saved_paths``, the comparison ``netcontrol.trace_compare``).

Tables (migration 0220):

- ``saved_paths``: one row per saved trace: what it asks, its schedule and
  the state a run updates. ``expected_run_id`` is the run its result is
  compared with, ``last_run_id`` the newest run over today's data.
- ``saved_path_runs``: its results. A run that says the same as the newest
  one counts on that row (``run_count``, ``last_seen_at``); a run as of a
  past date (``as_of``) always has a row of its own and never touches the
  path's state. Kept for the monitoring ``retention_days`` after they were
  last seen, the expected and the newest run of a path for good.

Times are ``TIMESTAMPTZ``, handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.path_tests import utc_text
from routes.db.scalars import fetch_scalar

__all__ = [
    "accept_saved_path_run",
    "claim_due_saved_paths",
    "count_saved_paths",
    "create_saved_path",
    "delete_saved_path",
    "fail_saved_path_run",
    "get_saved_path",
    "get_saved_path_run",
    "list_saved_path_last_results",
    "list_saved_path_runs",
    "list_saved_paths",
    "purge_saved_path_runs",
    "record_past_saved_path_run",
    "record_saved_path_run",
    "saved_path_name_taken",
    "set_saved_path_alerted",
    "update_saved_path",
]

_FLOW_COLUMNS = (
    "source",
    "source_node",
    "destination",
    "destination_node",
    "destination_app",
    "protocol",
    "port",
    "source_user",
)
_SETTING_COLUMNS = ("name", "scheduled", "interval_seconds", "alert_on_change")
_BOOL_COLUMNS = ("scheduled", "alert_on_change", "alerted")
_TIME_COLUMNS = ("last_run_at", "last_changed_at", "claimed_at", "created_at", "updated_at")
_RUN_COLUMNS = "id, saved_path_id, started_at, last_seen_at, run_count, as_of, verdict, summary, changed"


def _path_row(row: dict) -> dict:
    for column in _TIME_COLUMNS:
        row[column] = utc_text(row.get(column))
    for column in _BOOL_COLUMNS:
        row[column] = bool(row.get(column))
    return row


def _run_row(row: dict) -> dict:
    for column in ("started_at", "last_seen_at", "as_of"):
        row[column] = utc_text(row.get(column))
    row["changed"] = bool(row.get("changed"))
    if "result" in row:
        row["result"] = json.loads(row["result"] or "{}")
    return row


def _values(fields: dict, columns: tuple[str, ...]) -> dict[str, Any]:
    return {k: int(fields[k]) if k in _BOOL_COLUMNS else fields[k] for k in columns if k in fields}


async def _write(sql: str, params: tuple) -> int:
    """Run one statement and commit; returns how many rows it touched."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, params)
        await db.commit()
        return cursor.rowcount or 0
    finally:
        await db.close()


async def list_saved_paths() -> list[dict]:
    """Every saved path, sorted by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM saved_paths ORDER BY LOWER(name), id")
        return [_path_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_saved_path(path_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM saved_paths WHERE id = ?", (int(path_id),))
        row = row_to_dict(await cursor.fetchone())
        return _path_row(row) if row else None
    finally:
        await db.close()


async def count_saved_paths() -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        return int(await fetch_scalar(await db.execute("SELECT COUNT(*) FROM saved_paths"), 0))
    finally:
        await db.close()


async def saved_path_name_taken(name: str, exclude_id: int | None = None) -> bool:
    """Whether another saved path has ``name`` (ignoring case)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT 1 FROM saved_paths WHERE LOWER(name) = LOWER(?) AND id <> ? LIMIT 1", (name, int(exclude_id or 0))
        )
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def create_saved_path(fields: dict, created_by: str = "") -> int:
    """Insert a saved path from validated fields; returns its id."""
    values = {**_values(fields, (*_FLOW_COLUMNS, *_SETTING_COLUMNS)), "created_by": created_by}
    marks = ", ".join("?" for _ in values)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO saved_paths ({', '.join(values)}) VALUES ({marks}) RETURNING id",  # nosec B608 - fixed column names
            tuple(values.values()),
        )
        await db.commit()
        return int(cursor.lastrowid)
    finally:
        await db.close()


async def update_saved_path(path_id: int, fields: dict) -> None:
    """Write the name, the schedule and the alert choice. What the path asks
    never changes: its runs answer that question."""
    values = _values(fields, _SETTING_COLUMNS)
    sets = ", ".join([*(f"{c} = ?" for c in values), "updated_at = NOW()"])
    await _write(
        f"UPDATE saved_paths SET {sets} WHERE id = ?",  # nosec B608 - fixed column names
        (*values.values(), int(path_id)),
    )


async def delete_saved_path(path_id: int) -> None:
    """Delete a saved path and its runs."""
    await _write("DELETE FROM saved_paths WHERE id = ?", (int(path_id),))


async def claim_due_saved_paths(now: datetime, stale_after_seconds: int, limit: int) -> list[dict]:
    """Claim the scheduled paths that are due and not being run (a claim
    older than ``stale_after_seconds`` died with its process), the longest
    waiting first: one statement, so two servers never run the same path."""
    stale = now - timedelta(seconds=stale_after_seconds)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE saved_paths SET claimed_at = ?
               WHERE id IN (
                   SELECT id FROM saved_paths
                   WHERE scheduled = 1
                     AND (last_run_at IS NULL OR last_run_at + make_interval(secs => interval_seconds) <= ?)
                     AND (claimed_at IS NULL OR claimed_at < ?)
                   ORDER BY last_run_at NULLS FIRST, id
                   LIMIT ?
                   FOR UPDATE SKIP LOCKED)
               RETURNING *""",
            (now, now, stale, int(limit)),
        )
        rows = [_path_row(r) for r in rows_to_list(await cursor.fetchall())]
        await db.commit()
        return rows
    finally:
        await db.close()


async def _insert_run(
    db: Any, path_id: int, started_at: datetime, run: dict, *, changed: bool, as_of: datetime | None
) -> int:
    cursor = await db.execute(
        """INSERT INTO saved_path_runs
               (saved_path_id, started_at, last_seen_at, as_of, verdict, summary, changed, fingerprint, result)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
        (
            int(path_id),
            started_at,
            started_at,
            as_of,
            run["verdict"],
            run["summary"],
            int(changed),
            run["fingerprint"],
            json.dumps(run["result"]),
        ),
    )
    return int(cursor.lastrowid)


async def _stored_run(db: Any, run_id: int | None) -> dict | None:
    if run_id is None:
        return None
    cursor = await db.execute("SELECT id, fingerprint, result FROM saved_path_runs WHERE id = ?", (int(run_id),))
    row = row_to_dict(await cursor.fetchone())
    return {**row, "result": json.loads(row["result"] or "{}")} if row else None


async def record_saved_path_run(
    path_id: int, *, started_at: datetime, run: dict, differs: Callable[[dict, dict], bool]
) -> dict | None:
    """Store a run over today's data (``run``: ``verdict``, ``summary``,
    ``fingerprint``, ``result``) and the path's state, under a lock on the
    path, so two runs at once are stored one after the other.

    Returns ``run_id``, ``changed`` (``differs`` from the run before),
    ``unexpected`` (differs from the expected run), ``expected`` (that run's
    result) and the path's ``alerted``, ``scheduled`` and ``alert_on_change``
    as they are now; ``None`` when the path is gone. The first run becomes
    the expected one."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT last_run_id, expected_run_id, alerted, scheduled, alert_on_change"
            " FROM saved_paths WHERE id = ? FOR UPDATE",
            (int(path_id),),
        )
        path = row_to_dict(await cursor.fetchone())
        if path is None:
            await db.rollback()
            return None
        last = await _stored_run(db, path["last_run_id"])
        expected = await _stored_run(db, path["expected_run_id"])
        changed = last is not None and differs(last["result"], run["result"])
        if last is not None and last["fingerprint"] == run["fingerprint"]:
            run_id = int(last["id"])
            await db.execute(
                "UPDATE saved_path_runs SET last_seen_at = ?, run_count = run_count + 1 WHERE id = ?",
                (started_at, run_id),
            )
        else:
            run_id = await _insert_run(db, path_id, started_at, run, changed=changed, as_of=None)
        unexpected = expected is not None and differs(expected["result"], run["result"])
        sets = ["last_run_id = ?", "expected_run_id = ?", "status = ?", "verdict = ?", "summary = ?", "last_run_at = ?"]
        params: list[Any] = [
            run_id,
            int(expected["id"]) if expected else run_id,
            "changed" if unexpected else "expected",
            run["verdict"],
            run["summary"],
            started_at,
        ]
        if changed:
            sets.append("last_changed_at = ?")
            params.append(started_at)
        await db.execute(
            f"UPDATE saved_paths SET {', '.join(sets)}, last_error = '', claimed_at = NULL WHERE id = ?",  # nosec B608 - fixed column names
            (*params, int(path_id)),
        )
        await db.commit()
        return {
            "run_id": run_id,
            "changed": changed,
            "unexpected": unexpected,
            "expected": expected["result"] if expected else run["result"],
            **{key: bool(path[key]) for key in ("alerted", "scheduled", "alert_on_change")},
        }
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def record_past_saved_path_run(path_id: int, *, started_at: datetime, as_of: datetime, run: dict) -> int:
    """Store a run as of a past date; the path's state stays as it is."""
    db = await _dbcore.get_db()
    try:
        run_id = await _insert_run(db, path_id, started_at, run, changed=False, as_of=as_of)
        await db.commit()
        return run_id
    finally:
        await db.close()


async def fail_saved_path_run(path_id: int, started_at: datetime, error: str) -> None:
    """A run that gave no result: the path's status is ``error`` until one
    does; its runs and its alert stay as they are."""
    await _write(
        "UPDATE saved_paths SET status = 'error', last_error = ?, last_run_at = ?, claimed_at = NULL WHERE id = ?",
        (error, started_at, int(path_id)),
    )


async def set_saved_path_alerted(path_id: int, alerted: bool) -> None:
    await _write("UPDATE saved_paths SET alerted = ? WHERE id = ?", (int(alerted), int(path_id)))


async def accept_saved_path_run(path_id: int) -> bool:
    """Make the newest run the expected one; False when there is none yet."""
    touched = await _write(
        """UPDATE saved_paths
           SET expected_run_id = last_run_id, alerted = 0, updated_at = NOW(),
               status = CASE WHEN status = 'changed' THEN 'expected' ELSE status END
           WHERE id = ? AND last_run_id IS NOT NULL""",
        (int(path_id),),
    )
    return touched > 0


async def list_saved_path_runs(path_id: int, limit: int) -> list[dict]:
    """The runs of a path without their results, newest first."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_RUN_COLUMNS} FROM saved_path_runs WHERE saved_path_id = ? ORDER BY id DESC LIMIT ?",  # nosec B608 - fixed column names
            (int(path_id), int(limit)),
        )
        return [_run_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_saved_path_run(path_id: int, run_id: int) -> dict | None:
    """One run with its result, or ``None`` (a run of another path included)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_RUN_COLUMNS}, result FROM saved_path_runs WHERE id = ? AND saved_path_id = ?",  # nosec B608 - fixed column names
            (int(run_id), int(path_id)),
        )
        row = row_to_dict(await cursor.fetchone())
        return _run_row(row) if row else None
    finally:
        await db.close()


async def list_saved_path_last_results() -> dict[int, dict]:
    """The result of the newest run over today's data of every saved path
    that has one, by path id."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT p.id, r.result FROM saved_paths p JOIN saved_path_runs r ON r.id = p.last_run_id"
        )
        return {int(r["id"]): json.loads(r["result"] or "{}") for r in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def purge_saved_path_runs(retention_days: int) -> int:
    """Delete the runs last seen more than ``retention_days`` ago, except the
    expected and the newest run of each path; returns how many."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))
    return await _dbcore.chunked_delete(
        "saved_path_runs",
        "last_seen_at < ? AND NOT EXISTS (SELECT 1 FROM saved_paths p WHERE p.id = saved_path_runs.saved_path_id"
        " AND saved_path_runs.id IN (p.expected_run_id, p.last_run_id))",
        (cutoff,),
    )
