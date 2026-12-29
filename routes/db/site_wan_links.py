"""The WAN links of the sites every integration reports, with their ISP.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

One row per link (migration 0257), written after each collection by
``netcontrol.site_wan_links``: the ISP and position it had when it was last
read. It is kept apart from ``topology_entity_state`` because a vendor stops
reporting the links and addresses of a site that is offline, which is when
they are needed. The states are not copied here; ``load_site_links`` joins
them. Every function takes one statement (or two), whatever the number of
sites.
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "SITE_WAN_LINK_COLUMNS",
    "count_recent_drops",
    "delete_orphaned_site_wan_links",
    "last_source_seen",
    "list_host_positions",
    "list_host_sites",
    "list_site_wan_links",
    "list_source_hosts",
    "load_site_links",
    "mark_source_read_gap",
    "save_site_wan_links",
]

SITE_WAN_LINK_COLUMNS = (
    "provider",
    "org_ref",
    "entity_id",
    "device_id",
    "site_id",
    "name",
    "isp",
    "isp_source",
    "asn",
    "lat",
    "lng",
    "place",
    "country",
)
_COLUMNS = ", ".join(SITE_WAN_LINK_COLUMNS)


async def _select(sql: str, params: tuple = ()) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_site_wan_links(provider: str, org_ref: int) -> list[dict]:
    """The stored links of one source."""
    return await _select(
        f"SELECT {_COLUMNS} FROM site_wan_links WHERE provider = ? AND org_ref = ?",  # nosec B608 - fixed columns
        (provider, int(org_ref)),
    )


async def save_site_wan_links(rows: list[dict], gone: list[dict]) -> None:
    """Store ``rows`` (new or changed links) and delete ``gone``."""
    if not rows and not gone:
        return
    updates = ", ".join(f"{c} = excluded.{c}" for c in SITE_WAN_LINK_COLUMNS[3:])
    db = await _dbcore.get_db()
    try:
        if gone:
            await db.executemany(
                "DELETE FROM site_wan_links WHERE provider = ? AND org_ref = ? AND entity_id = ?",
                [(r["provider"], r["org_ref"], r["entity_id"]) for r in gone],
            )
        if rows:
            marks = ", ".join("?" for _ in SITE_WAN_LINK_COLUMNS)
            await db.executemany(
                f"""INSERT INTO site_wan_links ({_COLUMNS}) VALUES ({marks})
                    ON CONFLICT (provider, org_ref, entity_id) DO UPDATE SET {updates}""",  # nosec B608 - fixed columns
                [tuple(r[c] for c in SITE_WAN_LINK_COLUMNS) for r in rows],
            )
        await db.commit()
    finally:
        await db.close()


async def delete_orphaned_site_wan_links() -> None:
    """Delete the links whose device is no longer tracked."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """DELETE FROM site_wan_links WHERE NOT EXISTS (
                   SELECT 1 FROM topology_entity_state d
                   WHERE d.provider = site_wan_links.provider AND d.org_ref = site_wan_links.org_ref
                     AND d.entity_type = 'device' AND d.entity_id = site_wan_links.device_id)"""
        )
        await db.commit()
    finally:
        await db.close()


async def last_source_seen(provider: str, org_ref: int) -> str:
    """When the last collection of a source was tracked; "" for none."""
    rows = await _select(
        "SELECT MAX(last_seen) AS last_seen FROM topology_entity_state WHERE provider = ? AND org_ref = ?",
        (provider, int(org_ref)),
    )
    return str(rows[0]["last_seen"] or "") if rows else ""


async def mark_source_read_gap(provider: str, org_ref: int, at: str) -> None:
    """The read of the source at ``at`` came after a long time without one,
    so what it finds down went down at an unknown time before."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE site_wan_links SET gap_at = ? WHERE provider = ? AND org_ref = ?", (at, provider, int(org_ref))
        )
        await db.commit()
    finally:
        await db.close()


async def count_recent_drops(since: str) -> int:
    """How many tracked devices and uplinks, of every source, are down since
    ``since`` or later, with the open host down alerts raised since then."""
    rows = await _select(
        """SELECT (SELECT COUNT(*) FROM topology_entity_state
                   WHERE state = 'down' AND entity_type IN ('device', 'uplink') AND down_since >= ?)
                + (SELECT COUNT(*) FROM monitoring_alerts
                   WHERE acknowledged = 0 AND metric = 'host_down' AND created_at >= ?) AS n""",
        (since, since),
    )
    return int(rows[0]["n"])


async def load_site_links() -> list[dict]:
    """Every stored link of every source with the state of its device and its
    own (NULL for a link the source does not report now). A link whose device
    is no longer tracked is left out."""
    columns = ", ".join(f"l.{c}" for c in SITE_WAN_LINK_COLUMNS)
    return await _select(
        f"""SELECT {columns}, l.gap_at, d.state AS device_state, d.down_since AS device_down_since, d.last_seen,
                   u.state AS state, u.down_since AS down_since
            FROM site_wan_links l
            JOIN topology_entity_state d
              ON d.provider = l.provider AND d.org_ref = l.org_ref
             AND d.entity_type = 'device' AND d.entity_id = l.device_id
            LEFT JOIN topology_entity_state u
              ON u.provider = l.provider AND u.org_ref = l.org_ref
             AND u.entity_type = 'uplink' AND u.entity_id = l.entity_id AND u.missing = 0
            ORDER BY l.provider, l.org_ref, l.entity_id"""  # nosec B608 - fixed columns
    )


async def list_source_hosts(provider: str, org_ref: int) -> list[dict]:
    """The inventory hosts imported from a source: ``id`` and
    ``source_device_id``."""
    return await _select(
        "SELECT id, source_device_id FROM hosts WHERE source_provider = ? AND source_org_ref = ? ORDER BY id",
        (provider, int(org_ref)),
    )


async def list_host_sites(host_ids: Iterable[int]) -> dict[int, dict]:
    """The Geolocation site each of these hosts is placed at (``address``,
    ``lat``, ``lng``; the last two ``None`` without coordinates), one with
    coordinates first; a host placed at none is left out."""
    ids = sorted({int(i) for i in host_ids})
    if not ids:
        return {}
    rows = await _select(
        """SELECT p.host_id, s.address, s.lat, s.lng
           FROM geo_placements p
           JOIN geo_floors f ON f.id = p.floor_id
           JOIN geo_sites s ON s.id = f.site_id
           WHERE p.host_id = ANY(CAST(? AS bigint[]))
           ORDER BY (s.lat IS NOT NULL AND s.lng IS NOT NULL), p.id DESC""",
        (ids,),
    )
    found: dict[int, dict] = {}
    for r in rows:
        placed = r["lat"] is not None and r["lng"] is not None
        found[int(r["host_id"])] = {
            "address": str(r["address"] or ""),
            "lat": float(r["lat"]) if placed else None,
            "lng": float(r["lng"]) if placed else None,
        }
    return found


async def list_host_positions(host_ids: Iterable[int]) -> dict[int, tuple[float, float]]:
    """The position of the Geolocation site each of these hosts is placed at;
    a host placed at none, or at one without coordinates, is left out."""
    sites = await list_host_sites(host_ids)
    return {h: (s["lat"], s["lng"]) for h, s in sites.items() if s["lat"] is not None}
