"""
Migration 0184: AP planner, the Meraki networks of a site, APs to review and their alert.

Adds ``geo_ap_sources``: one row per Meraki network imported into the AP
planner (``UNIQUE (org_ref, network_id)``), the link between a site and the
network. It holds what a Sync and the auto-sync after each collection of the
source read the network again with (``fallback_floor_id``, ``read_radios``,
``auto_sync`` 0/1) and how the last import ended (``last_synced_at``,
``last_status`` '', ``completed``, ``partial`` or ``failed``,
``last_message``). Deleting the site or the source deletes the link;
deleting the fallback floor clears it.

Backfill: one row per source and network named by the ``vendor_ref`` of the
floors imported before (``meraki:<source id>:<network id>:<floor plan id>``,
migration 0183), on the site of the first such floor, auto-sync on.

Adds ``geo_ap_placements.needs_review`` (0/1): an AP a later import of a
network found new, until a person places it or confirms its location.

Adds ``geo_ap_alerts``: one row per site while its "access points need a
location" alert (``ap_needs_location``) is open: the APs counted and the
message sent to the notification channels.

Logic: ``netcontrol/ap_planner.py``; storage: ``routes/db/geo_aps.py``.
Idempotent.
"""

from __future__ import annotations

VERSION = 184
DESCRIPTION = "AP planner: imported Meraki networks of a site (geo_ap_sources), needs_review on APs, geo_ap_alerts"


async def up(db) -> None:
    await db.execute("ALTER TABLE geo_ap_placements ADD COLUMN IF NOT EXISTS needs_review INTEGER NOT NULL DEFAULT 0")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS geo_ap_sources (
            id                SERIAL PRIMARY KEY,
            site_id           INTEGER NOT NULL REFERENCES geo_sites(id) ON DELETE CASCADE,
            org_ref           INTEGER NOT NULL,
            network_id        TEXT    NOT NULL,
            network_name      TEXT    NOT NULL DEFAULT '',
            fallback_floor_id INTEGER DEFAULT NULL REFERENCES geo_floors(id) ON DELETE SET NULL,
            read_radios       INTEGER NOT NULL DEFAULT 1,
            auto_sync         INTEGER NOT NULL DEFAULT 1,
            last_synced_at    TEXT    DEFAULT NULL,
            last_status       TEXT    NOT NULL DEFAULT '',
            last_message      TEXT    NOT NULL DEFAULT '',
            created_at        TEXT    NOT NULL DEFAULT (NOW()::text),
            updated_at        TEXT    NOT NULL DEFAULT (NOW()::text),
            UNIQUE (org_ref, network_id)
        )
        """
    )
    # The base schema made the table without this key (meraki_orgs is a
    # migration table); named like the keys routes.database adds.
    await db.execute(
        "DO $$ BEGIN "
        "ALTER TABLE geo_ap_sources ADD CONSTRAINT fk_geo_ap_sources_org_ref_meraki_orgs "
        "FOREIGN KEY (org_ref) REFERENCES meraki_orgs(id) ON DELETE CASCADE; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_geo_ap_sources_site ON geo_ap_sources (site_id)")
    # The CASE keeps the cast from seeing a vendor_ref of another form.
    await db.execute(
        """
        INSERT INTO geo_ap_sources (site_id, org_ref, network_id, auto_sync)
        SELECT DISTINCT ON (r.org_ref, r.network_id) r.site_id, r.org_ref, r.network_id, 1
          FROM (
                SELECT f.id, f.site_id,
                       CASE WHEN split_part(f.vendor_ref, ':', 2) ~ '^[0-9]{1,9}$'
                            THEN split_part(f.vendor_ref, ':', 2)::integer END AS org_ref,
                       split_part(f.vendor_ref, ':', 3) AS network_id
                  FROM geo_floors f
                 WHERE f.vendor_ref LIKE 'meraki:%'
                   AND split_part(f.vendor_ref, ':', 4) <> ''
               ) r
          JOIN meraki_orgs o ON o.id = r.org_ref
         WHERE r.network_id <> ''
         ORDER BY r.org_ref, r.network_id, r.id
        ON CONFLICT (org_ref, network_id) DO NOTHING
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS geo_ap_alerts (
            site_id    INTEGER PRIMARY KEY REFERENCES geo_sites(id) ON DELETE CASCADE,
            ap_count   INTEGER NOT NULL DEFAULT 0,
            message    TEXT    NOT NULL DEFAULT '',
            raised_at  TEXT    NOT NULL DEFAULT (NOW()::text),
            updated_at TEXT    NOT NULL DEFAULT (NOW()::text)
        )
        """
    )
    await db.commit()
