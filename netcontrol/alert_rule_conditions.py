"""The conditions of a user alert rule (``alert_rules``), shared by the poll
(``netcontrol.routes.monitoring._evaluate_alerts_for_poll``) and the rule
**Test** (``POST /api/monitoring/rules/test``), so both judge a value the
same way.

A rule is one of three types (``rule_type``, also its alerts' type):

- ``threshold``: the value the poll read against ``operator`` / ``value``.
- ``rate_of_change``: the change of that value per minute since the
  previous read, against ``operator`` / ``value``.
- ``no_data``: the poll read no value of the metric (``operator`` and the
  levels are not used).

On top of the trigger:

- ``critical_value`` (optional): a second level; a value past it raises
  the alert at ``critical`` (an open alert of the rule's own severity is
  escalated). Only for ``>``, ``>=``, ``<``, ``<=``.
- ``reset_value`` (optional): an open alert resolves only once the value is
  back past it (at or below it for ``>``/``>=``, at or above it for
  ``<``/``<=``); between the reset and the trigger it stays open and
  nothing new is raised. Without one an alert resolves when the trigger is
  false, as before.
- ``consecutive``: polls in a row the condition held (in memory).
- ``duration_minutes``: minutes the condition has held (its start is kept
  in ``alert_rule_holds``, so a restart does not start the count again).

A rule with none of these behaves as before.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

RULE_TYPE_THRESHOLD = "threshold"
RULE_TYPE_RATE = "rate_of_change"
RULE_TYPE_NO_DATA = "no_data"
RULE_TYPES: tuple[str, ...] = (RULE_TYPE_THRESHOLD, RULE_TYPE_RATE, RULE_TYPE_NO_DATA)

# The operators a second level and a reset level make sense for.
ORDERED_OPERATORS: tuple[str, ...] = (">", ">=", "<", "<=")
_ABOVE = (">", ">=")

LEVEL_CRITICAL = "critical"


def check_threshold(value: float | None, operator: str, threshold: float) -> bool:
    """Whether ``value`` meets ``operator`` ``threshold``; never for no value."""
    if value is None:
        return False
    ops = {
        ">=": value >= threshold,
        ">": value > threshold,
        "<=": value <= threshold,
        "<": value < threshold,
        "==": value == threshold,
        "!=": value != threshold,
    }
    return ops.get(operator, False)


def _optional_float(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    return float(raw)  # type: ignore[arg-type]


def rule_type(rule: dict) -> str:
    return str(rule.get("rule_type") or RULE_TYPE_THRESHOLD)


def level_for(rule: dict, value: float | None) -> str | None:
    """The severity the rule raises at ``value`` (the read value, or its
    rate for a rate rule): ``critical`` past ``critical_value``, the rule's
    ``severity`` past ``value``, else None."""
    operator = str(rule.get("operator") or ">=")
    critical = _optional_float(rule.get("critical_value"))
    if critical is not None and check_threshold(value, operator, critical):
        return LEVEL_CRITICAL
    if check_threshold(value, operator, float(rule.get("value") or 0)):
        return str(rule.get("severity") or "warning")
    return None


def reset_reached(rule: dict, value: float) -> bool:
    """Whether an open alert of the rule resolves at ``value`` (a value
    that does not trigger it): back past ``reset_value``, or, without
    one, as soon as the trigger is false."""
    reset = _optional_float(rule.get("reset_value"))
    operator = str(rule.get("operator") or ">=")
    if reset is None or operator not in ORDERED_OPERATORS:
        return True
    if operator in _ABOVE:
        return value <= reset
    return value >= reset


def rate_per_minute(previous: tuple[float, datetime] | None, value: float, read_at: datetime) -> float | None:
    """The change per minute from ``previous`` (value, read time) to
    ``value`` read at ``read_at``; None without a previous read or time."""
    if previous is None:
        return None
    minutes = (read_at - previous[1]).total_seconds() / 60.0
    if minutes <= 0:
        return None
    return round((value - previous[0]) / minutes, 6)


def validate_levels(rule: dict) -> str | None:
    """The fault of a rule's levels as text (None when they are fine):
    ``rule`` holds the rule's fields after the change."""
    kind = rule_type(rule)
    operator = str(rule.get("operator") or ">=")
    value = float(rule.get("value") or 0)
    critical = _optional_float(rule.get("critical_value"))
    reset = _optional_float(rule.get("reset_value"))
    if kind == RULE_TYPE_NO_DATA:
        if critical is not None or reset is not None:
            return "A no-data rule has no critical or reset level"
        return None
    if (critical is not None or reset is not None) and operator not in ORDERED_OPERATORS:
        return f"A critical or reset level needs one of the operators {', '.join(ORDERED_OPERATORS)}"
    above = operator in _ABOVE
    if critical is not None:
        if str(rule.get("severity") or "warning") == LEVEL_CRITICAL:
            return "A rule of severity critical has no second, critical level"
        if (above and critical < value) or (not above and critical > value):
            return "The critical level must be past the trigger value"
    if reset is not None and ((above and reset > value) or (not above and reset < value)):
        return "The reset level must be on the clear side of the trigger value"
    return None


@dataclass
class HoldState:
    """One rule on one host between polls: polls in a row and since when the
    condition held, and the previous read (for a rate)."""

    streak: int = 0
    since: datetime | None = None
    previous: tuple[float, datetime] | None = None


@dataclass
class Step:
    """What one poll does to a rule's alert. ``fire``: raise (or keep) the
    alert at ``level``; ``resolve``: resolve it; neither: leave it."""

    fire: bool = False
    resolve: bool = False
    level: str | None = None
    value: float | None = None
    held_since_changed: bool = False


def step(rule: dict, state: HoldState, value: float | None, read_at: datetime) -> Step:
    """Advance ``state`` by one poll that read ``value`` (None: not read)
    at ``read_at`` and say what happens to the rule's alert."""
    kind = rule_type(rule)
    before = state.since
    if kind == RULE_TYPE_NO_DATA:
        level = str(rule.get("severity") or "warning") if value is None else None
        judged: float | None = None
        if value is not None:
            out = _clear(state, before)
            out.resolve = True
            return out
    else:
        if value is None:
            # A value the poll did not read changes nothing.
            return Step()
        judged = value
        if kind == RULE_TYPE_RATE:
            judged = rate_per_minute(state.previous, value, read_at)
            state.previous = (value, read_at)
            if judged is None:
                return Step()
        level = level_for(rule, judged)
        if level is None:
            out = _clear(state, before)
            out.value = judged
            out.resolve = reset_reached(rule, judged)
            return out
    state.streak += 1
    if state.since is None:
        state.since = read_at
    out = Step(value=judged, level=level, held_since_changed=state.since != before)
    if state.streak < max(1, int(rule.get("consecutive") or 1)):
        return out
    duration = max(0, int(rule.get("duration_minutes") or 0))
    if duration and read_at - state.since < timedelta(minutes=duration):
        return out
    out.fire = True
    return out


def _clear(state: HoldState, before: datetime | None) -> Step:
    state.streak = 0
    state.since = None
    return Step(held_since_changed=before is not None)


@dataclass
class Firing:
    """One stretch over which a rule's alert would have been open."""

    started_at: datetime
    ended_at: datetime | None = None
    severity: str = ""
    peak: float | None = None
    polls: int = 0


@dataclass
class Replay:
    firings: list[Firing] = field(default_factory=list)
    points: int = 0


_SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}


def replay(rule: dict, points: Iterable[tuple[datetime, float | None]]) -> Replay:
    """Run the rule over a host's stored readings, oldest first (None: a
    poll with no value): the stretches its alert would have been open.
    Cooldown, suppressions and acknowledgements are not replayed."""
    state = HoldState()
    result = Replay()
    current: Firing | None = None
    for read_at, value in points:
        result.points += 1
        out = step(rule, state, value, read_at)
        if out.fire:
            if current is None:
                current = Firing(started_at=read_at, severity=out.level or "")
                result.firings.append(current)
            current.polls += 1
            if _SEVERITY_ORDER.get(out.level or "", 0) > _SEVERITY_ORDER.get(current.severity, 0):
                current.severity = out.level or current.severity
            if out.value is not None and (current.peak is None or _further(rule, out.value, current.peak)):
                current.peak = out.value
        elif out.resolve and current is not None:
            current.ended_at = read_at
            current = None
    return result


def _further(rule: dict, value: float, peak: float) -> bool:
    if str(rule.get("operator") or ">=") in ("<", "<="):
        return value < peak
    return value > peak


def fill_gaps(
    samples: list[tuple[datetime, float]], interval_seconds: int, start: datetime, end: datetime
) -> list[tuple[datetime, float | None]]:
    """Stored samples (oldest first) as polls: a poll with no value (None)
    every ``interval_seconds`` where samples are missing for longer than
    one and a half intervals, from ``start`` to ``end``, so a no-data rule
    can be replayed over a history that keeps only the values read."""
    step_s = max(1, int(interval_seconds))
    gap = timedelta(seconds=step_s * 1.5)
    out: list[tuple[datetime, float | None]] = []
    last = start
    for at, value in samples:
        if at - last > gap:
            t = last + timedelta(seconds=step_s)
            while at - t > timedelta(seconds=step_s / 2):
                out.append((t, None))
                t += timedelta(seconds=step_s)
        out.append((at, value))
        last = at
    if end - last > gap:
        t = last + timedelta(seconds=step_s)
        while t <= end:
            out.append((t, None))
            t += timedelta(seconds=step_s)
    return out
