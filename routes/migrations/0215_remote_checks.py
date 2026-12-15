"""
Migration 0215: synthetic probes and path tests run from a remote poller.

- ``synthetic_probes.poller_id`` and ``path_tests.poller_id``: the remote
  poller that runs the check (``NULL``: the central server), as in
  docs/remote-pollers.md. No foreign key (the base schema creates these
  tables before ``remote_pollers``); ``db.delete_remote_poller`` sets them
  back to ``NULL``.

The columns are also in the base schema (``routes.database.SCHEMA``), which
runs first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 215
DESCRIPTION = "Synthetic probes and path tests run from a remote poller"


async def up(db) -> None:
    await db.execute("ALTER TABLE synthetic_probes ADD COLUMN IF NOT EXISTS poller_id INTEGER")
    await db.execute("ALTER TABLE path_tests ADD COLUMN IF NOT EXISTS poller_id INTEGER")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_synthetic_probes_poller ON synthetic_probes (poller_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_path_tests_poller ON path_tests (poller_id)")
    await db.commit()
