"""
Migration 0166: remote polling agents (``netcontrol.remote_pollers``,
``routes.db.remote_pollers``, docs/remote-pollers.md).

Adds ``remote_pollers``: one row per remote poller an admin registered,
with the SHA-256 of its token (never the token), whether it is enabled, its
last check-in (time, agent version, address, counts of its last cycle, last
error) and the hosts a manual poll asked it to poll at its next check-in.
Names are unique ignoring case, token hashes unique.

Adds ``group_poller_assignments`` (an inventory group polled by a remote
poller) and ``host_poller_assignments`` (a host's own choice: a poller, or
``poller_id`` NULL for "central" over its group's poller). Both go with
their group / host and with their poller (``ON DELETE CASCADE``): deleting
a poller returns its hosts to the central poller.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 166
DESCRIPTION = "Add remote_pollers and the group / host poller assignments"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS remote_pollers (
            id                SERIAL PRIMARY KEY,
            name              TEXT    NOT NULL,
            description       TEXT    NOT NULL DEFAULT '',
            token_hash        TEXT    NOT NULL,
            token_prefix      TEXT    NOT NULL DEFAULT '',
            enabled           INTEGER NOT NULL DEFAULT 1,
            created_by        TEXT    NOT NULL DEFAULT '',
            created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            token_rotated_at  TIMESTAMPTZ,
            last_seen_at      TIMESTAMPTZ,
            agent_version     TEXT    NOT NULL DEFAULT '',
            last_address      TEXT    NOT NULL DEFAULT '',
            last_counts       TEXT    NOT NULL DEFAULT '{}',
            last_error        TEXT    NOT NULL DEFAULT '',
            poll_now_host_ids TEXT    NOT NULL DEFAULT '[]'
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_remote_pollers_name ON remote_pollers (LOWER(name))")
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_remote_pollers_token ON remote_pollers (token_hash)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS group_poller_assignments (
            group_id   INTEGER PRIMARY KEY REFERENCES inventory_groups(id) ON DELETE CASCADE,
            poller_id  INTEGER NOT NULL REFERENCES remote_pollers(id) ON DELETE CASCADE
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS host_poller_assignments (
            host_id    INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
            poller_id  INTEGER REFERENCES remote_pollers(id) ON DELETE CASCADE
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_group_poller_assignments_poller ON group_poller_assignments (poller_id)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_host_poller_assignments_poller ON host_poller_assignments (poller_id)"
    )
