"""
Migration 0249: what each bulk monitoring mode change replaced.

``monitoring_mode_changes`` is one change (the mode it set, who, when) and
``monitoring_mode_change_hosts`` the hosts it changed with the own mode each
had before, so the change can be undone (``routes/db/monitoring_modes.py``).
Changes made before have no record.

Idempotent.
"""

from __future__ import annotations

VERSION = 249
DESCRIPTION = "Keep what each bulk monitoring mode change replaced"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_mode_changes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mode        TEXT DEFAULT NULL,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
)"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_mode_change_hosts (
    change_id     INTEGER NOT NULL REFERENCES monitoring_mode_changes(id) ON DELETE CASCADE,
    host_id       INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    previous_mode TEXT DEFAULT NULL,
    PRIMARY KEY (change_id, host_id)
)"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_monitoring_mode_change_hosts_host ON monitoring_mode_change_hosts (host_id)"
    )
    await db.commit()
