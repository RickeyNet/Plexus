"""
Migration 0247: the utilization percent of a days-until-threshold alert rule.

``alert_rules.capacity_threshold_pct`` is the percent a rule on
``if_days_to_threshold`` counts the days to (``netcontrol/capacity_alerts.py``),
NULL for every other metric.

Idempotent.
"""

from __future__ import annotations

VERSION = 247
DESCRIPTION = "Add the capacity threshold of alert rules"


async def up(db) -> None:
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS capacity_threshold_pct REAL")
    await db.commit()
