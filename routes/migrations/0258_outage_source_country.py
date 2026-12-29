"""
Migration 0258: the country of a site's WAN link, for outside outage sources.

Adds ``site_wan_links.country``: the two-letter country code a vendor gives
for a link's site, asked about by ``netcontrol.outage_sources``. No backfill:
the next collection of a source writes it. Idempotent.
"""

from __future__ import annotations

VERSION = 258
DESCRIPTION = "Country of a site's WAN links"


async def up(db) -> None:
    await db.execute("ALTER TABLE site_wan_links ADD COLUMN IF NOT EXISTS country TEXT NOT NULL DEFAULT ''")
    await db.commit()
