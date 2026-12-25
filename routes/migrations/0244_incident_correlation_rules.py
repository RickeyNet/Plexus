"""
Migration 0244: correlation rules, which two alerts belong in one incident.

``incident_correlation_rules`` holds the rules (``netcontrol/correlation_rules.py``)
and ``monitoring_incidents.correlation_rule_id`` the rule that named an
incident (NULL: the built-in grouping).

There is no rule after an update, so alerts are grouped as before.

Idempotent.
"""

from __future__ import annotations

VERSION = 244
DESCRIPTION = "Add user-defined alert correlation rules"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS incident_correlation_rules (
               id             INTEGER PRIMARY KEY AUTOINCREMENT,
               title          TEXT    NOT NULL,
               alert_a        TEXT    NOT NULL,
               alert_b        TEXT    NOT NULL,
               relation       TEXT    NOT NULL,
               window_minutes INTEGER NOT NULL DEFAULT 5,
               enabled        INTEGER NOT NULL DEFAULT 1,
               created_by     TEXT    NOT NULL DEFAULT '',
               created_at     TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at     TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("ALTER TABLE monitoring_incidents ADD COLUMN IF NOT EXISTS correlation_rule_id INTEGER")
    await db.commit()
