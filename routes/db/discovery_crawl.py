"""The discovery crawl's finds (``discovery_crawl_finds``, migration 0213):
devices outside the inventory that the CDP / LLDP crawl
(``netcontrol/discovery_crawl.py``) saw as neighbors, one row per address,
with their review status: ``new`` until an admin adds (``added``, with the
inventory host) or dismisses (``dismissed``) them. A later crawl refreshes
what it sees again and never changes a row's status. ``snmp_answered``:
1 the crawl walked the device and it answered, 0 it did not answer, -1 it
was not walked (past the hop or device limit).
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "FIND_STATUSES",
    "get_discovery_crawl_finds",
    "get_inventory_addresses",
    "list_discovery_crawl_finds",
    "prune_discovery_crawl_finds",
    "set_discovery_crawl_find_status",
    "upsert_discovery_crawl_finds",
]

FIND_STATUSES = ("new", "added", "dismissed")

# The columns a crawl writes for each find (``upsert_discovery_crawl_finds``).
_FIND_FIELDS = (
    "hostname",
    "platform",
    "protocol",
    "seen_from_host_id",
    "seen_from_name",
    "seen_from_ip",
    "local_interface",
    "remote_interface",
    "hops",
    "snmp_answered",
)


def _marks(n: int) -> str:
    return ",".join("?" * n)


async def get_inventory_addresses() -> set[str]:
    """Every address the inventory knows a device by: each host's address
    and its recorded interface addresses (``host_ip_aliases``)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT ip_address AS ip FROM hosts UNION SELECT ip_address AS ip FROM host_ip_aliases"
        )
        return {str(r["ip"]).strip() for r in rows_to_list(await cursor.fetchall()) if r.get("ip")}
    finally:
        await db.close()


async def upsert_discovery_crawl_finds(finds: list[dict]) -> int:
    """Store what one crawl found (dicts with ``ip_address`` and the
    ``_FIND_FIELDS``): a new address is a ``new`` row, a known one is
    refreshed and seen now, its status kept. Returns how many were new."""
    if not finds:
        return 0
    db = await _dbcore.get_db()
    try:
        ips = [str(f["ip_address"]) for f in finds]
        cursor = await db.execute(
            f"SELECT ip_address FROM discovery_crawl_finds WHERE ip_address IN ({_marks(len(ips))})",  # nosec B608 - placeholders only
            tuple(ips),
        )
        known = {r["ip_address"] for r in rows_to_list(await cursor.fetchall())}
        created = 0
        for find in finds:
            values = tuple(find.get(k) for k in _FIND_FIELDS)
            if find["ip_address"] in known:
                assignments = ", ".join(f"{k} = ?" for k in _FIND_FIELDS)
                await db.execute(
                    f"UPDATE discovery_crawl_finds SET {assignments}, last_seen = datetime('now') "  # nosec B608 - fixed column names
                    "WHERE ip_address = ?",
                    (*values, find["ip_address"]),
                )
            else:
                await db.execute(
                    f"INSERT INTO discovery_crawl_finds (ip_address, {', '.join(_FIND_FIELDS)}) "  # nosec B608 - fixed column names
                    f"VALUES ({_marks(len(_FIND_FIELDS) + 1)})",
                    (find["ip_address"], *values),
                )
                created += 1
        await db.commit()
        return created
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_discovery_crawl_finds(status: str | None = None) -> list[dict]:
    """The finds, those of one ``status`` when given, nearest hop first,
    then by address."""
    sql = "SELECT * FROM discovery_crawl_finds"
    params: tuple = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY hops, ip_address"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_discovery_crawl_finds(find_ids: Iterable[int]) -> list[dict]:
    """The finds of these ids (an unknown id is left out)."""
    ids = sorted({int(i) for i in find_ids})
    if not ids:
        return []
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM discovery_crawl_finds WHERE id IN ({_marks(len(ids))}) ORDER BY id",  # nosec B608 - placeholders only
            tuple(ids),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def set_discovery_crawl_find_status(
    find_ids: Iterable[int], status: str, *, host_ids: dict[int, int] | None = None
) -> int:
    """Set the review status of these finds; ``host_ids``: the inventory host
    each added find became (by find id). Returns the rows changed."""
    if status not in FIND_STATUSES:
        raise ValueError(f"unknown find status {status!r}")
    ids = sorted({int(i) for i in find_ids})
    if not ids:
        return 0
    host_ids = host_ids or {}
    db = await _dbcore.get_db()
    try:
        changed = 0
        for find_id in ids:
            cursor = await db.execute(
                "UPDATE discovery_crawl_finds SET status = ?, added_host_id = ? WHERE id = ?",
                (status, host_ids.get(find_id) if status == "added" else None, find_id),
            )
            changed += max(0, cursor.rowcount or 0)
        await db.commit()
        return changed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def prune_discovery_crawl_finds(inventory_addresses: Iterable[str], max_age_days: int) -> int:
    """Drop ``new`` finds the inventory now has (added another way) and
    those no crawl has seen for ``max_age_days``. Reviewed rows stay.
    Returns the rows dropped."""
    known = {str(a) for a in inventory_addresses if a}
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id, ip_address FROM discovery_crawl_finds WHERE status = 'new'",
        )
        stale = [r["id"] for r in rows_to_list(await cursor.fetchall()) if r["ip_address"] in known]
        dropped = 0
        if stale:
            cursor = await db.execute(
                f"DELETE FROM discovery_crawl_finds WHERE id IN ({_marks(len(stale))})",  # nosec B608 - placeholders only
                tuple(stale),
            )
            dropped += max(0, cursor.rowcount or 0)
        cursor = await db.execute(
            "DELETE FROM discovery_crawl_finds WHERE status = 'new' AND last_seen < datetime('now', ?)",
            (f"-{max(1, int(max_age_days))} days",),
        )
        dropped += max(0, cursor.rowcount or 0)
        await db.commit()
        return dropped
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
