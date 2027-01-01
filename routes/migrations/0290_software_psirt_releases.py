"""Keep the OS and version of each Cisco PSIRT answer together across syncs.

Older multi-platform advisories have lost that association. Leave them
empty rather than attributing all their versions to every platform.
"""

VERSION = 290
DESCRIPTION = "Keep confirmed platform and release pairs for Cisco PSIRT advisories"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- software_advisories is created by migration 0067 only
    await db.execute("ALTER TABLE software_advisories ADD COLUMN IF NOT EXISTS psirt_releases_json TEXT NOT NULL DEFAULT '[]'")
    await db.commit()
