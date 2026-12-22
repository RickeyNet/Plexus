"""
Migration 0203: alert rules with compound conditions, a wider scope and an
active schedule (netcontrol/alert_rule_conditions.py).

Adds to ``alert_rules``:
  - conditions - AND / OR groups of comparisons on other whole-host metrics,
    as JSON. '': none, the rule's own condition alone, as before.
  - site_id, tag_id, device_type - the rule covers only hosts at that site
    (``hosts.site_id``), carrying that tag (``tag_assignments``) and of that
    device type (``hosts.device_type``), on top of its host and group.
    NULL / '': any, as before. No foreign keys: a site or tag removed later
    leaves a rule that covers no host.
  - schedule_days, schedule_start, schedule_end, schedule_time_zone - the
    weekdays (bit 0 = Monday; 0: every day), hours (HH:MM; '': all day) and
    IANA time zone ('': UTC) the rule is watched. Defaults: always, as before.

Existing rules keep the old behaviour. Idempotent.
"""

from __future__ import annotations

VERSION = 203
DESCRIPTION = "Alert rules with compound conditions, site, tag and device type scope, and a schedule"

_COLUMNS = (
    "conditions TEXT NOT NULL DEFAULT ''",
    "site_id INTEGER DEFAULT NULL",
    "tag_id INTEGER DEFAULT NULL",
    "device_type TEXT NOT NULL DEFAULT ''",
    "schedule_days INTEGER NOT NULL DEFAULT 0",
    "schedule_start TEXT NOT NULL DEFAULT ''",
    "schedule_end TEXT NOT NULL DEFAULT ''",
    "schedule_time_zone TEXT NOT NULL DEFAULT ''",
)


async def up(db) -> None:
    for column in _COLUMNS:
        await db.execute(f"ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS {column}")
    await db.commit()
