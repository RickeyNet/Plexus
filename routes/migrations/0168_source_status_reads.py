"""
Migration 0168: status-only reads of the topology sources
(``netcontrol.routes.source_status``, docs/monitoring.md "Source status
reads").

Adds ``meraki_orgs.status_interval_seconds``: a source's own interval
between status reads (NULL: the global ``source_status_interval_seconds``
of the monitoring settings; 0: no status reads for this source).

Adds ``source_status_reads``: one row per source (``provider``,
``org_ref``: a ``meraki_orgs`` id, or the shared ``org_ref`` of a cloud's
accounts) with the time of its last status read, the last one that
worked, the last error, the warnings of the last read (a refused call) and
how many tracked entities it read and changed. It holds no vendor data;
it goes with its source (``delete_source_status_read``).

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 168
DESCRIPTION = "Add source status reads and the per-source status interval"


async def up(db) -> None:
    await db.execute("ALTER TABLE meraki_orgs ADD COLUMN IF NOT EXISTS status_interval_seconds INTEGER")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS source_status_reads (
            provider      TEXT        NOT NULL,
            org_ref       INTEGER     NOT NULL,
            last_read_at  TIMESTAMPTZ,
            last_ok_at    TIMESTAMPTZ,
            last_error    TEXT        NOT NULL DEFAULT '',
            warnings_json TEXT        NOT NULL DEFAULT '[]',
            entity_count  INTEGER     NOT NULL DEFAULT 0,
            change_count  INTEGER     NOT NULL DEFAULT 0,
            PRIMARY KEY (provider, org_ref)
        )
        """
    )
