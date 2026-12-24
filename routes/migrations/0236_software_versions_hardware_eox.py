"""
Migration 0236: tracked devices, the vendor's hardware end-of-life status.

Adds to ``software_versions``:

- ``eox_status``: the end-of-sale / end-of-support status the vendor reports
  for the device's hardware (``end_of_sale``, ``end_of_support`` or
  ``near_end_of_support``; '' = none reported).
- ``eox_end_of_sale``, ``eox_end_of_support``: its dates as ``YYYY-MM-DD``
  ('' = not given).

Read for Meraki devices from the Dashboard's organization inventory
(``netcontrol/integrations/meraki/eox.py``) and written by the software
refresh through ``routes/db/software.py``. No backfill: '' until the refresh
that follows a collection which read the status. Idempotent.
"""

from __future__ import annotations

VERSION = 236
DESCRIPTION = "Tracked devices: the vendor's hardware end-of-sale and end-of-support status"


async def up(db) -> None:
    # software_versions is created by migration 0067, not the base SCHEMA, so
    # its columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- software_versions is not in the base SCHEMA (migration 0067)
    await db.execute("ALTER TABLE software_versions ADD COLUMN IF NOT EXISTS eox_status TEXT NOT NULL DEFAULT ''")
    # rules: allow migration-column-in-schema -- software_versions is not in the base SCHEMA (migration 0067)
    await db.execute("ALTER TABLE software_versions ADD COLUMN IF NOT EXISTS eox_end_of_sale TEXT NOT NULL DEFAULT ''")
    await db.execute(
        # rules: allow migration-column-in-schema -- software_versions is not in the base SCHEMA (migration 0067)
        "ALTER TABLE software_versions ADD COLUMN IF NOT EXISTS eox_end_of_support TEXT NOT NULL DEFAULT ''"
    )
    await db.commit()
