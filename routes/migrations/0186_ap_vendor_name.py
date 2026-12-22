"""
Migration 0186: AP planner, the Meraki name of an access point.

Adds to ``geo_ap_placements``:

- ``vendor_name``: the name Meraki last reported for the AP. A ``name`` equal
  to it follows Meraki on the next sync; another one was given in Plexus and
  stays.
- ``vendor_name_kept``: the Meraki name a person chose to keep their own name
  over ('' = not decided). Meraki renaming the AP makes the two columns differ
  again, so the choice is asked for again.

No backfill: '' is "not known yet", until the next sync of the AP.

Logic: ``netcontrol/ap_planner.py``; storage: ``routes/db/geo_aps.py``.
Idempotent.
"""

from __future__ import annotations

VERSION = 186
DESCRIPTION = "AP planner: the Meraki name of an AP (vendor_name, vendor_name_kept)"


async def up(db) -> None:
    await db.execute("ALTER TABLE geo_ap_placements ADD COLUMN IF NOT EXISTS vendor_name TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE geo_ap_placements ADD COLUMN IF NOT EXISTS vendor_name_kept TEXT NOT NULL DEFAULT ''")
    await db.commit()
