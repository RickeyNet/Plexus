"""
Migration 0222: the host health history (``netcontrol/health_history.py``,
``routes/db/host_health.py``).

``host_health_transitions``: every change of an inventory host's health state
(``netcontrol.host_health.STATES``) with its top reason then, as JSON. Also
in the base schema (``routes.database.SCHEMA``), which runs first. Running it
again changes nothing.
"""

from __future__ import annotations

VERSION = 222
DESCRIPTION = "Host health history"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS host_health_transitions (
               id               BIGINT PRIMARY KEY AUTOINCREMENT,
               host_id          INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               old_state        TEXT    NOT NULL DEFAULT 'unknown',
               new_state        TEXT    NOT NULL,
               top_reason       TEXT,
               transition_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_host_health_host ON host_health_transitions (host_id, id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_host_health_at ON host_health_transitions (transition_at)")
    await db.commit()
