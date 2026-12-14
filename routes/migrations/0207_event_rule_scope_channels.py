"""
Migration 0207: syslog and trap rules take a scope and channels.

``syslog_alert_rules`` gains, for a custom rule and for a built-in rule's
override row alike (``netcontrol/syslog_rules.py``, ``netcontrol/trap_rules.py``):

  - ``host_id`` - the one inventory host the rule raises alerts for
    (NULL: any host; a removed host's id matches no host);
  - ``group_id`` - the inventory group whose hosts it raises alerts for
    (NULL: any group);
  - ``channel_ids`` - JSON list text of the notification channels its
    alerts go to (``'[]'``: the default channels and the routing rules).

Every existing rule keeps applying to every host with no channel of its
own. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 207
DESCRIPTION = "Syslog and trap rules take a host or group scope and notification channels"


async def up(db) -> None:
    # Plain ids, as alert_rules keeps them: a removed host or group leaves the
    # rule matching nothing, never widens it to every host.
    # rules: allow migration-column-in-schema -- syslog_alert_rules is not in the base SCHEMA (migration 0119)
    await db.execute("ALTER TABLE syslog_alert_rules ADD COLUMN IF NOT EXISTS host_id INTEGER")
    # rules: allow migration-column-in-schema -- syslog_alert_rules is not in the base SCHEMA (migration 0119)
    await db.execute("ALTER TABLE syslog_alert_rules ADD COLUMN IF NOT EXISTS group_id INTEGER")
    # rules: allow migration-column-in-schema -- syslog_alert_rules is not in the base SCHEMA (migration 0119)
    await db.execute("ALTER TABLE syslog_alert_rules ADD COLUMN IF NOT EXISTS channel_ids TEXT NOT NULL DEFAULT '[]'")
    await db.commit()
