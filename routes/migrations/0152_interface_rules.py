"""
Migration 0152: critical interfaces and per-interface alert rules.

Adds ``critical_interfaces`` (``netcontrol.interface_rules``,
``routes.db.critical_interfaces``): one row per interface an operator
flagged as critical, keyed by ``(host_id, if_name)`` (an ifIndex can
renumber after a reboot, the name does not). Rows go with their host.

Adds ``alert_rules.interface_scope`` (``all`` or ``critical``, '' for a rule
on a whole-host metric) and ``alert_rules.interface_match`` (an optional
glob over the interface name): which interfaces a rule on a per-interface
metric evaluates. Existing rules get '' for both and behave as before.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 152
DESCRIPTION = "Add critical_interfaces and alert_rules interface_scope / interface_match"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS critical_interfaces (
            host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            if_name TEXT NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (host_id, if_name)
        )
        """
    )
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS interface_scope TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS interface_match TEXT NOT NULL DEFAULT ''")
    await db.commit()
