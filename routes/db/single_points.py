"""Single point of failure runs: storage only (the check is
``netcontrol.single_points``, the run and the API
``netcontrol.routes.single_points``).

Table ``single_point_runs`` (migration 0268): one row per run of the check.
``status`` is ``running``, ``done``, ``cancelled``, ``incomplete`` (the time
limit ended it), ``interrupted`` (its server stopped) or ``failed``. Only
one row is ``running`` at a time, on every server of one database: a unique
index says so. The run that holds it writes ``claimed_at`` as it works; one
whose claim is older than the caller's limit died with its server and is
marked ``interrupted`` by whoever looks next. ``result`` is the list as
JSON, empty until the run ends.

Table ``single_point_states`` (migration 0269): what the check last decided
for each device, link and circuit (``kind``, ``ref``), written by
``netcontrol.routes.single_point_watch``. ``state`` is ``redundant`` or
``single_point``; ``lost``: it was redundant before, so it lost a backup;
``suspect``: a loss seen once while part of the map was missing, not yet
confirmed; ``alerted``: its alert is open; ``absent_since``: since when the
check no longer lists it; ``accepted_*``: who accepted it as a known single
point, when and why.

Times are ``TIMESTAMPTZ``, handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.path_tests import utc_text

__all__ = [
    "beat_single_point_run",
    "cancel_single_point_run",
    "finish_single_point_run",
    "accept_single_point",
    "get_single_point_report",
    "list_single_point_states",
    "list_single_point_runs",
    "save_single_point_states",
    "start_single_point_run",
    "unaccept_single_point",
]

_COLUMNS = "id, status, started_by, started_at, finished_at, claimed_at, cancel_requested, done, total, phase, error"
_INTERRUPTED = "The server stopped while the check was running. Run it again."


def _row(row: dict) -> dict:
    for column in ("started_at", "finished_at", "claimed_at"):
        row[column] = utc_text(row.get(column))
    row["cancel_requested"] = bool(row.get("cancel_requested"))
    if "result" in row:
        row["result"] = json.loads(row["result"] or "{}")
    return row


async def _release(db: Any, now: datetime, stale_after_seconds: int) -> None:
    """Mark the run whose claim died with its server as interrupted."""
    await db.execute(
        """UPDATE single_point_runs SET status = 'interrupted', finished_at = ?, error = ?
           WHERE status = 'running' AND claimed_at < ?""",
        (now, _INTERRUPTED, now - timedelta(seconds=stale_after_seconds)),
    )


async def start_single_point_run(started_by: str, now: datetime, stale_after_seconds: int, keep: int) -> int | None:
    """Claim the one running slot for a new run and return its id; ``None``
    while another run holds it. The newest ``keep`` runs are kept."""
    db = await _dbcore.get_db()
    try:
        await _release(db, now, stale_after_seconds)
        cursor = await db.execute(
            """INSERT INTO single_point_runs (status, started_by, started_at, claimed_at)
               VALUES ('running', ?, ?, ?)
               ON CONFLICT DO NOTHING RETURNING id""",
            (started_by, now, now),
        )
        row = row_to_dict(await cursor.fetchone())
        if row:
            await db.execute(
                "DELETE FROM single_point_runs WHERE id NOT IN "
                "(SELECT id FROM single_point_runs ORDER BY id DESC LIMIT ?)",
                (int(keep),),
            )
        await db.commit()
        return int(row["id"]) if row else None
    finally:
        await db.close()


async def beat_single_point_run(run_id: int, done: int, total: int, phase: str, now: datetime) -> bool:
    """Record the progress of a run and renew its claim. False when it must
    stop: someone asked to cancel it, or it is no longer the running one."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE single_point_runs SET done = ?, total = ?, phase = ?, claimed_at = ?
               WHERE id = ? AND status = 'running' RETURNING cancel_requested""",
            (int(done), int(total), phase, now, int(run_id)),
        )
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return bool(row) and not row["cancel_requested"]
    finally:
        await db.close()


async def finish_single_point_run(
    run_id: int, status: str, now: datetime, *, result: dict | None = None, error: str = "", done: int | None = None
) -> bool:
    """End a run that is still the running one, with what it found. False
    when it is not: a run marked interrupted keeps that state."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE single_point_runs
               SET status = ?, finished_at = ?, result = ?, error = ?, done = COALESCE(?, done)
               WHERE id = ? AND status = 'running'""",
            (status, now, json.dumps(result) if result is not None else "", error, done, int(run_id)),
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


async def cancel_single_point_run(run_id: int) -> bool:
    """Ask the running run to stop; it does at its next step and keeps what
    it has finished. False when it is not running."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE single_point_runs SET cancel_requested = 1 WHERE id = ? AND status = 'running'", (int(run_id),)
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


async def list_single_point_runs(now: datetime, stale_after_seconds: int, limit: int = 10) -> list[dict]:
    """The newest runs without their results, newest first, after a run
    whose server stopped is marked interrupted."""
    db = await _dbcore.get_db()
    try:
        await _release(db, now, stale_after_seconds)
        await db.commit()
        cursor = await db.execute(
            f"SELECT {_COLUMNS} FROM single_point_runs ORDER BY id DESC LIMIT ?",  # nosec B608 - fixed column names
            (int(limit),),
        )
        return [_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_single_point_report() -> dict | None:
    """The newest run that has a list, with it (``result``): one that is
    done, was cancelled or met the time limit."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_COLUMNS}, result FROM single_point_runs "  # nosec B608 - fixed column names
            "WHERE result <> '' ORDER BY id DESC LIMIT 1"
        )
        row = row_to_dict(await cursor.fetchone())
        return _row(row) if row else None
    finally:
        await db.close()


# ── What the check last decided for each element ─────────────────────────────

_STATE_COLUMNS = (
    "kind, ref, label, state, lost, suspect, alerted, host_id, summary, changed_at, absent_since, "
    "accepted_reason, accepted_by, accepted_at"
)
_STATE_TIMES = ("changed_at", "absent_since", "accepted_at")


def _state(row: dict) -> dict:
    for column in _STATE_TIMES:
        row[column] = utc_text(row.get(column))
    for column in ("lost", "suspect", "alerted"):
        row[column] = bool(row.get(column))
    return row


def _when(value: Any) -> datetime | None:
    """A time as the pool takes it: the text ``_state`` hands out is read back."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


async def list_single_point_states() -> list[dict]:
    """Every element the check has judged, with what it last decided."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_STATE_COLUMNS} FROM single_point_states ORDER BY kind, ref"  # nosec B608 - fixed column names
        )
        return [_state(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def save_single_point_states(
    rows: list[dict], *, unaccepted: Iterable[tuple[str, str]] = (), forgotten: Iterable[tuple[str, str]] = ()
) -> None:
    """Write what a run decided: ``rows`` are added or replace the row of
    their ``kind`` and ``ref``, all but who accepted it, which only
    ``accept_single_point`` and ``unaccept_single_point`` write and
    ``unaccepted`` clears (an element whose backup is back). ``forgotten``
    rows are deleted."""
    db = await _dbcore.get_db()
    try:
        for row in rows:
            await db.execute(
                """INSERT INTO single_point_states
                       (kind, ref, label, state, lost, suspect, alerted, host_id, summary, changed_at, absent_since)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(kind, ref) DO UPDATE SET
                       label = excluded.label, state = excluded.state, lost = excluded.lost,
                       suspect = excluded.suspect, alerted = excluded.alerted, host_id = excluded.host_id,
                       summary = excluded.summary, changed_at = excluded.changed_at,
                       absent_since = excluded.absent_since""",
                (
                    str(row["kind"]),
                    str(row["ref"]),
                    str(row.get("label") or ""),
                    str(row["state"]),
                    int(bool(row.get("lost"))),
                    int(bool(row.get("suspect"))),
                    int(bool(row.get("alerted"))),
                    row.get("host_id"),
                    str(row.get("summary") or ""),
                    _when(row.get("changed_at")),
                    _when(row.get("absent_since")),
                ),
            )
        for kind, ref in unaccepted:
            await db.execute(
                """UPDATE single_point_states SET accepted_reason = '', accepted_by = '', accepted_at = NULL
                   WHERE kind = ? AND ref = ?""",
                (str(kind), str(ref)),
            )
        for kind, ref in forgotten:
            await db.execute("DELETE FROM single_point_states WHERE kind = ? AND ref = ?", (str(kind), str(ref)))
        await db.commit()
    finally:
        await db.close()


async def accept_single_point(kind: str, ref: str, reason: str, accepted_by: str, now: datetime) -> dict | None:
    """Accept a single point as known, with why, and mark its alert closed.
    The row; ``None`` when the check does not hold it as a single point."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE single_point_states
                SET accepted_reason = ?, accepted_by = ?, accepted_at = ?, alerted = 0
                WHERE kind = ? AND ref = ? AND state = 'single_point'
                RETURNING {_STATE_COLUMNS}""",  # nosec B608 - fixed column names
            (reason, accepted_by, now, str(kind), str(ref)),
        )
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return _state(row) if row else None
    finally:
        await db.close()


async def unaccept_single_point(kind: str, ref: str) -> dict | None:
    """Take back the acceptance of a single point. The row; ``None`` when it
    is not accepted."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE single_point_states SET accepted_reason = '', accepted_by = '', accepted_at = NULL
                WHERE kind = ? AND ref = ? AND accepted_reason <> ''
                RETURNING {_STATE_COLUMNS}""",  # nosec B608 - fixed column names
            (str(kind), str(ref)),
        )
        row = row_to_dict(await cursor.fetchone())
        await db.commit()
        return _state(row) if row else None
    finally:
        await db.close()
