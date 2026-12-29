"""Remember whether the last software alert evaluation had an affected version."""

from __future__ import annotations

VERSION = 260
DESCRIPTION = "Track software alert match confidence separately from advisory severity"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- software_alerts is created only by migration 0067
    await db.execute("ALTER TABLE software_alerts ADD COLUMN IF NOT EXISTS match_confidence TEXT NOT NULL DEFAULT 'confirmed'")
    # A range may arrive before the first refresh. Seed the previous match
    # from the Meraki wildcard, not from info (also a genuine severity).
    await db.execute(
        """UPDATE software_alerts SET match_confidence = 'unconfirmed'
           WHERE resolved_at = '' AND advisory_id IN (
               SELECT advisory_id FROM software_advisories
               WHERE source = 'cisco-psirt-meraki' AND affected_versions_json LIKE '%"*"%'
           )"""
    )
    await db.commit()
