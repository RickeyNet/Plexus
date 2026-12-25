"""
Migration 0239: rules that mark what an integration collects as not monitored.

A mute (migration 0084) covers one entity or one site. A rule covers every
entity of ``topology_entity_state`` that meets all the conditions it sets,
one collected later included. Adds:

  - topology_monitoring_rules - one row per rule. A condition left at its
    default ('' or NULL) is not set; at least one is
    (``routes.db.topology_rules``).

Idempotent.
"""

from __future__ import annotations

VERSION = 239
DESCRIPTION = "Add the not monitored rules of integration entities"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS topology_monitoring_rules (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            provider      TEXT    NOT NULL DEFAULT '',
            org_ref       INTEGER,
            entity_type   TEXT    NOT NULL DEFAULT '',
            raw_status    TEXT    NOT NULL DEFAULT '',
            site          TEXT    NOT NULL DEFAULT '',
            name_contains TEXT    NOT NULL DEFAULT '',
            down_days     INTEGER,
            reason        TEXT    NOT NULL DEFAULT '',
            created_by    TEXT    NOT NULL DEFAULT '',
            created_at    TEXT    NOT NULL DEFAULT '',
            updated_at    TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.commit()
