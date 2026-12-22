"""Monitoring poll interval overrides: storage only (the effective interval
and the due decision are ``netcontrol.poll_schedule``, the scheduler
``netcontrol.routes.monitoring``).

Columns (migration 0156): ``inventory_groups.poll_interval_seconds`` and
``hosts.poll_interval_seconds``, NULL to inherit.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.latest_rows import latest_row_lateral

__all__ = [
    "claim_poll_hosts",
    "get_last_poll_states",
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


# Hosts claimed per statement (three values each).
_CLAIM_CHUNK = 500


async def claim_poll_hosts(gaps: Mapping[int, float], now: float, *, force: bool = False) -> set[int]:
    """The hosts of ``gaps`` (host id -> seconds the claim holds) this
    server may poll now, of the app servers that share the database: a host
    is claimed when its last claim's gap has run out, and holds the claim
    for its own gap from ``now`` (epoch seconds). ``force`` (a manual
    poll): every host is claimed, whoever held it. One statement per chunk
    of hosts in host id order, so two servers that ask together get each
    host once and never wait on each other in a cycle. Hosts deleted
    meanwhile are left out. Kept in ``monitoring_poll_claims``."""
    host_ids = sorted({int(h) for h in gaps})
    if not host_ids:
        return set()
    claimed: set[int] = set()
    db = await _dbcore.get_db()
    try:
        for start in range(0, len(host_ids), _CLAIM_CHUNK):
            chunk = host_ids[start : start + _CLAIM_CHUNK]
            values = ", ".join(
                "(CAST(? AS INTEGER), CAST(? AS DOUBLE PRECISION), CAST(? AS DOUBLE PRECISION))" for _ in chunk
            )
            params: list = []
            for host_id in chunk:
                params.extend((host_id, float(now), float(now) + max(0.0, float(gaps[host_id]))))
            only_free = "" if force else "WHERE monitoring_poll_claims.next_claim_at <= excluded.claimed_at"
            cursor = await db.execute(
                f"""INSERT INTO monitoring_poll_claims (host_id, claimed_at, next_claim_at)
                    SELECT v.host_id, v.claimed_at, v.next_claim_at
                    FROM (VALUES {values}) AS v (host_id, claimed_at, next_claim_at)
                    WHERE v.host_id IN (SELECT id FROM hosts)
                    ORDER BY v.host_id
                    ON CONFLICT (host_id) DO UPDATE
                    SET claimed_at = excluded.claimed_at, next_claim_at = excluded.next_claim_at
                    {only_free}
                    RETURNING host_id""",  # noqa: S608  # nosec B608 - placeholders and a fixed clause only
                tuple(params),
            )
            claimed.update(int(row[0]) for row in await cursor.fetchall())
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
    return claimed


async def get_last_poll_states(host_ids: Iterable[int] | None = None) -> dict[int, tuple[str, str]]:
    """``(polled_at, poll_status)`` of each host's newest stored poll
    (``polled_at`` naive UTC text), by host id; hosts never polled are left
    out. One statement for every host, or for ``host_ids`` only."""
    newest = latest_row_lateral("monitoring_polls", "host_id = h.id", "p")
    sql = f"SELECT h.id AS host_id, p.polled_at, p.poll_status FROM hosts h {newest}"  # noqa: S608 - fixed fragments
    params: tuple = ()
    if host_ids is not None:
        ids = sorted({int(h) for h in host_ids})
        if not ids:
            return {}
        sql += f" WHERE h.id IN ({', '.join('?' * len(ids))})"  # nosec B608 - placeholders only
        params = tuple(ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {
        int(row["host_id"]): (str(row["polled_at"]), str(row.get("poll_status") or "ok"))
        for row in rows
        if row.get("polled_at")
    }


async def get_last_poll_times() -> dict[int, str]:
    """The ``polled_at`` of each host's newest stored poll (naive UTC text),
    by host id; hosts never polled are left out. Seeds the scheduler's due
    state after a restart."""
    return {host_id: polled_at for host_id, (polled_at, _status) in (await get_last_poll_states()).items()}
