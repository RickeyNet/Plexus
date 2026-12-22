"""Interface history tiers: detail, hourly and daily.

* **Detail**: ``interface_ts``, one row per interface per poll, partitioned
  by UTC day. Kept ``interface_detail_retention_days``; the 30-minute
  rollups of the 7 d and 30 d charts (``interface_ts_rollups``) keep as long.
* **Hourly** and **daily**: ``interface_ts_tiers``, rolled up from the raw
  samples once a bucket closed (``run_tier_rollup``), each row with the
  count, average, maximum and 95th percentile of every rate. Kept
  ``interface_hourly_retention_days`` and ``interface_daily_retention_days``.

The three periods are monitoring settings (``state.MONITORING_CONFIG``),
read on every pass. ``maintain_partitions`` keeps the day partitions from
the detail retention's first day to ``PARTITION_AHEAD_DAYS`` ahead;
``run_retention`` drops the day partitions past the detail retention and
prunes each tier. The downsampling loop runs all three
(``netcontrol.routes.metrics_engine``).
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.sample_history import history_complete
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.interface_history")

TIER_SETTINGS = {
    "hourly": "interface_hourly_retention_days",
    "daily": "interface_daily_retention_days",
}
DETAIL_SETTING = "interface_detail_retention_days"

# Day partitions created ahead of today, so a poll never waits on one.
PARTITION_AHEAD_DAYS = 3
# A tier bucket is rolled up once it ended this long ago (a poll's rows are
# stamped with its read time, a little before they are written); one pass
# writes at most this many buckets per statement and works for at most the
# budget.
TIER_GRACE_SECONDS = 300
TIER_STEP_BUCKETS = {"hourly": 24, "daily": 1}
TIER_BUDGET_SECONDS = 10.0
TIER_PAUSE_SECONDS = 0.2


def retention_days(setting: str) -> int:
    """A history setting's days, clamped to its bounds."""
    lowest, highest = state.INTERFACE_RETENTION_BOUNDS[setting]
    default = state.INTERFACE_RETENTION_DEFAULTS[setting]
    try:
        days = int(str(state.MONITORING_CONFIG.get(setting, default)))
    except ValueError:
        days = default
    return max(lowest, min(highest, days))


def detail_retention_days() -> int:
    """Days the raw interface samples (and their 30-minute rollups) are kept."""
    return retention_days(DETAIL_SETTING)


def tier_retention_days(tier: str) -> int:
    return retention_days(TIER_SETTINGS[tier])


def _edge_floor(at: float, width: int) -> float:
    return float((at // width) * width)


async def maintain_partitions(now: datetime | None = None) -> int:
    """Create the missing day partitions of ``interface_ts`` from the
    detail retention's first day to ``PARTITION_AHEAD_DAYS`` ahead.
    Returns the partitions created."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    first = today - timedelta(days=detail_retention_days())
    return await db.ensure_interface_ts_partitions(first, today + timedelta(days=PARTITION_AHEAD_DAYS))


async def _tier_start(tier: str, now: float) -> float | None:
    """Where a tier with no coverage yet starts: the first bucket edge
    inside the detail retention, once the sample history moved in after an
    upgrade (a tier row is written once and never revised); ``None``
    while it is still moving."""
    if not await history_complete("interface_ts"):
        return None
    width = db.INTERFACE_TIERS[tier]
    return _edge_floor(now - detail_retention_days() * 86400, width) + width


async def run_tier_rollup(*, budget_seconds: float = TIER_BUDGET_SECONDS) -> dict[str, int]:
    """Roll up every closed bucket of each tier since its coverage, oldest
    first, in bounded steps: the backfill over the stored samples after an
    upgrade proceeds a minute at a time and resumes from the stored
    coverage. Returns the rows written per tier."""
    deadline = time.monotonic() + budget_seconds
    written: dict[str, int] = {}
    for tier, width in db.INTERFACE_TIERS.items():
        written[tier] = 0
        coverage = await db.get_interface_tier_coverage(tier)
        now = float(coverage["now"] or time.time())
        cutoff = _edge_floor(now - TIER_GRACE_SECONDS, width)
        high = coverage["covered_to"]
        if high is None:
            high = await _tier_start(tier, now)
            if high is None:
                continue
        # Never older than the samples kept: a server off for longer than
        # the detail retention starts again at its first edge.
        high = max(high, _edge_floor(now - detail_retention_days() * 86400, width))
        while high < cutoff and time.monotonic() < deadline:
            end = min(high + TIER_STEP_BUCKETS[tier] * width, cutoff)
            rows = await db.rollup_interface_tier(tier, high, end)
            written[tier] += rows
            high = end
            if rows:
                await asyncio.sleep(TIER_PAUSE_SECONDS)
    return written


async def run_retention(now: datetime | None = None) -> dict[str, int]:
    """Drop the day partitions past the detail retention, delete the rows
    past it that the partitions left (the default partition and the day
    that holds the cutoff), and prune each tier."""
    days = detail_retention_days()
    result = {
        "interface_ts_partitions_dropped": await db.drop_old_interface_ts_partitions(days, now=now),
        "interface_ts_deleted": await db.delete_old_interface_ts(days),
    }
    for tier in db.INTERFACE_TIERS:
        result[f"interface_{tier}_deleted"] = await db.delete_old_interface_tier_rows(tier, tier_retention_days(tier))
    return result
