"""Routing state captures: storage only (the commands and parsers are
``netcontrol.routing_state``, the reads ``netcontrol.routes.routing_state_capture``).

Table ``routing_state_captures`` (migration 0261): one row per inventory
host, kind and change of state. ``state_json`` is the parsed state,
``state_hash`` what two equal captures share, ``status`` ``ok`` or
``unknown`` with its ``reason``, ``truncated`` whether the capture met a
storage limit. A read that finds the state unchanged writes no row and sets
``checked_at`` on the latest one. Rows go with their host.

Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text.
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "create_routing_state_capture",
    "delete_old_routing_state_captures",
    "get_latest_routing_state",
    "get_latest_routing_state_for_hosts",
    "touch_routing_state_capture",
]


async def create_routing_state_capture(
    host_id: int, kind: str, status: str, reason: str, truncated: bool, state_json: str, state_hash: str
) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO routing_state_captures
               (host_id, kind, status, reason, truncated, state_json, state_hash, captured_at, checked_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))""",
            (host_id, kind, status, reason, 1 if truncated else 0, state_json, state_hash),
        )
        await db.commit()
    finally:
        await db.close()


async def touch_routing_state_capture(capture_id: int) -> None:
    """Record that a read found the state of this capture unchanged."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE routing_state_captures SET checked_at = datetime('now') WHERE id = ?",
            (capture_id,),
        )
        await db.commit()
    finally:
        await db.close()


async def get_latest_routing_state(host_id: int) -> dict[str, dict]:
    """A host's newest capture of each kind, by kind."""
    return (await get_latest_routing_state_for_hosts([host_id])).get(int(host_id), {})


async def get_latest_routing_state_for_hosts(
    host_ids: Iterable[int], kinds: Iterable[str] | None = None
) -> dict[int, dict[str, dict]]:
    """The newest capture of each kind (of ``kinds`` only, when given) of
    each of ``host_ids``: host id -> kind -> row."""
    wanted = sorted({int(host_id) for host_id in host_ids})
    if not wanted:
        return {}
    kind_list = sorted(set(kinds)) if kinds is not None else []
    if kinds is not None and not kind_list:
        return {}
    host_marks = ",".join("?" * len(wanted))
    kind_filter = f" AND kind IN ({','.join('?' * len(kind_list))})" if kind_list else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT c.* FROM routing_state_captures c
                JOIN (SELECT MAX(id) AS id FROM routing_state_captures
                      WHERE host_id IN ({host_marks}){kind_filter}
                      GROUP BY host_id, kind) latest ON latest.id = c.id""",  # nosec B608 - placeholders only
            (*wanted, *kind_list),
        )
        found: dict[int, dict[str, dict]] = {}
        for row in rows_to_list(await cursor.fetchall()):
            found.setdefault(int(row["host_id"]), {})[str(row["kind"])] = row
        return found
    finally:
        await db.close()


async def delete_old_routing_state_captures(retention_days: int) -> int:
    """Delete the captures older than ``retention_days``, except the newest
    of those of each host and kind: an unchanged state is never written
    again, so that row is the state the host had when the kept period
    starts."""
    return await _dbcore.chunked_delete(
        "routing_state_captures",
        "captured_at < datetime('now', '-' || ? || ' days')"
        " AND EXISTS (SELECT 1 FROM routing_state_captures n"
        " WHERE n.host_id = routing_state_captures.host_id AND n.kind = routing_state_captures.kind"
        " AND n.id > routing_state_captures.id"
        " AND n.captured_at < datetime('now', '-' || ? || ' days'))",
        (retention_days, retention_days),
    )
