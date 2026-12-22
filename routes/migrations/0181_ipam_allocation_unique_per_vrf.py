"""
Migration 0181: an IPAM allocation is unique per source, VRF and address.

``ipam_allocations`` was ``UNIQUE(source_id, address)``: an address could be
allocated once per IPAM source whatever its VRF, so the same address in a
second VRF (a local allocation made in the subnet drill-down of that VRF,
or a NetBox IP address of another VRF) was dropped. The constraint becomes
``UNIQUE(source_id, vrf_name, address)``.

Both are declared inline, so Postgres names them
``ipam_allocations_source_id_address_key`` and
``ipam_allocations_source_id_vrf_name_address_key``. The old one is dropped
(IF EXISTS) and the new one dropped if present and added again, so a
re-run and a new database (whose base schema has the new constraint
already) end the same. Loosening a unique constraint never fails on
existing rows. Idempotent.
"""

from __future__ import annotations

VERSION = 181
DESCRIPTION = "IPAM allocations: an address once per source and VRF"


async def up(db) -> None:
    await db.execute("ALTER TABLE ipam_allocations DROP CONSTRAINT IF EXISTS ipam_allocations_source_id_address_key")
    await db.execute(
        "ALTER TABLE ipam_allocations DROP CONSTRAINT IF EXISTS ipam_allocations_source_id_vrf_name_address_key"
    )
    await db.execute(
        "ALTER TABLE ipam_allocations ADD CONSTRAINT ipam_allocations_source_id_vrf_name_address_key "
        "UNIQUE (source_id, vrf_name, address)"
    )
    await db.commit()
