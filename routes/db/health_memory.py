"""The polled health checks' per-host memory: storage only (what is
remembered and when it is written is ``netcontrol.health_memory``).

Table (migration 0151): ``health_memory``, one row per ``(host_id, scope,
item_key)``; ``value`` is JSON text, ``seen_at`` a time, passed and
returned here as Unix seconds. Rows go with their host (ON DELETE CASCADE).
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "load_health_memory",
    "save_health_memory",
]


async def load_health_memory() -> list[dict]:
    """Every row: ``host_id``, ``scope``, ``item_key``, ``value`` (JSON
    text) and ``seen_at`` (Unix seconds)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT host_id, scope, item_key, value, EXTRACT(EPOCH FROM seen_at) AS seen_at
               FROM health_memory ORDER BY host_id, scope, item_key"""
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def save_health_memory(
    upserts: Iterable[tuple[int, str, str, str, float]],
    deletes: Iterable[tuple[int, str, str]] = (),
) -> int:
    """Write ``(host_id, scope, item_key, value, seen_at)`` rows and delete
    ``(host_id, scope, item_key)`` rows in one transaction. A row of a host
    that no longer exists is skipped. Returns the number of rows given."""
    rows = list(upserts)
    gone = list(deletes)
    if not rows and not gone:
        return 0
    db = await _dbcore.get_db()
    try:
        if gone:
            await db.executemany(
                "DELETE FROM health_memory WHERE host_id = ? AND scope = ? AND item_key = ?",
                gone,
            )
        if rows:
            await db.executemany(
                """INSERT INTO health_memory (host_id, scope, item_key, value, seen_at)
                   SELECT h.id, ?, ?, ?, to_timestamp(CAST(? AS DOUBLE PRECISION))
                   FROM hosts h WHERE h.id = ?
                   ON CONFLICT (host_id, scope, item_key) DO UPDATE SET
                       value = excluded.value,
                       seen_at = excluded.seen_at""",
                [(scope, key, value, float(seen_at), int(host_id)) for host_id, scope, key, value, seen_at in rows],
            )
        await db.commit()
    finally:
        await db.close()
    return len(rows) + len(gone)
