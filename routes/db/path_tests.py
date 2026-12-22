"""Path tests: storage only (the traceroute and the rules are
``netcontrol.path_tests``, the API and the scheduler
``netcontrol.routes.path_tests``).

Tables (migration 0154):

- ``path_tests``: one row per test, its settings, its status and the state a
  run updates (the stored path, a pending new path, the path before an open
  change alert, the run streaks, which alerts are raised). ``host_id`` is
  the optional inventory host (``ON DELETE SET NULL``: the test stays,
  without a host).
- ``path_test_runs``: one row per run with its hops as JSON, kept for the
  monitoring ``retention_days`` (``purge_path_test_runs``); they go with
  their test (``ON DELETE CASCADE``).

Migration 0215 adds ``poller_id``: the remote poller that runs the test
(``NULL``: central; read with the poller's name as ``poller_name``).

Times are ``TIMESTAMPTZ``; they are handed out as ISO 8601 UTC text
(``2026-11-30T10:00:00Z``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.scalars import fetch_scalar

__all__ = [
    "claim_due_path_tests",
    "count_path_tests",
    "create_path_test",
    "delete_path_test",
    "get_path_test",
    "get_path_test_run",
    "list_path_test_runs",
    "list_path_tests",
    "path_test_name_taken",
    "purge_path_test_runs",
    "record_path_test_run",
    "update_path_test",
]

# The columns a create or an update writes from the API's fields.
_SETTING_COLUMNS = (
    "name",
    "target",
    "host_id",
    "protocol",
    "port",
    "max_hops",
    "interval_seconds",
    "enabled",
    "alert_on_change",
    "latency_warn_ms",
    "failures_to_alert",
    "poller_id",
)
# The state columns a run (or a path reset) writes.
_STATE_COLUMNS = (
    "path_signature",
    "pending_signature",
    "baseline_signature",
    "consecutive_unreached",
    "consecutive_slow",
    "alert_state",
)
_BOOL_COLUMNS = ("enabled", "alert_on_change")
_TIME_COLUMNS = ("status_since", "last_run_at", "last_changed_at", "created_at", "updated_at", "claimed_at")

_SELECT = """
    SELECT t.*, h.hostname AS hostname, rp.name AS poller_name
    FROM path_tests t LEFT JOIN hosts h ON h.id = t.host_id
    LEFT JOIN remote_pollers rp ON rp.id = t.poller_id
"""


def utc_text(value: Any) -> str | None:
    """A stored time as ``YYYY-MM-DDTHH:MM:SSZ`` (None stays None). The pool
    reads ``TIMESTAMPTZ`` as PostgreSQL's text; a datetime is taken too."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _test_row(row: dict) -> dict:
    for column in _TIME_COLUMNS:
        if column in row:
            row[column] = utc_text(row[column])
    for column in _BOOL_COLUMNS:
        row[column] = bool(row.get(column))
    row["hops"] = _loads(row.pop("last_hops", None), [])
    return row


def _run_row(row: dict) -> dict:
    row["started_at"] = utc_text(row.get("started_at"))
    row["changed"] = bool(row.get("changed"))
    row["hops"] = _loads(row.get("hops"), [])
    return row


def _values(fields: dict) -> dict:
    out = {k: fields[k] for k in _SETTING_COLUMNS if k in fields}
    for column in _BOOL_COLUMNS:
        if column in out:
            out[column] = 1 if out[column] else 0
    return out


async def list_path_tests() -> list[dict]:
    """Every test with its host's name, sorted by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " ORDER BY LOWER(t.name), t.id")
        return [_test_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_path_test(test_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " WHERE t.id = ?", (int(test_id),))
        row = await cursor.fetchone()
        return _test_row(dict(row)) if row else None
    finally:
        await db.close()


async def count_path_tests() -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) FROM path_tests")
        return int(await fetch_scalar(cursor, 0))
    finally:
        await db.close()


async def path_test_name_taken(name: str, exclude_id: int | None = None) -> bool:
    """Whether another test has ``name`` (ignoring case)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT 1 FROM path_tests WHERE LOWER(name) = LOWER(?) AND id <> ? LIMIT 1",
            (name, int(exclude_id or 0)),
        )
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def create_path_test(fields: dict, created_by: str = "") -> int:
    """Insert a test from validated fields; returns its id. Status
    ``unknown`` until its first run."""
    values = _values(fields)
    columns = [*values, "created_by"]
    params = [*values.values(), created_by]
    marks = ", ".join("?" for _ in columns)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO path_tests ({', '.join(columns)}) VALUES ({marks}) RETURNING id",  # nosec B608 - fixed column names
            tuple(params),
        )
        await db.commit()
        return int(cursor.lastrowid)
    finally:
        await db.close()


def _reset_columns() -> dict:
    return {
        "path_signature": "",
        "pending_signature": "",
        "baseline_signature": "",
        "consecutive_unreached": 0,
        "consecutive_slow": 0,
        "alert_state": "{}",
        "path_hash": "",
    }


async def update_path_test(test_id: int, fields: dict, *, reset_path: bool = False, status: str | None = None) -> None:
    """Write validated fields. ``reset_path``: the stored path, the pending
    path and the streaks start again (the target or protocol changed).
    ``status``: set the status (``unknown`` when the test is disabled), with
    ``status_since`` now when it differs."""
    values: dict[str, Any] = _values(fields)
    if reset_path:
        values.update(_reset_columns())
    sets = [f"{column} = ?" for column in values]
    params: list[Any] = list(values.values())
    if status is not None:
        sets.append("status_since = CASE WHEN status = ? THEN status_since ELSE NOW() END")
        sets.append("status = ?")
        params += [status, status]
    sets.append("updated_at = NOW()")
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE path_tests SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*params, int(test_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_path_test(test_id: int) -> bool:
    """Delete a test and its runs; whether it existed."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM path_tests WHERE id = ?", (int(test_id),))
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


async def claim_due_path_tests(
    now: datetime, stale_after_seconds: int, limit: int = 50, exclude_poller_ids: Iterable[int] = ()
) -> list[int]:
    """Claim the enabled tests that are due (never run, or
    ``last_run_at + interval_seconds <= now``) and not claimed by a run
    still going (a claim older than ``stale_after_seconds`` is taken over):
    one statement, so two app processes never claim the same test. Returns
    their ids, the longest waiting first. ``exclude_poller_ids``: the remote
    pollers whose tests central does not run now."""
    stale = now - timedelta(seconds=max(1, int(stale_after_seconds)))
    skip = sorted({int(p) for p in exclude_poller_ids})
    skip_sql = f" AND (poller_id IS NULL OR poller_id NOT IN ({', '.join('?' for _ in skip)}))" if skip else ""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE path_tests SET claimed_at = ?
               WHERE id IN (
                   SELECT id FROM path_tests
                   WHERE enabled = 1
                     AND (last_run_at IS NULL
                          OR last_run_at + make_interval(secs => interval_seconds) <= ?)
                     AND (claimed_at IS NULL OR claimed_at < ?){skip_sql}
                   ORDER BY last_run_at NULLS FIRST, id
                   LIMIT ?
                   FOR UPDATE SKIP LOCKED)
               RETURNING id""",  # nosec B608 - placeholders only
            (now, now, stale, *skip, int(limit)),
        )
        ids = [int(r[0]) for r in await cursor.fetchall()]
        await db.commit()
        return ids
    finally:
        await db.close()


async def record_path_test_run(
    test_id: int,
    *,
    started_at: datetime,
    status: str,
    hops: list[dict],
    hop_count: int,
    rtt_ms: float | None,
    changed: bool,
    path_hash: str,
    error: str,
    state: dict | None,
) -> int:
    """Store one run and update the test's status and state columns in one
    transaction; returns the run id. ``state`` (``path_tests.state_columns``
    plus ``path_hash`` of the stored path) is None for an ``error`` run,
    which leaves the stored path and the streaks as they are. Releases the
    test's claim."""
    hops_text = json.dumps(hops)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO path_test_runs
                   (path_test_id, started_at, status, hop_count, rtt_ms, changed, path_hash, hops, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (
                int(test_id),
                started_at,
                status,
                int(hop_count),
                rtt_ms,
                1 if changed else 0,
                path_hash,
                hops_text,
                error,
            ),
        )
        run_id = int(cursor.lastrowid)
        sets = [
            "status_since = CASE WHEN status = ? AND status_since IS NOT NULL THEN status_since ELSE ? END",
            "status = ?",
            "last_run_at = ?",
            "last_rtt_ms = ?",
            "last_hop_count = ?",
            "last_error = ?",
            "last_hops = ?",
            "claimed_at = NULL",
        ]
        params: list[Any] = [status, started_at, status, started_at, rtt_ms, int(hop_count), error, hops_text]
        if changed:
            sets.append("last_changed_at = ?")
            params.append(started_at)
        for column, value in (state or {}).items():
            if column in (*_STATE_COLUMNS, "path_hash"):
                sets.append(f"{column} = ?")
                params.append(value)
        await db.execute(
            f"UPDATE path_tests SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*params, int(test_id)),
        )
        await db.commit()
        return run_id
    finally:
        await db.close()


async def list_path_test_runs(
    test_id: int, since: datetime, *, changes_only: bool = False, limit: int = 500
) -> list[dict]:
    """The runs of a test since ``since``, newest first, at most ``limit``;
    ``changes_only``: only the runs that confirmed a new path."""
    where = "path_test_id = ? AND started_at >= ?"
    if changes_only:
        where += " AND changed = 1"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT id, started_at, status, hop_count, rtt_ms, changed, path_hash, hops, error
                FROM path_test_runs WHERE {where}
                ORDER BY started_at DESC, id DESC LIMIT ?""",  # nosec B608 - fixed clauses
            (int(test_id), since, int(limit)),
        )
        return [_run_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_path_test_run(test_id: int, run_id: int) -> dict | None:
    """One run of a test, or ``None`` (a run of another test included)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, started_at, status, hop_count, rtt_ms, changed, path_hash, hops, error
               FROM path_test_runs WHERE id = ? AND path_test_id = ?""",
            (int(run_id), int(test_id)),
        )
        row = await cursor.fetchone()
        return _run_row(dict(row)) if row else None
    finally:
        await db.close()


async def purge_path_test_runs(retention_days: int) -> int:
    """Delete the runs older than ``retention_days``; returns how many."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))
    return await _dbcore.chunked_delete("path_test_runs", "started_at < ?", (cutoff,))
