"""
Migration 0173: application checks on synthetic probes.

Adds to ``synthetic_probes`` (probe type ``app``,
``netcontrol.integrations.apps``, docs/app-monitoring.md):
  - credential_enc - the application's token or API key, encrypted with
    ``routes.crypto`` (``""``: none). Never returned by the API.
  - app_json - what the application reported about itself at the last
    check that read it (version, update available, health facts), as JSON
    (``""``: nothing read yet).

Existing probes get empty values, so nothing changes on upgrade. Every step
is idempotent.
"""

from __future__ import annotations

VERSION = 173
DESCRIPTION = "Add the credential and application facts of application probes"


async def up(db) -> None:
    await db.execute("ALTER TABLE synthetic_probes ADD COLUMN IF NOT EXISTS credential_enc TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE synthetic_probes ADD COLUMN IF NOT EXISTS app_json TEXT NOT NULL DEFAULT ''")
    await db.commit()
