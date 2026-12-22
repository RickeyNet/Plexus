"""Subnet utilization forecast: when a subnet's percent reaches a target.

The trend of a subnet's utilization snapshots (``ipam_subnet_utilization``)
of a recent window, projected to a target percent. One rule for every
caller: the IPAM forecast report (``generate_ipam_forecast_report_data`` in
``routes/db/ipam.py``), the forecast of one subnet in
``GET /api/ipam/utilization`` and the subnet fill alerts
(``netcontrol/ipam_snapshots.py``).

The rule (``forecast_to_target``):

- The points are the highest percent of each UTC day with a snapshot.
- No forecast without history: snapshots on ``FORECAST_MIN_DAYS`` days, the
  first and the last ``FORECAST_MIN_SPAN_DAYS`` apart. The count of a subnet
  rises while its addresses are first seen (``SEEN_WINDOW_DAYS`` in
  ``routes/db/ipam.py``), and a line through those days fills any subnet
  within weeks.
- The rate is the median of the slopes between every two points
  (Theil-Sen). One jump of the count (a new source of seen addresses, a
  batch of devices) or a weekly rhythm does not move it as it moves a
  least-squares line.
- A subnet no higher than ``FORECAST_RECENT_DAYS`` before is not filling,
  whatever the rate of the window: it rose and stopped.

Pure: no database, no settings. ``in_use_pct`` is the percent of a subnet's
usable addresses in use, the one the IPAM subnet list shows.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median
from typing import Any

# Fewer snapshots than this in the window give no forecast (the default of
# the report's ``min_points``).
FORECAST_MIN_POINTS = 2
# The window of snapshots a forecast is fitted through.
FORECAST_LOOKBACK_DAYS = 30
# The history a forecast needs: snapshots on this many days, the first and
# the last this many days apart.
FORECAST_MIN_DAYS = 3
FORECAST_MIN_SPAN_DAYS = 14
# A subnet no higher than this many days before is not filling. A week, so
# a weekday is compared with the same weekday.
FORECAST_RECENT_DAYS = 7

_SECONDS_PER_DAY = 86400


@dataclass(frozen=True)
class Forecast:
    """``points``: the snapshots of the window. ``slope_pct_per_day``: the
    change of the percent per day over the window. ``newest_pct``: the peak
    of the newest day, which ``days_to_target`` counts from.
    ``days_to_target``: days until the target at that rate (``None``: not
    filling, or the newest day is at or past the target)."""

    points: int
    slope_pct_per_day: float
    newest_pct: float
    days_to_target: float | None


def _day_peaks(samples: Sequence[tuple[Any, Any]]) -> list[tuple[int, float]]:
    """``(day, percent)`` oldest first: the highest percent of each UTC day
    with a sample (a time without a zone is UTC, as the snapshots store
    it). A sample whose time does not parse is left out."""
    peaks: dict[int, float] = {}
    for captured_at, pct in samples:
        try:
            moment = datetime.fromisoformat(str(captured_at).strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        day = int(moment.timestamp() // _SECONDS_PER_DAY)
        peaks[day] = max(peaks.get(day, 0.0), float(pct or 0.0))
    return sorted(peaks.items())


def forecast_to_target(
    samples: Sequence[tuple[Any, Any]], target_pct: float, *, min_points: int = FORECAST_MIN_POINTS
) -> Forecast | None:
    """The forecast of ``samples``, ``(captured_at, percent)`` pairs oldest
    first, to ``target_pct`` (the rule: module docstring). ``None`` when
    there are fewer than ``min_points`` samples or too little history. A
    sample whose time does not parse is left out of the trend but still
    counts as a point."""
    if len(samples) < int(min_points):
        return None
    days = _day_peaks(samples)
    if len(days) < FORECAST_MIN_DAYS or days[-1][0] - days[0][0] < FORECAST_MIN_SPAN_DAYS:
        return None
    slope = median(
        (later[1] - earlier[1]) / (later[0] - earlier[0])
        for index, earlier in enumerate(days)
        for later in days[index + 1 :]
    )
    newest_day, newest = days[-1]
    before = next(pct for day, pct in reversed(days) if day <= newest_day - FORECAST_RECENT_DAYS)
    target = float(target_pct)
    filling = slope > 0 and before < newest < target
    return Forecast(
        points=len(samples),
        slope_pct_per_day=slope,
        newest_pct=newest,
        days_to_target=(target - newest) / slope if filling else None,
    )


def in_use_pct(used: Any, total: Any) -> float:
    """The percent of ``total`` usable addresses that ``used`` are, at most
    100, to two decimals (0 for a subnet with no usable address)."""
    usable = int(total or 0)
    if usable <= 0:
        return 0.0
    return round(min(100.0, int(used or 0) * 100.0 / usable), 2)
