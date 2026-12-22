"""
Migration 0202: alert rules with a critical level, a reset level and a
duration; no-data and rate-of-change rules (netcontrol/alert_rule_conditions.py).

Adds to ``alert_rules``:
  - critical_value - a second level: a value past it raises the alert at
    critical. NULL: one level, as before.
  - reset_value - an open alert resolves only once the value is back past
    it. NULL: it resolves when the trigger is false, as before.
  - duration_minutes - minutes the condition must hold before the rule
    fires. 0: no wait, as before.

``rule_type`` may now also be ``no_data`` or ``rate_of_change``; existing
rows keep ``threshold``.

Creates ``alert_rule_holds``: since when a rule's condition has held on a
host (one row while it holds), so a restart does not start the duration
again.

Existing rules keep the old behaviour. Idempotent.
"""

from __future__ import annotations

VERSION = 202
DESCRIPTION = "Alert rules with critical, reset and duration levels; rule hold times"


async def up(db) -> None:
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS critical_value REAL DEFAULT NULL")
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS reset_value REAL DEFAULT NULL")
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS duration_minutes INTEGER NOT NULL DEFAULT 0")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS alert_rule_holds (
               host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               rule_id INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
               since   TEXT    NOT NULL,
               PRIMARY KEY (host_id, rule_id)
           )"""
    )
    await db.commit()
