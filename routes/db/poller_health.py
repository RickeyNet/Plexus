"""Plexus's own poller: stored sweep figures and background loop heartbeats
(migration 0196). The figures are made by ``netcontrol.routes.monitoring``
(``_run_monitoring_poll_once``) and the heartbeats by
``netcontrol.poller_health``, which also reads them back for the System
health view."""

from __future__ import annotations

from collections.abc import Mapping

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "POLL_SWEEP_COUNTS",
    "delete_old_poll_sweeps",
    "get_loop_heartbeats",
    "list_poll_sweeps",
    "record_loop_pass",
    "record_poll_sweep",
]

# The host counts a sweep row holds, in column order.
POLL_SWEEP_COUNTS: tuple[str, ...] = (
    "targets",
    "due",
    "polled",
    "failed",
    "backed_off",
    "late",
    "not_due",
    "remote",
    "alerts_created",
)


async def record_poll_sweep(duration_seconds: float, manual: bool, counts: Mapping[str, int]) -> None:
    """Store one finished sweep: its duration, whether it was a manual poll,
    and its host counts (``POLL_SWEEP_COUNTS``; a missing one is 0)."""
    values = tuple(int(counts.get(name) or 0) for name in POLL_SWEEP_COUNTS)
    columns = ", ".join(POLL_SWEEP_COUNTS)
    marks = ", ".join("?" for _ in POLL_SWEEP_COUNTS)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            # Column list and marks come from the constant above.
            f"INSERT INTO poll_sweeps (duration_seconds, manual, {columns}) VALUES (?, ?, {marks})",  # nosec B608
            (float(duration_seconds), 1 if manual else 0, *values),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_poll_sweeps(limit: int = 50, *, manual: bool | None = None) -> list[dict]:
    """The newest sweeps first (``manual``: only manual or only scheduled ones)."""
    where = ""
    params: tuple = ()
    if manual is not None:
        where = "WHERE manual = ?"
        params = (1 if manual else 0,)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM poll_sweeps {where} ORDER BY finished_at DESC, id DESC LIMIT ?",  # nosec B608 - fixed text
            (*params, max(1, int(limit))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_old_poll_sweeps(retention_days: int) -> int:
    return await _dbcore.chunked_delete(
        "poll_sweeps",
        "finished_at < NOW() - make_interval(days => CAST(? AS INTEGER))",
        (retention_days,),
    )


async def record_loop_pass(name: str, duration_seconds: float | None, error: str = "") -> None:
    """Record a pass of background loop ``name``: finished (``error`` empty)
    or failed with the exception class ``error``."""
    db = await _dbcore.get_db()
    try:
        if error:
            await db.execute(
                """INSERT INTO loop_heartbeats (name, last_failed_at, last_error, failures)
                   VALUES (?, NOW(), ?, 1)
                   ON CONFLICT (name) DO UPDATE SET last_failed_at = excluded.last_failed_at,
                       last_error = excluded.last_error, failures = loop_heartbeats.failures + 1""",
                (name, error[:200]),
            )
        else:
            await db.execute(
                """INSERT INTO loop_heartbeats (name, last_finished_at, last_duration_seconds, passes)
                   VALUES (?, NOW(), ?, 1)
                   ON CONFLICT (name) DO UPDATE SET last_finished_at = excluded.last_finished_at,
                       last_duration_seconds = excluded.last_duration_seconds,
                       passes = loop_heartbeats.passes + 1""",
                (name, duration_seconds),
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def get_loop_heartbeats() -> dict[str, dict]:
    """Every stored heartbeat by loop name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM loop_heartbeats ORDER BY name")
        return {str(row["name"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()
