"""
Migration 0257: the WAN links of every site, for regional ISP outages.

Adds ``site_wan_links``: per WAN link an integration reports, its site, ISP
and position as last read (``netcontrol.site_wan_links``), compared across
all sources when a site goes down (``netcontrol.regional_outage``). No
backfill: the next collection of a source writes its links, and until then
its sites are not compared. Idempotent.
"""

from __future__ import annotations

VERSION = 257
DESCRIPTION = "Site WAN links, for regional ISP outages"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS site_wan_links (
            provider    TEXT    NOT NULL,
            org_ref     INTEGER NOT NULL,
            entity_id   TEXT    NOT NULL,
            device_id   TEXT    NOT NULL,
            site_id     TEXT    NOT NULL,
            name        TEXT    NOT NULL DEFAULT '',
            isp         TEXT    NOT NULL DEFAULT '',
            isp_source  TEXT    NOT NULL DEFAULT '',
            asn         BIGINT,
            lat         REAL,
            lng         REAL,
            place       TEXT    NOT NULL DEFAULT '',
            gap_at      TEXT    NOT NULL DEFAULT '',
            PRIMARY KEY (provider, org_ref, entity_id)
        )
        """
    )
    await db.commit()
