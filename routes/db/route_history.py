"""Route table monitoring: storage only (the diff, rules and alerts are
``netcontrol.route_monitor``, the API ``netcontrol.routes.route_monitoring``).

Tables (migration 0169):

- ``route_changes``: one row per prefix added, withdrawn or changed between
  two reads of a host's route table (``change`` is ``added``,
  ``withdrawn`` or ``changed``), with the route before and after (protocol,
  next hops as comma-separated text, administrative distance, metric). Kept
  for the monitoring ``retention_days`` (``purge_route_changes``); rows go
  with their host. The current table is the host's newest
  ``route_snapshots`` row, not a copy here.
- ``route_watches``: the prefixes expected in the table of one host
  (``host_id``) or of every host of an inventory group (``group_id``), with
  an optional expected next hop. A save replaces the watches of one host or
  one group.

Times are ``TIMESTAMPTZ``, handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.path_tests import utc_text

__all__ = [
    "list_route_changes",
    "list_route_changes_between",
    "list_route_watches",
    "list_route_watches_for_host",
    "purge_route_changes",
    "record_route_changes",
    "replace_route_watches",
]

# The columns of a change row, in the order ``record_route_changes`` takes them.
CHANGE_COLUMNS = (
    "vrf",
    "prefix",
    "change",
    "protocol_before",
    "protocol_after",
    "next_hops_before",
    "next_hops_after",
    "distance_before",
    "distance_after",
    "metric_before",
    "metric_after",
)


def _change_row(row: dict) -> dict:
    row["changed_at"] = utc_text(row.get("changed_at"))
    return row


async def record_route_changes(host_id: int, rows: Sequence[Sequence[Any]], at: datetime | None = None) -> int:
    """Store the changes of one read of a host's table (each a tuple in
    ``CHANGE_COLUMNS`` order), all at ``at`` (now). Returns how many."""
    if not rows:
        return 0
    stamp = at or datetime.now(UTC)
    marks = ", ".join("?" for _ in range(len(CHANGE_COLUMNS) + 2))
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            f"""INSERT INTO route_changes (host_id, changed_at, {", ".join(CHANGE_COLUMNS)})
                VALUES ({marks})""",  # nosec B608 - fixed column names
            [(int(host_id), stamp, *row) for row in rows],
        )
        await db.commit()
    finally:
        await db.close()
    return len(rows)


async def list_route_changes(
    host_id: int,
    *,
    prefix: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 500,
) -> list[dict]:
    """A host's changes, newest first: of one ``prefix`` (any VRF) and in
    ``since`` .. ``until`` when given."""
    clauses = ["host_id = ?"]
    params: list[Any] = [int(host_id)]
    if prefix:
        clauses.append("prefix = ?")
        params.append(prefix)
    if since is not None:
        clauses.append("changed_at >= ?")
        params.append(since)
    if until is not None:
        clauses.append("changed_at <= ?")
        params.append(until)
    params.append(max(1, int(limit)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT * FROM route_changes WHERE {" AND ".join(clauses)}
                ORDER BY changed_at DESC, id DESC LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return [_change_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def list_route_changes_between(
    host_id: int, since: datetime, until: datetime, limit: int = 100_000
) -> list[dict]:
    """A host's changes after ``since`` up to ``until``, oldest first: what
    the diff between two times is computed from."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM route_changes
               WHERE host_id = ? AND changed_at > ? AND changed_at <= ?
               ORDER BY changed_at, id LIMIT ?""",
            (int(host_id), since, until, max(1, int(limit))),
        )
        return [_change_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def purge_route_changes(retention_days: int) -> int:
    """Delete the changes older than ``retention_days``; returns how many."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))
    return await _dbcore.chunked_delete("route_changes", "changed_at < ?", (cutoff,))


def _watch_row(row: dict) -> dict:
    row["created_at"] = utc_text(row.get("created_at"))
    return row


async def list_route_watches(*, host_id: int | None = None, group_id: int | None = None) -> list[dict]:
    """The watches of one host or one group (exactly one given)."""
    if (host_id is None) == (group_id is None):
        raise ValueError("give host_id or group_id")
    column, value = ("host_id", host_id) if host_id is not None else ("group_id", group_id)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM route_watches WHERE {column} = ? ORDER BY vrf, prefix, id",  # nosec B608 - fixed column
            (int(value or 0),),
        )
        return [_watch_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def list_route_watches_for_host(host_id: int, group_id: int | None) -> list[dict]:
    """The watches that apply to a host: its own and its group's."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT * FROM route_watches WHERE host_id = ? OR (group_id IS NOT NULL AND group_id = ?)
               ORDER BY vrf, prefix, id""",
            (int(host_id), int(group_id) if group_id is not None else -1),
        )
        return [_watch_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def replace_route_watches(
    watches: Iterable[dict], *, host_id: int | None = None, group_id: int | None = None, created_by: str = ""
) -> int:
    """Replace the watches of one host or one group (exactly one given)
    with ``watches`` (``prefix``, ``vrf``, ``expected_next_hop``,
    ``note``; already cleaned). Returns how many are stored."""
    if (host_id is None) == (group_id is None):
        raise ValueError("give host_id or group_id")
    column, value = ("host_id", host_id) if host_id is not None else ("group_id", group_id)
    rows = [
        (
            int(value or 0),
            str(w.get("vrf") or ""),
            str(w["prefix"]),
            str(w.get("expected_next_hop") or ""),
            str(w.get("note") or ""),
            created_by,
        )
        for w in watches
    ]
    db = await _dbcore.get_db()
    try:
        await db.execute(f"DELETE FROM route_watches WHERE {column} = ?", (int(value or 0),))  # nosec B608 - fixed column
        if rows:
            await db.executemany(
                f"""INSERT INTO route_watches ({column}, vrf, prefix, expected_next_hop, note, created_by)
                    VALUES (?, ?, ?, ?, ?, ?)""",  # nosec B608 - fixed column
                rows,
            )
        await db.commit()
    finally:
        await db.close()
    return len(rows)
