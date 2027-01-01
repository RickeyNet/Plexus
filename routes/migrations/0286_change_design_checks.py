"""
Migration 0286: a deployment and an upgrade campaign can run the design
checks that cover their devices before and after the change.

- ``change_design_checks``: one row per deployment or upgrade campaign
  device, with what the checks said before the change and what the change
  made of each subject (``netcontrol/design_change.py``,
  ``routes/db/design_checks.py``). The row goes with its deployment or
  device. It starts empty.
- ``deployments.design_checks``: whether the deployment runs them, and
  whether a new failure fails its verification. Empty on every existing
  deployment: they run none, as before. An upgrade campaign keeps the same
  choice in its options.

The table and the column are also in the base schema
(``routes.database.SCHEMA``), which runs first. Running it again changes
nothing.
"""

from __future__ import annotations

VERSION = 286
DESCRIPTION = "Design checks before and after a deployment or an upgrade"


async def up(db) -> None:
    await db.execute("ALTER TABLE deployments ADD COLUMN IF NOT EXISTS design_checks TEXT NOT NULL DEFAULT ''")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS change_design_checks (
               id                INTEGER PRIMARY KEY AUTOINCREMENT,
               deployment_id     INTEGER REFERENCES deployments(id) ON DELETE CASCADE,
               upgrade_device_id INTEGER REFERENCES upgrade_devices(id) ON DELETE CASCADE,
               before_json       TEXT    NOT NULL DEFAULT '',
               result_json       TEXT    NOT NULL DEFAULT '',
               before_at         TIMESTAMPTZ,
               judged_at         TIMESTAMPTZ
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_change_design_checks_deployment
           ON change_design_checks (deployment_id) WHERE deployment_id IS NOT NULL"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_change_design_checks_upgrade_device
           ON change_design_checks (upgrade_device_id) WHERE upgrade_device_id IS NOT NULL"""
    )
    await db.commit()
