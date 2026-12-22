"""
Migration 0185: Cisco field notices and bug IDs in the software advisory catalogue.

Adds to ``software_advisories``:
  - kind - ``advisory`` (a security advisory, every row so far) or
    ``field-notice`` (a Cisco field notice: a hardware or software problem
    that is not a vulnerability, entered by hand or imported). Both are
    matched against the tracked versions and alerted alike.
  - bug_ids_json - the Cisco bug (defect) IDs the entry names, a JSON list
    such as ``["CSCwf67316"]``; Cisco PSIRT syncs fill it from the
    advisories' ``bugIDs``. Searched by the Software page.

Existing rows become ``advisory`` with no bug IDs. Idempotent.
"""

from __future__ import annotations

VERSION = 185
DESCRIPTION = "Add the kind (advisory or field notice) and Cisco bug IDs of software advisories"


async def up(db) -> None:
    # The software tables are created by migration 0067, not the base SCHEMA,
    # so their columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- software_advisories is not in the base SCHEMA (migration 0067)
    await db.execute("ALTER TABLE software_advisories ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'advisory'")
    # rules: allow migration-column-in-schema -- software_advisories is not in the base SCHEMA (migration 0067)
    await db.execute("ALTER TABLE software_advisories ADD COLUMN IF NOT EXISTS bug_ids_json TEXT NOT NULL DEFAULT '[]'")
    await db.commit()
