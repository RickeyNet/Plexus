"""Critical interfaces: storage only (what they raise is
``netcontrol.interface_rules`` and the monitoring poll).

Table (migration 0152): ``critical_interfaces``, one row per interface an
operator flagged, keyed by ``(host_id, if_name)``. Rows go with their host
(ON DELETE CASCADE). The neighbor link interfaces that count as critical
with ``critical_links_auto`` on are read from ``topology_links``.
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "list_critical_interfaces",
    "list_linked_interfaces",
    "replace_critical_interfaces",
]


async def list_critical_interfaces(host_id: int | None = None) -> list[tuple[int, str]]:
    """The flagged ``(host_id, if_name)`` rows: of one host, or of every
    host (``host_id`` None)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        if host_id is None:
            cursor = await db.execute("SELECT host_id, if_name FROM critical_interfaces ORDER BY host_id, if_name")
        else:
            cursor = await db.execute(
                "SELECT host_id, if_name FROM critical_interfaces WHERE host_id = ? ORDER BY if_name",
                (int(host_id),),
            )
        return [(int(r["host_id"]), str(r["if_name"])) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def list_linked_interfaces(protocols: Iterable[str], host_id: int | None = None) -> list[tuple[int, str]]:
    """The distinct ``(host_id, interface)`` of the neighbor links of these
    protocols whose neighbor resolved to an inventory host, as the neighbor
    table names the local interface: of one host, or of every host."""
    wanted = sorted({str(p).lower() for p in protocols})
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    params: list = list(wanted)
    where = ""
    if host_id is not None:
        where = " AND source_host_id = ?"
        params.append(int(host_id))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT DISTINCT source_host_id, source_interface FROM topology_links
                WHERE target_host_id IS NOT NULL AND source_interface <> ''
                  AND LOWER(protocol) IN ({marks}){where}""",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return [(int(r["source_host_id"]), str(r["source_interface"])) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def replace_critical_interfaces(host_id: int, if_names: Iterable[str], created_by: str = "") -> int:
    """Make ``if_names`` the flagged interfaces of a host, in one
    transaction: names no longer given are removed, new ones added, the
    ones kept keep when and by whom they were flagged. Returns how many are
    flagged now."""
    names = list(dict.fromkeys(if_names))
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT if_name FROM critical_interfaces WHERE host_id = ?", (int(host_id),))
        current = {str(r["if_name"]) for r in rows_to_list(await cursor.fetchall())}
        gone = sorted(current - set(names))
        if gone:
            await db.executemany(
                "DELETE FROM critical_interfaces WHERE host_id = ? AND if_name = ?",
                [(int(host_id), name) for name in gone],
            )
        added = [name for name in names if name not in current]
        if added:
            await db.executemany(
                """INSERT INTO critical_interfaces (host_id, if_name, created_by)
                   VALUES (?, ?, ?) ON CONFLICT (host_id, if_name) DO NOTHING""",
                [(int(host_id), name, created_by) for name in added],
            )
        await db.commit()
        return len(names)
    finally:
        await db.close()
