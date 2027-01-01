"""
Migration 0284: a failed design check raises an alert.

- ``design_checks.alert_not_read``: whether devices that could not be read
  raise the check's alert too. 0 on every existing check: missing data
  raises nothing unless someone asks for it.
- ``design_check_results.last_read``: the result a subject had when it was
  last read (``pass``, ``fail`` or ``excepted``), kept while it is not read,
  so that an outage of a collection neither clears the check's alert nor
  raises one (``netcontrol/routes/design_checks.py``). An existing result
  that was read starts at its own result; one that was not read starts
  empty, which holds no alert: none existed before this migration.

Both columns are also in the base schema (``routes.database.SCHEMA``), which
runs first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 284
DESCRIPTION = "Design checks: the alert of a failed check"


async def up(db) -> None:
    await db.execute("ALTER TABLE design_checks ADD COLUMN IF NOT EXISTS alert_not_read INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE design_check_results ADD COLUMN IF NOT EXISTS last_read TEXT NOT NULL DEFAULT ''")
    await db.execute("UPDATE design_check_results SET last_read = result WHERE last_read = '' AND result <> 'not_read'")
    await db.commit()
