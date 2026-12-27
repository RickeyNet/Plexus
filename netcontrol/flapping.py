"""Flapping: an item that goes down and up again and again.

An inventory host or one of its interfaces (``netcontrol.routes.monitoring``),
or a collected device, link or tunnel (``netcontrol.routes.topology_availability``) whose state
changed ``flap_change_count`` times within ``flap_window_minutes`` raises one
flapping alert. While that alert is open its down and recovery notices are
held back; it resolves once the item has not changed for the same number of
minutes, and an item still down then raises its normal down alert.

The changes are counted from the stored state history and "is flapping" is
the open alert itself, so a restart loses nothing. This module is the shared,
pure part.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from netcontrol import interface_rules
from netcontrol.routes import state

HOST_METRIC = "host_flapping"
ENTITY_METRIC = "topology flapping"
INTERFACE_METRIC = interface_rules.FLAPPING_METRIC
METRICS: tuple[str, ...] = (HOST_METRIC, INTERFACE_METRIC, ENTITY_METRIC)
# ``resolved_by`` of a down alert the flapping alert replaces. Not
# "auto-resolved...": such an alert is never reopened without a notice.
REPLACED_BY = "flapping"


def settings() -> tuple[int, int]:
    """``(changes, minutes)``. ``changes`` 0: no new flapping alerts."""
    config, defaults = state.MONITORING_CONFIG, state.MONITORING_DEFAULTS
    return (
        int(str(config.get("flap_change_count", defaults["flap_change_count"]))),
        int(str(config.get("flap_window_minutes", defaults["flap_window_minutes"]))),
    )


def parse_time(value: object) -> datetime | None:
    """A stored UTC time (``YYYY-MM-DD HH:MM:SS``, ``T`` form too)."""
    try:
        return datetime.strptime(str(value or "")[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def history_start(now: datetime, window_minutes: int, opened: Iterable[datetime | None]) -> str:
    """The oldest change time needed: one window before now, or before the
    oldest open flapping alert."""
    earliest = min([now, *(moment for moment in opened if moment)])
    return (earliest - timedelta(minutes=window_minutes)).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class Verdict:
    count: int  # changes of this episode
    since: datetime | None  # its first change
    quiet: bool  # no change within the window
    starts: bool  # not flapping yet, and now it is


def assess(
    times: Iterable[datetime],
    now: datetime,
    changes: int,
    window_minutes: int,
    *,
    opened_at: datetime | None = None,
    closed_at: datetime | None = None,
) -> Verdict:
    """Judge one item from the times it changed. ``opened_at``: its open
    flapping alert; ``closed_at``: when its last one was closed (changes up
    to then are not counted again, so a person's Resolve is kept)."""
    times = sorted(times)
    window = timedelta(minutes=window_minutes)
    floor = (opened_at or now) - window
    counted = [t for t in times if t >= floor and (closed_at is None or t > closed_at)]
    return Verdict(
        count=len(counted),
        since=counted[0] if counted else None,
        quiet=not any(t > now - window for t in times),
        starts=opened_at is None and changes > 0 and len(counted) >= changes,
    )


def message(subject: str, verdict: Verdict) -> str:
    since = f" since {verdict.since:%Y-%m-%d %H:%M} UTC" if verdict.since else ""
    return f"{subject} is flapping: {verdict.count} changes between up and down{since}"
