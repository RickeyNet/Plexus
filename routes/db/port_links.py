"""What each switch port was last connected to: storage only (what it means
and when it is written is ``netcontrol.port_links``).

Table (migration 0243): ``port_last_links``, one row per ``(owner,
port_key)``. ``owner`` is ``host:<id>`` for an inventory host or
``meraki:<source id>:<serial>`` for a Meraki device; the row goes with its
host or source (ON DELETE CASCADE). ``neighbors`` is a JSON list, ``channel``
the port-channel the port is a member of ('' for none).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = ["list_port_last_links", "save_port_channels", "save_port_neighbors"]

_COLUMNS = "owner, host_id, org_ref, device_id, port_key, neighbors, channel"


async def list_port_last_links(*, host_id: int | None = None, org_ref: int | None = None) -> list[dict]:
    """The stored ports of one host, of one Meraki source, or of all."""
    where, params = "", ()
    if host_id is not None:
        where, params = "WHERE host_id = ?", (int(host_id),)
    elif org_ref is not None:
        where, params = "WHERE org_ref = ?", (int(org_ref),)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_COLUMNS} FROM port_last_links {where} ORDER BY owner, port_key",  # nosec B608 - fixed text
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _save(column: str, rows: Iterable[Mapping[str, Any]]) -> None:
    values = [
        (r["owner"], r.get("host_id"), r.get("org_ref"), r.get("device_id") or "", r["port_key"], r[column])
        for r in rows
    ]
    if not values:
        return
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            f"""INSERT INTO port_last_links
                    (owner, host_id, org_ref, device_id, port_key, {column}, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT (owner, port_key) DO UPDATE SET
                    {column} = excluded.{column}, updated_at = excluded.updated_at""",  # nosec B608 - fixed column names
            values,
        )
        await db.commit()
    finally:
        await db.close()


async def save_port_neighbors(rows: Iterable[Mapping[str, Any]]) -> None:
    """Replace the neighbors of these ports (``neighbors``: JSON text)."""
    await _save("neighbors", rows)


async def save_port_channels(rows: Iterable[Mapping[str, Any]]) -> None:
    """Set the port-channel of these ports (``channel``: '' for none)."""
    await _save("channel", rows)
