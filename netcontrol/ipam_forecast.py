"""Subnet utilization forecast: when a subnet's percent reaches a target.

A straight line fitted by least squares through a subnet's utilization
snapshots (``ipam_subnet_utilization``) of a recent window, projected to a
target percent. One rule for every caller: the IPAM forecast report
(``generate_ipam_forecast_report_data`` in ``routes/db/ipam.py``), the
forecast of one subnet in ``GET /api/ipam/utilization`` and the subnet fill
alerts (``netcontrol/ipam_snapshots.py``).

Pure: no database, no settings. ``in_use_pct`` is the percent of a subnet's
usable addresses in use, the one the IPAM subnet list shows.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

# Fewer snapshots than this in the window give no forecast.
FORECAST_MIN_POINTS = 2
# The window of snapshots a forecast is fitted through.
FORECAST_LOOKBACK_DAYS = 30

_SECONDS_PER_DAY = 86400.0


@dataclass(frozen=True)
class Forecast:
    """``points``: the snapshots in the fit. ``slope_pct_per_day``: the
    change of the percent per day (``None``: the snapshots share one
    moment). ``days_to_target``: days from the newest snapshot until the
    line reaches the target (``None``: flat or falling, or the newest
    snapshot is at or past it)."""

    points: int
    slope_pct_per_day: float | None
    days_to_target: float | None


def _linear_fit(points: list[tuple[float, float]], target_pct: float) -> tuple[float | None, float | None]:
    """Least-squares fit over ``(epoch seconds, percent)`` points: the slope
    per day and the days from the last point until ``target_pct``."""
    if len(points) < 2:
        return (None, None)
    n = float(len(points))
    sum_x = sum(p[0] for p in points)
    sum_y = sum(p[1] for p in points)
    sum_xy = sum(p[0] * p[1] for p in points)
    sum_xx = sum(p[0] * p[0] for p in points)
    denom = n * sum_xx - sum_x * sum_x
    if denom == 0:
        return (None, None)
    slope = (n * sum_xy - sum_x * sum_y) / denom  # percent per second
    last_y = points[-1][1]
    slope_per_day = slope * _SECONDS_PER_DAY
    if slope <= 0 or last_y >= target_pct:
        return (slope_per_day, None)
    return (slope_per_day, (target_pct - last_y) / slope / _SECONDS_PER_DAY)


def forecast_to_target(
    samples: Sequence[tuple[Any, Any]], target_pct: float, *, min_points: int = FORECAST_MIN_POINTS
) -> Forecast | None:
    """The forecast of ``samples``, ``(captured_at, percent)`` pairs oldest
    first, to ``target_pct``. ``None`` when there are fewer than
    ``min_points`` samples. A sample whose time does not parse is left out
    of the fit but still counts as a point."""
    if len(samples) < int(min_points):
        return None
    points: list[tuple[float, float]] = []
    for captured_at, pct in samples:
        try:
            moment = datetime.fromisoformat(str(captured_at).replace("Z", ""))
        except ValueError:
            continue
        points.append((moment.timestamp(), float(pct or 0.0)))
    slope, days = _linear_fit(points, float(target_pct))
    return Forecast(points=len(samples), slope_pct_per_day=slope, days_to_target=days)


def in_use_pct(used: Any, total: Any) -> float:
    """The percent of ``total`` usable addresses that ``used`` are, at most
    100, to two decimals (0 for a subnet with no usable address)."""
    usable = int(total or 0)
    if usable <= 0:
        return 0.0
    return round(min(100.0, int(used or 0) * 100.0 / usable), 2)
