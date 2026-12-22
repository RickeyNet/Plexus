"""When a maintenance window or an alert suppression is in force.

One schedule rule for both (pure, no database): a first occurrence
``start_at``..``end_at`` that repeats ``none``, ``daily``, ``weekly`` (on the
weekdays of ``weekday_mask``, bit 0 = Monday) or ``monthly`` (on the day of
the month of ``start_at``; a month without that day has no occurrence).
A repeating band whose end time of day is before its start crosses midnight.

Also the suppression match (``suppression_matches``): which host and metric
an active suppression row covers. A maintenance window set to silence alerts
is matched as a suppression row of its groups (``window_suppression_rows``).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta

RECURRENCES: tuple[str, ...] = ("none", "daily", "weekly", "monthly")

# A repeating band is at most this long (a longer one would overlap its next
# occurrence and never end).
_MAX_REPEAT_SPAN = {"daily": timedelta(days=1), "weekly": timedelta(days=7), "monthly": timedelta(days=28)}


def parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 timestamp (``Z`` or an offset; also the stored
    ``YYYY-MM-DD HH:MM:SS`` form). Naive values are UTC. A repeating
    schedule repeats at its start's time of day in UTC."""
    if not value:
        raise ValueError("empty timestamp")
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _duration(start: datetime, end: datetime, recurrence: str) -> timedelta:
    duration = end - start
    if recurrence == "none":
        return duration
    if duration <= timedelta(0):
        # Crosses midnight: start 22:00, end 02:00 on the same calendar day.
        duration += timedelta(days=1)
    return min(duration, _MAX_REPEAT_SPAN[recurrence])


def _month_day(year: int, month: int, day: int) -> datetime | None:
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def _band_starts(
    start: datetime, recurrence: str, weekday_mask: int, since: datetime, until: datetime
) -> Iterator[datetime]:
    """The occurrence starts of a repeating schedule in ``[since, until]``,
    never before ``start``."""
    since = max(since, start)
    if recurrence in ("daily", "weekly"):
        day = since.replace(hour=start.hour, minute=start.minute, second=start.second, microsecond=start.microsecond)
        if day < since:
            day += timedelta(days=1)
        while day <= until:
            if recurrence == "daily" or (weekday_mask & (1 << day.weekday())):
                yield day
            day += timedelta(days=1)
    elif recurrence == "monthly":
        year, month = since.year, since.month
        while True:
            naive = _month_day(year, month, start.day)
            if naive is not None:
                band = naive.replace(
                    hour=start.hour,
                    minute=start.minute,
                    second=start.second,
                    microsecond=start.microsecond,
                    tzinfo=start.tzinfo,
                )
                if band > until:
                    return
                if band >= since:
                    yield band
            elif datetime(year, month, 1, tzinfo=start.tzinfo) > until:
                return
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def occurrences(
    start_at: str,
    end_at: str,
    recurrence: str = "none",
    weekday_mask: int = 0,
    *,
    range_start: datetime,
    range_end: datetime,
) -> list[tuple[datetime, datetime]]:
    """The occurrences of a schedule that overlap ``[range_start,
    range_end]``, each ``(start, end)`` clipped to the range, oldest first.
    An unknown recurrence, or ``weekly`` with no weekday, has none."""
    recurrence = (recurrence or "none").lower()
    start, end = parse_iso(start_at).astimezone(UTC), parse_iso(end_at).astimezone(UTC)
    if recurrence == "none":
        bands = [(start, end)]
    elif recurrence in _MAX_REPEAT_SPAN:
        if recurrence == "weekly" and not (int(weekday_mask or 0) & 0x7F):
            return []
        duration = _duration(start, end, recurrence)
        bands = [
            (b, b + duration)
            for b in _band_starts(start, recurrence, int(weekday_mask or 0), range_start - duration, range_end)
        ]
    else:
        return []
    out = []
    for b_start, b_end in bands:
        lo, hi = max(b_start, range_start), min(b_end, range_end)
        if lo < hi:
            out.append((lo, hi))
    return out


def schedule_active(
    start_at: str, end_at: str, recurrence: str = "none", weekday_mask: int = 0, now: datetime | None = None
) -> bool:
    """True when ``now`` falls inside an occurrence of the schedule (its
    start and end included)."""
    now = now or datetime.now(UTC)
    recurrence = (recurrence or "none").lower()
    start, end = parse_iso(start_at).astimezone(UTC), parse_iso(end_at).astimezone(UTC)
    if recurrence == "none":
        return start <= now <= end
    if recurrence not in _MAX_REPEAT_SPAN or now < start:
        return False
    duration = _duration(start, end, recurrence)
    for band in _band_starts(start, recurrence, int(weekday_mask or 0), now - duration, now):
        if band <= now <= band + duration:
            return True
    return False


def row_active(row: dict, now: datetime | None = None, *, start_key: str = "start_at", end_key: str = "end_at") -> bool:
    """``schedule_active`` of a stored window or suppression row; a disabled
    row (``enabled`` 0; NULL means enabled) is never active."""
    enabled = row.get("enabled")
    if enabled is not None and not enabled:
        return False
    return schedule_active(
        str(row[start_key]),
        str(row[end_key]),
        str(row.get("recurrence") or "none"),
        int(row.get("weekday_mask") or 0),
        now,
    )


def suppression_matches(rows: Iterable[dict], host_id: int, metric: str, group_id: int | None) -> bool:
    """Whether an active suppression row covers this host's ``metric``: a
    global row (no host, no group), the host's own or its group's, whose
    metric is ``''`` (every metric) or this one."""
    for r in rows:
        r_metric = r.get("metric") or ""
        if r_metric and r_metric != metric:
            continue
        r_host = r.get("host_id")
        r_group = r.get("group_id")
        if r_host is None and r_group is None:
            return True
        if r_host is not None and r_host == host_id:
            return True
        if group_id is not None and r_group is not None and r_group == group_id:
            return True
    return False


def window_suppression_rows(window: dict) -> list[dict]:
    """The suppression rows an active maintenance window that silences
    alerts stands for: one per group it covers (every metric), or one
    global row when it covers no group."""
    name = str(window.get("name") or "")
    base = {"host_id": None, "metric": "", "window_id": window.get("id"), "name": name}
    groups = window.get("group_ids") or []
    if not groups:
        return [{**base, "group_id": None}]
    return [{**base, "group_id": int(g)} for g in groups]


def window_covers_group(window: dict, group_id: int | None) -> bool:
    """A window covering no group covers every host."""
    groups = window.get("group_ids") or []
    return not groups or (group_id is not None and int(group_id) in {int(g) for g in groups})
