"""
Migration 0170: failover of the remote pollers (``netcontrol.remote_pollers``,
``routes.db.remote_pollers``, docs/remote-pollers.md "Failover").

Adds to ``remote_pollers``:

- ``failover_policy``: who polls the poller's hosts while it is offline:
  ``central`` (the default: this server), ``poller`` (``backup_poller_id``)
  or ``none`` (nobody, the behaviour before this migration).
- ``backup_poller_id``: the backup poller of the ``poller`` policy; it goes
  NULL with its poller (``ON DELETE SET NULL``), which polls centrally.
- ``returned_at``: the first check-in after the poller was offline. Its
  hosts are handed back once it has checked in over one full poll interval
  since then.

The persistent group / host assignments are not touched: failover is
computed at each scheduler pass.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 170
DESCRIPTION = "Add the failover policy, backup poller and return time of the remote pollers"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS failover_policy TEXT NOT NULL DEFAULT 'central'"
    )
    await db.execute(
        "ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS backup_poller_id INTEGER "
        "REFERENCES remote_pollers(id) ON DELETE SET NULL"
    )
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS returned_at TIMESTAMPTZ")
