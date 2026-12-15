"""
Migration 0219: checks of running state.

- ``running_checks``: what is read from a device (a show command, its
  routing neighbors, gateway, a route, a polled metric), what is expected,
  on which devices, how often and on which alerts
  (``netcontrol/routes/running_checks.py``, ``routes/db/running_checks.py``).
- ``running_check_results``: the newest result of each check per device.

Both are also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 219
DESCRIPTION = "Checks of running state"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS running_checks (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL,
               description     TEXT    NOT NULL DEFAULT '',
               enabled         INTEGER NOT NULL DEFAULT 1,
               host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
               group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
               read            TEXT    NOT NULL,
               params_json     TEXT    NOT NULL DEFAULT '{}',
               operator        TEXT    NOT NULL DEFAULT '>=',
               expected        DOUBLE PRECISION NOT NULL DEFAULT 1,
               severity        TEXT    NOT NULL DEFAULT 'warning',
               interval_seconds INTEGER NOT NULL DEFAULT 900,
               on_alerts_json  TEXT    NOT NULL DEFAULT '[]',
               revision        INTEGER NOT NULL DEFAULT 1,
               last_run_at     TIMESTAMPTZ,
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               updated_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS running_check_results (
               check_id        INTEGER NOT NULL REFERENCES running_checks(id) ON DELETE CASCADE,
               host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               status          TEXT    NOT NULL,
               value           DOUBLE PRECISION,
               detail          TEXT    NOT NULL DEFAULT '',
               run_on          TEXT    NOT NULL DEFAULT 'schedule',
               checked_at      TIMESTAMPTZ NOT NULL,
               status_since    TIMESTAMPTZ NOT NULL,
               PRIMARY KEY (check_id, host_id)
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_running_check_results_host ON running_check_results (host_id)")
    await db.commit()
