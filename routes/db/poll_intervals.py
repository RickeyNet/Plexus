"""Monitoring poll interval overrides: storage only (the effective interval
and the due decision are ``netcontrol.poll_schedule``, the scheduler
``netcontrol.routes.monitoring``).

Columns (migration 0156): ``inventory_groups.poll_interval_seconds`` and
``hosts.poll_interval_seconds``, NULL to inherit.
"""

from __future__ import annotations

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.latest_rows import latest_row_lateral

__all__ = [
    "get_last_poll_times",
    "get_poll_interval_overrides",
    "set_group_poll_interval",
    "set_host_poll_interval",
]


async def set_group_poll_interval(group_id: int, seconds: int | None) -> None:
    """Set the poll interval of a group's hosts (None: the global one)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE inventory_groups SET poll_interval_seconds = ? WHERE id = ?",
            (seconds, int(group_id)),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_host_poll_interval(host_id: int, seconds: int | None) -> None:
    """Set a host's own poll interval (None: its group's, else the global one)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("UPDATE hosts SET poll_interval_seconds = ? WHERE id = ?", (seconds, int(host_id)))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def get_poll_interval_overrides() -> list[int]:
    """Every override in use: the hosts' own, and their groups' for hosts
    with none of their own (the scheduler wakes at the shortest)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT DISTINCT COALESCE(h.poll_interval_seconds, g.poll_interval_seconds) AS seconds
               FROM hosts h
               JOIN inventory_groups g ON g.id = h.group_id
               WHERE COALESCE(h.poll_interval_seconds, g.poll_interval_seconds) IS NOT NULL"""
        )
        return [int(row["seconds"]) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_last_poll_times() -> dict[int, str]:
    """The ``polled_at`` of each host's newest stored poll (naive UTC text),
    by host id; hosts never polled are left out. Seeds the scheduler's due
    state after a restart."""
    newest = latest_row_lateral("monitoring_polls", "host_id = h.id", "p")
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT h.id AS host_id, p.polled_at FROM hosts h {newest}")  # noqa: S608 - fixed fragments
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {int(row["host_id"]): str(row["polled_at"]) for row in rows if row.get("polled_at")}
