"""DHCP pool utilization: storage only (the sources, levels and alerts are
``netcontrol.dhcp_pools``, the API ``netcontrol.routes.dhcp_pools``).

Tables (migration 0163):

- ``dhcp_pools``: one row per pool, keyed by ``pool_key`` (stable per
  source and pool), the current size / used / free counts, the utilization
  and the alert level with the time it was entered. ``source_ref`` names
  the read that reports the pool (an inventory host, a Meraki organization's
  appliance, an IPAM DHCP server): a save replaces every pool of one
  ``source_ref``. Rows go with their inventory host or DHCP server
  (``ON DELETE CASCADE``).
- ``dhcp_pool_samples``: size and used at each save, kept for the
  monitoring ``retention_days`` (``purge_dhcp_pool_samples``); they go with
  their pool.

Times are ``TIMESTAMPTZ``, handed out as ISO 8601 UTC text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.path_tests import utc_text
from routes.db.scalars import fetch_required_scalar

__all__ = [
    "get_dhcp_pool",
    "list_dhcp_pool_samples",
    "list_dhcp_pools",
    "purge_dhcp_pool_samples",
    "save_dhcp_pools",
]

_TIME_COLUMNS = ("level_since", "first_seen_at", "last_seen_at")

_SELECT = """
    SELECT p.*, h.hostname AS hostname, h.group_id AS group_id
    FROM dhcp_pools p LEFT JOIN hosts h ON h.id = p.host_id
"""

# The columns a save writes from a pool record.
_POOL_COLUMNS = (
    "pool_key",
    "source",
    "source_ref",
    "host_id",
    "dhcp_server_id",
    "device_name",
    "site",
    "pool_name",
    "subnet",
    "address_range",
    "vlan",
    "size",
    "used",
    "free",
    "utilization_pct",
    "level",
)


def _row(row: dict) -> dict:
    for column in _TIME_COLUMNS:
        if column in row:
            row[column] = utc_text(row[column])
    return row


async def list_dhcp_pools(*, host_id: int | None = None, source_ref: str | None = None) -> list[dict]:
    """The pools (of one host or one source), with the host's name and
    group, the most used first."""
    clauses: list[str] = []
    params: list[Any] = []
    if host_id is not None:
        clauses.append("p.host_id = ?")
        params.append(int(host_id))
    if source_ref is not None:
        clauses.append("p.source_ref = ?")
        params.append(str(source_ref))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            _SELECT + where + " ORDER BY p.utilization_pct DESC, p.device_name, p.pool_name, p.id",  # nosec B608 - fixed clauses
            tuple(params),
        )
        return [_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_dhcp_pool(pool_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " WHERE p.id = ?", (int(pool_id),))
        row = await cursor.fetchone()
        return _row(dict(row)) if row else None
    finally:
        await db.close()


async def save_dhcp_pools(source_ref: str, pools: list[dict], *, now: datetime | None = None) -> list[dict]:
    """Make ``pools`` the pools of ``source_ref`` in one transaction: each
    one upserted by ``pool_key`` (``level_since`` moves when its level
    changes) with a sample of its size and use; every other pool of the
    source deleted. A pool naming an inventory host or DHCP server that no
    longer exists is stored without it. Returns the deleted rows
    (``pool_key``, ``level``, ``host_id``)."""
    moment = now or datetime.now(UTC)
    db = await _dbcore.get_db()
    try:
        host_ids = {int(p["host_id"]) for p in pools if p.get("host_id")}
        server_ids = {int(p["dhcp_server_id"]) for p in pools if p.get("dhcp_server_id")}
        known_hosts: set[int] = set()
        known_servers: set[int] = set()
        if host_ids:
            marks = ", ".join("?" for _ in host_ids)
            cursor = await db.execute(f"SELECT id FROM hosts WHERE id IN ({marks})", tuple(host_ids))  # nosec B608
            known_hosts = {int(r["id"]) for r in rows_to_list(await cursor.fetchall())}
        if server_ids:
            marks = ", ".join("?" for _ in server_ids)
            cursor = await db.execute(
                f"SELECT id FROM dhcp_servers WHERE id IN ({marks})",  # nosec B608 - placeholders only
                tuple(server_ids),
            )
            known_servers = {int(r["id"]) for r in rows_to_list(await cursor.fetchall())}
        keys: list[str] = []
        for pool in pools:
            values = {column: pool.get(column) for column in _POOL_COLUMNS}
            values["source_ref"] = source_ref
            if values["host_id"] and int(values["host_id"]) not in known_hosts:
                values["host_id"] = None
            if values["dhcp_server_id"] and int(values["dhcp_server_id"]) not in known_servers:
                values["dhcp_server_id"] = None
            for column in ("device_name", "site", "pool_name", "subnet", "address_range", "vlan"):
                values[column] = str(values[column] or "")
            columns = [*values, "level_since", "first_seen_at", "last_seen_at"]
            params = [*values.values(), moment, moment, moment]
            updates = ", ".join(f"{c} = excluded.{c}" for c in _POOL_COLUMNS if c not in ("pool_key", "level"))
            cursor = await db.execute(
                f"""INSERT INTO dhcp_pools ({", ".join(columns)})
                    VALUES ({", ".join("?" for _ in columns)})
                    ON CONFLICT (pool_key) DO UPDATE SET {updates},
                        level_since = CASE WHEN dhcp_pools.level = excluded.level
                                           THEN dhcp_pools.level_since ELSE excluded.level_since END,
                        level = excluded.level,
                        last_seen_at = excluded.last_seen_at
                    RETURNING id""",  # nosec B608 - fixed column names
                tuple(params),
            )
            pool_id = int(await fetch_required_scalar(cursor, "DHCP pool upsert"))
            await db.execute(
                "INSERT INTO dhcp_pool_samples (pool_id, sampled_at, size, used) VALUES (?, ?, ?, ?)",
                (pool_id, moment, int(values["size"] or 0), int(values["used"] or 0)),
            )
            keys.append(str(values["pool_key"]))
        cursor = await db.execute(
            "SELECT id, pool_key, level, host_id FROM dhcp_pools WHERE source_ref = ?", (source_ref,)
        )
        gone = [r for r in rows_to_list(await cursor.fetchall()) if r["pool_key"] not in set(keys)]
        if gone:
            await db.executemany("DELETE FROM dhcp_pools WHERE id = ?", [(int(r["id"]),) for r in gone])
        await db.commit()
        return [{"pool_key": r["pool_key"], "level": r["level"], "host_id": r["host_id"]} for r in gone]
    finally:
        await db.close()


async def list_dhcp_pool_samples(pool_id: int, since: datetime, *, limit: int = 5000) -> list[dict]:
    """The samples of a pool since ``since``, oldest first (the newest
    ``limit`` when there are more)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT sampled_at, size, used FROM (
                   SELECT sampled_at, size, used FROM dhcp_pool_samples
                   WHERE pool_id = ? AND sampled_at >= ?
                   ORDER BY sampled_at DESC LIMIT ?
               ) s ORDER BY sampled_at""",
            (int(pool_id), since, int(limit)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        row["sampled_at"] = utc_text(row["sampled_at"])
    return rows


async def purge_dhcp_pool_samples(retention_days: int) -> int:
    """Delete the samples older than ``retention_days``; returns how many."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(retention_days)))
    return await _dbcore.chunked_delete("dhcp_pool_samples", "sampled_at < ?", (cutoff,))
