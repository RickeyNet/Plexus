"""
Migration 0176: pin a job's template text; record who saved templates and playbooks.

Adds to ``jobs``:
  - template_sha256 - SHA-256 (hex) of the template text the job was
    created with: the selected template's body and every device-type
    variant of its name (``routes.db.playbooks.template_text_digest``).
    The queue does not start a job whose template text has changed since.
    NULL: no template, or a job created before this migration (it runs
    with the text the template holds when it starts, as before).

Adds to ``templates`` and ``playbooks``:
  - updated_by - the username that last saved the row through the API
    (``api-token`` for the server API token). NULL: never saved since this
    migration, so any secret variable its text references was never
    checked against the person who saved it.

Existing rows keep NULL. Idempotent.
"""

from __future__ import annotations

VERSION = 176
DESCRIPTION = "Pin the template text of a job; record who saved templates and playbooks"


async def up(db) -> None:
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS template_sha256 TEXT")
    await db.execute("ALTER TABLE templates ADD COLUMN IF NOT EXISTS updated_by TEXT")
    await db.execute("ALTER TABLE playbooks ADD COLUMN IF NOT EXISTS updated_by TEXT")
    await db.commit()
