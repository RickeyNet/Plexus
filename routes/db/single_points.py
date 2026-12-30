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

Times are ``TIMESTAMPTZ``, handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.path_tests import utc_text

__all__ = [
    "beat_single_point_run",
    "cancel_single_point_run",
    "finish_single_point_run",
    "get_single_point_report",
    "list_single_point_runs",
    "start_single_point_run",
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
