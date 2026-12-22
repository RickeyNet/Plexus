"""
Migration 0214: REST pollers.

- ``rest_pollers``: user-defined polls of a JSON endpoint whose values are
  custom metrics for rules and charts (``netcontrol/rest_pollers.py``); the
  secret header value is stored encrypted (``secret_enc``).

The table is also in the base schema (``routes.database.SCHEMA``), which
runs first. New table only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 214
DESCRIPTION = "REST pollers: JSON endpoint values as custom metrics"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS rest_pollers (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL,
               enabled         INTEGER NOT NULL DEFAULT 1,
               url             TEXT    NOT NULL,
               auth_header     TEXT    NOT NULL DEFAULT 'Authorization',
               secret_enc      TEXT    NOT NULL DEFAULT '',
               verify_tls      INTEGER NOT NULL DEFAULT 1,
               timeout_seconds INTEGER NOT NULL DEFAULT 10,
               entries_json    TEXT    NOT NULL DEFAULT '[]',
               host_ids_json   TEXT    NOT NULL DEFAULT '[]',
               group_ids_json  TEXT    NOT NULL DEFAULT '[]',
               description     TEXT    NOT NULL DEFAULT '',
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.commit()
