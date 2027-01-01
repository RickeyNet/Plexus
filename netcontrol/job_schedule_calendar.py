"""The calendar of a job schedule: when a rule in a time zone runs.

One pure module for validation, preview and (later) dispatch, so all of
them agree (``docs/superpowers/specs/2026-12-29-job-schedules-design.md``,
"What time means"). No database, no clock: the caller passes the instant to
count from.

A rule names **local wall-clock minutes** in an IANA zone:

    {"kind": "once",    "date": "2027-04-05", "time": "09:15"}
    {"kind": "hourly",  "minute": 15}
    {"kind": "daily",   "time": "09:15"}
    {"kind": "weekly",  "weekdays": [1, 4], "time": "09:15"}   0-6, Sunday first
    {"kind": "monthly", "day": 31, "time": "09:15"}            a month without the day is skipped
    {"kind": "cron",    "expression": "15 9 * * 1-5"}

Cron: five numeric fields (minute 0-59, hour 0-23, day of month 1-31, month
1-12, weekday 0-6 Sunday first), ``*``, comma lists, ascending ranges and
steps on a range or ``*``. When both day fields are restricted (neither is
exactly ``*``) a day matching either runs; with one ``*`` the other decides.

Clock changes: each local minute is mapped to UTC both ways round and kept
only where UTC maps back to it. A minute the clock skips does not run (a
recurring rule skips it, a one-time rule is refused). A minute the clock
repeats runs once, at the earlier instant.
"""

from __future__ import annotations

import calendar
import re
import zoneinfo
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

__all__ = [
    "CRON_MAX_LENGTH",
    "RULE_KINDS",
    "CompiledRule",
    "Occurrence",
    "ScheduleRuleError",
    "compile_rule",
    "latest_occurrence",
    "next_occurrences",
    "once_refusal",
    "parse_cron",
]

RULE_KINDS = ("once", "hourly", "daily", "weekly", "monthly", "cron")
CRON_MAX_LENGTH = 200

# Which keys each kind takes (besides ``kind``). Any other key sent is refused.
_KIND_KEYS: dict[str, tuple[str, ...]] = {
    "once": ("date", "time"),
    "hourly": ("minute",),
    "daily": ("time",),
    "weekly": ("weekdays", "time"),
    "monthly": ("day", "time"),
    "cron": ("expression",),
}
_ALL_KEYS = ("date", "time", "minute", "weekdays", "day", "expression")

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# The longest each month ever is (February in a leap year).
_LONGEST_MONTH = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
_ALL_MINUTES = tuple(range(60))
_ALL_HOURS = tuple(range(24))
_ALL_DAYS = frozenset(range(1, 32))
_ALL_MONTHS = frozenset(range(1, 13))
_ALL_WEEKDAYS = frozenset(range(7))
# A full Gregorian cycle: every date a rule can match occurs within it.
_SEARCH_MONTHS = 400 * 12
_LAST_YEAR = 9998

_CRON_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 6),
)


class ScheduleRuleError(ValueError):
    """A rule that cannot be saved: ``fields`` maps each rule key to what is
    wrong with it, in words for the person who typed it."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("; ".join(f"{key}: {message}" for key, message in sorted(fields.items())))
        self.fields = fields


@dataclass(frozen=True)
class CompiledRule:
    """A validated rule as calendar fields. ``rule`` is its stored form."""

    rule: dict
    minutes: tuple[int, ...] = _ALL_MINUTES
    hours: tuple[int, ...] = _ALL_HOURS
    days: frozenset[int] = _ALL_DAYS
    months: frozenset[int] = _ALL_MONTHS
    # 0-6, Sunday first.
    weekdays: frozenset[int] = _ALL_WEEKDAYS
    day_restricted: bool = False
    weekday_restricted: bool = False
    # A one-time rule: its single local minute.
    once: datetime | None = None

    @property
    def kind(self) -> str:
        return str(self.rule["kind"])

    def matches_day(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        in_days = day.day in self.days
        in_weekdays = (day.weekday() + 1) % 7 in self.weekdays
        if self.day_restricted and self.weekday_restricted:
            return in_days or in_weekdays
        return in_days and in_weekdays


@dataclass(frozen=True)
class Occurrence:
    """One start of a schedule. ``local`` is the wall-clock minute (naive),
    ``utc`` the instant, ``offset`` the zone's UTC offset then (``-04:00``).
    ``repeated``: the clock shows this minute twice that day and this is the
    first of the two."""

    utc: datetime
    local: datetime
    offset: str
    repeated: bool = False

    def as_dict(self) -> dict:
        out = {
            "local": self.local.strftime("%Y-%m-%dT%H:%M"),
            "offset": self.offset,
            "utc": self.utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if self.repeated:
            out["note"] = (
                "The clock shows this time twice on this day. The schedule runs once, the first time it comes round."
            )
        return out


@dataclass
class _Parsed:
    values: dict = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


# ── Cron ─────────────────────────────────────────────────────────────────────


def _number(text: str) -> int | None:
    """``text`` as a number of one or two ASCII digits, else None."""
    if 1 <= len(text) <= 2 and text.isascii() and text.isdigit():
        return int(text)
    return None


def _cron_field(text: str, label: str, low: int, high: int) -> frozenset[int]:
    """The values one cron field names. Raises ``ValueError`` with what is wrong."""
    values: set[int] = set()
    for item in text.split(","):
        base, slash, step_text = item.partition("/")
        step = 1
        if slash:
            parsed_step = _number(step_text)
            if not parsed_step:
                raise ValueError(f"The {label} step in '{item}' must be a number above zero.")
            step = parsed_step
        if base == "*":
            first, last = low, high
        elif "-" in base:
            start_text, _, end_text = base.partition("-")
            start, end = _number(start_text), _number(end_text)
            if start is None or end is None:
                raise ValueError(f"The {label} range '{base}' must be two numbers, such as {low}-{high}.")
            if start > end:
                raise ValueError(f"The {label} range '{base}' must go from the lower number to the higher.")
            first, last = start, end
        else:
            single = _number(base)
            if single is None:
                raise ValueError(
                    f"The {label} '{base}' must be a number from {low} to {high}, a range, a list or *. "
                    "Names are not accepted."
                )
            if slash:
                raise ValueError(f"The {label} step in '{item}' needs a range or * before the slash.")
            first = last = single
        if first < low or last > high:
            raise ValueError(f"The {label} must be from {low} to {high}; '{item}' is not.")
        values.update(range(first, last + 1, step))
    return frozenset(values)


def parse_cron(expression: str) -> CompiledRule:
    """A five-field cron expression as calendar fields. Raises
    ``ScheduleRuleError`` naming ``expression``."""

    def refuse(message: str) -> ScheduleRuleError:
        return ScheduleRuleError({"expression": message})

    if not isinstance(expression, str) or not expression.strip():
        raise refuse("Enter five fields: minute, hour, day of month, month and weekday.")
    if len(expression) > CRON_MAX_LENGTH:
        raise refuse(f"Use at most {CRON_MAX_LENGTH} characters.")
    parts = expression.split()
    if parts[0].startswith("@"):
        raise refuse(f"'{parts[0][:20]}' is not accepted: write the five fields out.")
    if len(parts) == 6:
        raise refuse("Six fields were given. Seconds are not accepted: use five fields, starting with the minute.")
    if len(parts) != 5:
        raise refuse(f"Five fields are needed (minute, hour, day of month, month, weekday); {len(parts)} were given.")
    sets: list[frozenset[int]] = []
    for text, (label, low, high) in zip(parts, _CRON_FIELDS, strict=True):
        try:
            sets.append(_cron_field(text, label, low, high))
        except ValueError as exc:
            raise refuse(str(exc)) from None
    compiled = CompiledRule(
        rule={"kind": "cron", "expression": " ".join(parts)},
        minutes=tuple(sorted(sets[0])),
        hours=tuple(sorted(sets[1])),
        days=sets[2],
        months=sets[3],
        weekdays=sets[4],
        day_restricted=parts[2] != "*",
        weekday_restricted=parts[4] != "*",
    )
    never = _never_runs(compiled)
    if never:
        raise refuse(never)
    return compiled


def _never_runs(compiled: CompiledRule) -> str:
    """Why no date ever matches the rule's day fields, or ""."""
    if compiled.weekday_restricted:
        # A weekday comes round in every month.
        return ""
    if any(day <= _LONGEST_MONTH[month] for month in compiled.months for day in compiled.days):
        return ""
    days = ", ".join(str(d) for d in sorted(compiled.days))
    months = ", ".join(calendar.month_name[m] for m in sorted(compiled.months))
    return f"This would never run: day {days} does not exist in {months}."


# ── The other kinds ──────────────────────────────────────────────────────────


def _time_of(raw: dict, parsed: _Parsed) -> None:
    value = raw.get("time")
    match = _TIME_RE.match(value) if isinstance(value, str) else None
    if not match:
        parsed.errors["time"] = "Enter a time as HH:MM on the 24-hour clock, such as 09:15."
        return
    parsed.values["time"] = value
    parsed.values["hour"], parsed.values["minute"] = int(match.group(1)), int(match.group(2))


def _whole(value: object, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def compile_rule(raw: object) -> CompiledRule:
    """Validate a rule and return its calendar fields. Raises
    ``ScheduleRuleError`` with one message per rule key, including for a rule
    that could never run. Whether a one-time rule is in the future, or falls
    in a skipped hour, depends on the zone and the time now: ``once_refusal``."""
    if not isinstance(raw, dict):
        raise ScheduleRuleError({"kind": "Choose how the schedule repeats."})
    kind = raw.get("kind")
    if kind not in RULE_KINDS:
        raise ScheduleRuleError({"kind": f"Choose one of: {', '.join(RULE_KINDS)}."})
    parsed = _Parsed()
    for key in _ALL_KEYS:
        if key not in _KIND_KEYS[kind] and raw.get(key) is not None:
            parsed.errors[key] = f"A schedule that repeats '{kind}' does not take this."

    if kind == "cron":
        if parsed.errors:
            raise ScheduleRuleError(parsed.errors)
        return parse_cron(raw.get("expression") or "")

    if "time" in _KIND_KEYS[kind]:
        _time_of(raw, parsed)
    if kind == "once":
        value = raw.get("date")
        day: date | None = None
        if isinstance(value, str) and _DATE_RE.match(value):
            try:
                day = date.fromisoformat(value)
            except ValueError:
                day = None
        if day is None or day.year > _LAST_YEAR:
            parsed.errors["date"] = "Enter a date that exists, as YYYY-MM-DD."
        else:
            parsed.values["date"] = value
    elif kind == "hourly":
        minute = _whole(raw.get("minute"), 0, 59)
        if minute is None:
            parsed.errors["minute"] = "Enter the minute of the hour, from 0 to 59."
        else:
            parsed.values["minute"] = minute
    elif kind == "weekly":
        value = raw.get("weekdays")
        weekdays = (
            sorted({w for w in (_whole(item, 0, 6) for item in value) if w is not None})
            if isinstance(value, list)
            else []
        )
        if not isinstance(value, list) or not value or len(weekdays) != len(set(map(repr, value))):
            parsed.errors["weekdays"] = "Choose one or more weekdays, as numbers from 0 (Sunday) to 6 (Saturday)."
        else:
            parsed.values["weekdays"] = weekdays
    elif kind == "monthly":
        month_day = _whole(raw.get("day"), 1, 31)
        if month_day is None:
            parsed.errors["day"] = "Enter the day of the month, from 1 to 31."
        else:
            parsed.values["day"] = month_day

    if parsed.errors:
        raise ScheduleRuleError(parsed.errors)
    values = parsed.values
    minutes = (int(values["minute"]),)
    hours = (int(values["hour"]),) if "hour" in values else _ALL_HOURS
    if kind == "once":
        day = date.fromisoformat(values["date"])
        return CompiledRule(
            rule={"kind": kind, "date": values["date"], "time": values["time"]},
            once=datetime(day.year, day.month, day.day, values["hour"], values["minute"]),
            minutes=minutes,
            hours=hours,
        )
    if kind == "hourly":
        return CompiledRule(rule={"kind": kind, "minute": values["minute"]}, minutes=minutes, hours=hours)
    if kind == "daily":
        return CompiledRule(rule={"kind": kind, "time": values["time"]}, minutes=minutes, hours=hours)
    if kind == "weekly":
        return CompiledRule(
            rule={"kind": kind, "weekdays": values["weekdays"], "time": values["time"]},
            weekdays=frozenset(values["weekdays"]),
            weekday_restricted=True,
            minutes=minutes,
            hours=hours,
        )
    return CompiledRule(
        rule={"kind": kind, "day": values["day"], "time": values["time"]},
        days=frozenset({values["day"]}),
        day_restricted=True,
        minutes=minutes,
        hours=hours,
    )


# ── Local minutes to instants ────────────────────────────────────────────────


def _instants(local: datetime, zone: zoneinfo.ZoneInfo) -> list[datetime]:
    """The UTC instants at which the zone's clock shows ``local`` (naive):
    none in a skipped hour, two in a repeated one, earliest first."""
    found: list[datetime] = []
    for fold in (0, 1):
        instant = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == local and instant not in found:
            found.append(instant)
    return sorted(found)


def _offset(instant: datetime, zone: zoneinfo.ZoneInfo) -> str:
    seconds = int((instant.astimezone(zone).utcoffset() or timedelta(0)).total_seconds())
    sign = "-" if seconds < 0 else "+"
    hours, rest = divmod(abs(seconds), 3600)
    return f"{sign}{hours:02d}:{rest // 60:02d}"


def _local_minutes(compiled: CompiledRule, start: date) -> Iterator[datetime]:
    """The local minutes the rule names on or after ``start``, in order.
    Walks months and days by calendar field, never minute by minute."""
    if compiled.once is not None:
        if compiled.once.date() >= start:
            yield compiled.once
        return
    year, month, first_day = start.year, start.month, start.day
    for _ in range(_SEARCH_MONTHS + 1):
        if year > _LAST_YEAR:
            return
        if month in compiled.months:
            for number in range(first_day, calendar.monthrange(year, month)[1] + 1):
                if compiled.matches_day(date(year, month, number)):
                    for hour in compiled.hours:
                        for minute in compiled.minutes:
                            yield datetime(year, month, number, hour, minute)
        first_day = 1
        month += 1
        if month > 12:
            year, month = year + 1, 1


def next_occurrences(
    compiled: CompiledRule,
    zone: zoneinfo.ZoneInfo,
    after: datetime,
    count: int = 1,
    *,
    skipped: list[dict] | None = None,
) -> list[Occurrence]:
    """The first ``count`` starts strictly after the instant ``after``
    (timezone-aware), earliest first. Fewer when the rule has no more (a
    one-time rule has at most one). ``skipped`` collects the local minutes
    before the last start returned that the clock jumps over."""
    if after.tzinfo is None:
        raise ValueError("after must be timezone-aware")
    after = after.astimezone(UTC)
    out: list[Occurrence] = []
    if count <= 0:
        return out
    pending_skips: list[dict] = []
    # A day early: in a repeated hour a later local minute can be an earlier
    # instant, and the zone may be most of a day away from UTC.
    start = (after.astimezone(zone).replace(tzinfo=None) - timedelta(days=1)).date()
    for local in _local_minutes(compiled, start):
        instants = _instants(local, zone)
        if not instants:
            # Where the minute would have been had the clock not moved.
            if local.replace(tzinfo=zone, fold=0).astimezone(UTC) > after:
                pending_skips.append(
                    {
                        "local": local.strftime("%Y-%m-%dT%H:%M"),
                        "reason": "The clock moves forward past this time on this day, so the schedule does not run.",
                    }
                )
            continue
        if instants[0] <= after:
            continue
        out.append(
            Occurrence(utc=instants[0], local=local, offset=_offset(instants[0], zone), repeated=len(instants) > 1)
        )
        if skipped is not None:
            skipped.extend(pending_skips)
        pending_skips = []
        if len(out) >= count:
            break
    return out


def latest_occurrence(
    compiled: CompiledRule,
    zone: zoneinfo.ZoneInfo,
    at_or_before: datetime,
    not_before: datetime,
) -> Occurrence | None:
    """The last start at or before the instant ``at_or_before`` that is not
    before ``not_before`` (both timezone-aware); ``None`` when there is
    none. Walks the days back from ``at_or_before``, so what it costs grows
    with the days between the two and not with the minutes."""
    if at_or_before.tzinfo is None or not_before.tzinfo is None:
        raise ValueError("at_or_before and not_before must be timezone-aware")
    upper, lower = at_or_before.astimezone(UTC), not_before.astimezone(UTC)
    if lower > upper:
        return None

    def best_of(locals_: Iterator[datetime]) -> Occurrence | None:
        best: Occurrence | None = None
        for local in locals_:
            instants = _instants(local, zone)
            if not instants or not lower <= instants[0] <= upper:
                continue
            if best is None or instants[0] > best.utc:
                best = Occurrence(
                    utc=instants[0], local=local, offset=_offset(instants[0], zone), repeated=len(instants) > 1
                )
        return best

    if compiled.once is not None:
        return best_of(iter((compiled.once,)))

    def minutes_of(day: date) -> Iterator[datetime]:
        if compiled.matches_day(day):
            for hour in compiled.hours:
                for minute in compiled.minutes:
                    yield datetime(day.year, day.month, day.day, hour, minute)

    # A day beyond each end: the zone may be most of a day away from UTC.
    day = (upper.astimezone(zone).replace(tzinfo=None) + timedelta(days=1)).date()
    first = (lower.astimezone(zone).replace(tzinfo=None) - timedelta(days=1)).date()
    while day >= first:
        best = best_of(minutes_of(day))
        if best is not None:
            # In a repeated hour a minute of the day before can be the later instant.
            earlier = best_of(minutes_of(day - timedelta(days=1)))
            return earlier if earlier is not None and earlier.utc > best.utc else best
        day -= timedelta(days=1)
    return None


def once_refusal(compiled: CompiledRule, zone: zoneinfo.ZoneInfo, after: datetime) -> dict[str, str]:
    """Why a one-time rule cannot be scheduled after the instant ``after``:
    ``{rule key: message}``, empty when it can (or the rule repeats)."""
    if compiled.once is None:
        return {}
    local = compiled.once
    past = {"date": "Choose a date and time in the future."}
    try:
        instants = _instants(local, zone)
    except OverflowError:
        # A positive offset can put the first local day of year 1 before UTC datetime.min.
        return past
    if not instants:
        return {
            "time": (
                f"{local:%H:%M} does not exist on {local:%Y-%m-%d} in {zone.key}: the clock moves forward past it. "
                "Choose another time."
            )
        }
    if instants[0] <= after.astimezone(UTC):
        if len(instants) > 1 and instants[1] > after.astimezone(UTC):
            return {
                "date": (
                    f"The clock shows {local:%H:%M} twice on {local:%Y-%m-%d} in {zone.key}. A schedule runs the "
                    "first time it comes round, and that has passed. Choose a later time."
                )
            }
        return past
    return {}
