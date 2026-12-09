"""
Migration 0183: AP planner (Wi-Fi access points on floor plans).

Adds to ``geo_floors``:
  - width_m, height_m - the floor's physical size in meters (NULL: unknown).
  - corners - JSON ``{top_left, top_right, bottom_left, bottom_right}``, each
    ``{lat, lng}``: the image's corners on the map (a Meraki floor plan
    carries them). NULL: the floor is not georeferenced.
  - vendor_ref - ``meraki:<source id>:<network id>:<floor plan id>`` for a floor a floor
    plan import made, so a re-import updates the same floor; unique when set.

Adds ``geo_ap_placements``: one row per access point on a floor (the serial
is unique per floor when set). ``x_pct``/``y_pct`` NULL: not placed yet.
``position_source`` is ``vendor`` (from the floor's corners), ``gps`` (from
the anchors a person placed), ``manual`` or NULL; ``locked`` (0/1) keeps a
position a person set through imports. ``radios`` (planned) and
``observed`` are JSON lists of ``{band, enabled, channel, width_mhz,
power_dbm}``. ``org_ref`` names the topology source the AP came from
(cleared when the source is deleted).

Logic: ``netcontrol/ap_planner.py``; storage: ``routes/db/geo_aps.py``.
Idempotent.
"""

from __future__ import annotations

VERSION = 183
DESCRIPTION = "AP planner: floor size, corners and vendor_ref; geo_ap_placements"


async def up(db) -> None:
    await db.execute("ALTER TABLE geo_floors ADD COLUMN IF NOT EXISTS width_m DOUBLE PRECISION DEFAULT NULL")
    await db.execute("ALTER TABLE geo_floors ADD COLUMN IF NOT EXISTS height_m DOUBLE PRECISION DEFAULT NULL")
    await db.execute("ALTER TABLE geo_floors ADD COLUMN IF NOT EXISTS corners TEXT DEFAULT NULL")
    await db.execute("ALTER TABLE geo_floors ADD COLUMN IF NOT EXISTS vendor_ref TEXT DEFAULT NULL")
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_geo_floors_vendor_ref ON geo_floors (vendor_ref) "
        "WHERE vendor_ref IS NOT NULL"
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS geo_ap_placements (
            id              SERIAL PRIMARY KEY,
            floor_id        INTEGER NOT NULL REFERENCES geo_floors(id) ON DELETE CASCADE,
            org_ref         INTEGER DEFAULT NULL,
            serial          TEXT    DEFAULT NULL,
            name            TEXT    NOT NULL DEFAULT '',
            model           TEXT    NOT NULL DEFAULT '',
            mac             TEXT    NOT NULL DEFAULT '',
            x_pct           DOUBLE PRECISION DEFAULT NULL,
            y_pct           DOUBLE PRECISION DEFAULT NULL,
            position_source TEXT    DEFAULT NULL,
            locked          INTEGER NOT NULL DEFAULT 0,
            lat             DOUBLE PRECISION DEFAULT NULL,
            lng             DOUBLE PRECISION DEFAULT NULL,
            radios          TEXT    NOT NULL DEFAULT '[]',
            observed        TEXT    NOT NULL DEFAULT '[]',
            observed_at     TEXT    DEFAULT NULL,
            rf_profile      TEXT    NOT NULL DEFAULT '',
            notes           TEXT    NOT NULL DEFAULT '',
            created_at      TEXT    NOT NULL DEFAULT (NOW()::text),
            updated_at      TEXT    NOT NULL DEFAULT (NOW()::text),
            UNIQUE (floor_id, serial)
        )
        """
    )
    # The base schema made the table without this key (meraki_orgs is a
    # migration table); named like the keys routes.database adds.
    await db.execute(
        "DO $$ BEGIN "
        "ALTER TABLE geo_ap_placements ADD CONSTRAINT fk_geo_ap_placements_org_ref_meraki_orgs "
        "FOREIGN KEY (org_ref) REFERENCES meraki_orgs(id) ON DELETE SET NULL; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_geo_ap_placements_floor ON geo_ap_placements (floor_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_geo_ap_placements_serial ON geo_ap_placements (serial)")
    await db.commit()
