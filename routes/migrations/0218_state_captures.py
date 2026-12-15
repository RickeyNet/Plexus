"""
Migration 0218: the state of devices before and after a change.

- ``state_captures``, ``state_capture_hosts``: the routes, routing neighbors,
  interface states and MAC and ARP counts of devices at one moment, taken
  around a deployment or on demand (``netcontrol/routes/state_captures.py``,
  ``routes/db/state_captures.py``).
- ``deployments.state_checks``: what a deployment's verification accepts as
  a difference (JSON, ``netcontrol.device_state.StateRule``); empty: the
  defaults.

Both are also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 218
DESCRIPTION = "State captures around deployments and on demand"


async def up(db) -> None:
    await db.execute("ALTER TABLE deployments ADD COLUMN IF NOT EXISTS state_checks TEXT NOT NULL DEFAULT ''")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS state_captures (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL DEFAULT '',
               group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
               deployment_id   INTEGER REFERENCES deployments(id) ON DELETE CASCADE,
               phase           TEXT    NOT NULL DEFAULT '',
               status          TEXT    NOT NULL DEFAULT 'running',
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               finished_at     TEXT
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_state_captures_deployment ON state_captures (deployment_id)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS state_capture_hosts (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               capture_id      INTEGER NOT NULL REFERENCES state_captures(id) ON DELETE CASCADE,
               host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
               hostname        TEXT    NOT NULL DEFAULT '',
               ip_address      TEXT    NOT NULL DEFAULT '',
               device_type     TEXT    NOT NULL DEFAULT '',
               status          TEXT    NOT NULL DEFAULT 'queued',
               error           TEXT    NOT NULL DEFAULT '',
               summary_json    TEXT    NOT NULL DEFAULT '{}',
               state_json      TEXT    NOT NULL DEFAULT '{}',
               finished_at     TEXT
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_state_capture_hosts_capture ON state_capture_hosts (capture_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_state_capture_hosts_host ON state_capture_hosts (host_id)")
    await db.commit()
