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

Compound conditions (``conditions``, stored as JSON): AND / OR groups of
plain comparisons on other whole-host metrics, combined with the rule's own
condition: ``{"match": "all" | "any", "groups": [{"match": "all" | "any",
"conditions": [{"metric", "operator", "value"}, ...]}, ...]}``. The rule's
own condition and each group are joined by the top-level ``match``; the
comparisons of a group by its own. A metric the poll did not read is
unknown: a group or rule whose answer depends on it neither fires nor
resolves (``combine``). A compound rule has no reset level (it resolves
when the whole condition is false) and is never a no-data rule.

Active schedule (``schedule_days``, ``schedule_start``, ``schedule_end``,
``schedule_time_zone``): the weekdays (bit 0 = Monday; 0: every day) and
hours (``HH:MM``; both empty: all day; an end at or before the start
crosses midnight) the rule is watched, in an IANA time zone (empty: UTC).
Outside them the rule is paused: its hold starts again, nothing is raised
and an open alert stays until a poll inside them judges it.
"""

from __future__ import annotations

import bisect
import json
import zoneinfo
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

RULE_TYPE_THRESHOLD = "threshold"
RULE_TYPE_RATE = "rate_of_change"
RULE_TYPE_NO_DATA = "no_data"
RULE_TYPES: tuple[str, ...] = (RULE_TYPE_THRESHOLD, RULE_TYPE_RATE, RULE_TYPE_NO_DATA)

# The operators a second level and a reset level make sense for.
ORDERED_OPERATORS: tuple[str, ...] = (">", ">=", "<", "<=")
_ABOVE = (">", ">=")

LEVEL_CRITICAL = "critical"

# Compound conditions: how a group's comparisons, and the rule's own
# condition and its groups, are joined; the most groups and comparisons.
MATCH_ALL = "all"
MATCH_ANY = "any"
MATCHES: tuple[str, ...] = (MATCH_ALL, MATCH_ANY)
MAX_GROUPS = 5
MAX_GROUP_CONDITIONS = 10
CONDITION_OPERATORS: tuple[str, ...] = (">", ">=", "<", "<=", "==", "!=")

# The active schedule: every weekday (bit 0 = Monday).
ALL_DAYS_MASK = 0b1111111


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


# ── Compound conditions ───────────────────────────────────────────────────


def normalize_conditions(raw: object, is_metric: Callable[[str], bool]) -> dict | None:
    """The compound conditions of a rule from the API (a dict, JSON text,
    or None / '' / no groups for none) in their stored shape; ValueError
    naming the fault. ``is_metric``: whether a whole-host metric exists."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("conditions must be JSON") from None
    if not isinstance(raw, dict):
        raise ValueError("conditions must be an object with match and groups")
    match = str(raw.get("match") or MATCH_ALL)
    if match not in MATCHES:
        raise ValueError(f"conditions match must be one of: {', '.join(MATCHES)}")
    groups_raw = raw.get("groups") or []
    if not isinstance(groups_raw, list):
        raise ValueError("conditions groups must be a list")
    if not groups_raw:
        return None
    if len(groups_raw) > MAX_GROUPS:
        raise ValueError(f"A rule has at most {MAX_GROUPS} condition groups")
    groups = []
    for group in groups_raw:
        if not isinstance(group, dict):
            raise ValueError("Each condition group is an object with match and conditions")
        group_match = str(group.get("match") or MATCH_ALL)
        if group_match not in MATCHES:
            raise ValueError(f"A group's match must be one of: {', '.join(MATCHES)}")
        items = group.get("conditions") or []
        if not isinstance(items, list) or not items:
            raise ValueError("Each condition group needs at least one condition")
        if len(items) > MAX_GROUP_CONDITIONS:
            raise ValueError(f"A condition group has at most {MAX_GROUP_CONDITIONS} conditions")
        conditions = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each condition is an object with metric, operator and value")
            metric = str(item.get("metric") or "").strip()
            if not metric or not is_metric(metric):
                raise ValueError(f"Condition metric '{metric}' is not a whole-host metric the poll reads")
            operator = str(item.get("operator") or "")
            if operator not in CONDITION_OPERATORS:
                raise ValueError(f"A condition's operator must be one of: {', '.join(CONDITION_OPERATORS)}")
            try:
                value = float(item.get("value"))  # type: ignore[arg-type]
            except TypeError, ValueError:
                raise ValueError("A condition's value must be a number") from None
            conditions.append({"metric": metric, "operator": operator, "value": value})
        groups.append({"match": group_match, "conditions": conditions})
    return {"match": match, "groups": groups}


def rule_conditions(rule: Mapping) -> dict | None:
    """A rule's compound conditions (stored JSON text or already a dict);
    None for none or for stored text that does not parse."""
    raw = rule.get("conditions")
    if isinstance(raw, dict):
        return raw if raw.get("groups") else None
    if not raw:
        return None
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) and parsed.get("groups") else None


def condition_metrics(conditions: Mapping | None) -> list[str]:
    """The metrics a rule's compound conditions read, each once."""
    seen: list[str] = []
    for group in (conditions or {}).get("groups") or []:
        for item in group.get("conditions") or []:
            if item["metric"] not in seen:
                seen.append(item["metric"])
    return seen


def combine(match: str, answers: Iterable[bool | None]) -> bool | None:
    """``all`` / ``any`` over answers where None is unknown: all is False
    once any is False, any is True once any is True; otherwise an unknown
    answer leaves the whole unknown."""
    values = list(answers)
    if match == MATCH_ANY:
        if any(v is True for v in values):
            return True
        return None if any(v is None for v in values) else False
    if any(v is False for v in values):
        return False
    return None if any(v is None for v in values) else True


def compound_state(conditions: Mapping, own: bool | None, values: Mapping[str, float | None]) -> bool | None:
    """Whether a compound rule holds: its own condition ``own`` (None:
    unknown) and each group over ``values`` (metric -> the value read,
    None or missing: not read), joined by the top-level match."""
    answers: list[bool | None] = [own]
    for group in conditions.get("groups") or []:
        answers.append(
            combine(
                str(group.get("match") or MATCH_ALL),
                (
                    None
                    if values.get(item["metric"]) is None
                    else check_threshold(values.get(item["metric"]), item["operator"], float(item["value"]))
                    for item in group.get("conditions") or []
                ),
            )
        )
    return combine(str(conditions.get("match") or MATCH_ALL), answers)


def validate_compound(rule: Mapping) -> str | None:
    """The fault of a rule's compound conditions against its other fields
    (None when they fit): no reset level, not a no-data rule."""
    if rule_conditions(rule) is None:
        return None
    if rule_type(dict(rule)) == RULE_TYPE_NO_DATA:
        return "A no-data rule has no compound conditions"
    if _optional_float(rule.get("reset_value")) is not None:
        return "A rule with compound conditions has no reset level"
    return None


# ── Active schedule ───────────────────────────────────────────────────────


def _minutes(text: str) -> int:
    """Minutes past midnight of ``HH:MM``; ValueError otherwise."""
    hours, _, minutes = text.partition(":")
    if len(hours) not in (1, 2) or len(minutes) != 2 or not hours.isdigit() or not minutes.isdigit():
        raise ValueError(text)
    h, m = int(hours), int(minutes)
    if h > 23 or m > 59:
        raise ValueError(text)
    return h * 60 + m


def normalize_schedule(days: object, start: object, end: object, time_zone: object) -> dict:
    """A rule's active schedule from the API in its stored shape;
    ValueError naming the fault."""
    try:
        mask = int(days or 0)  # type: ignore[call-overload]
    except TypeError, ValueError:
        raise ValueError("schedule_days must be a weekday mask (bit 0 = Monday)") from None
    if not 0 <= mask <= ALL_DAYS_MASK:
        raise ValueError("schedule_days must be 0 to 127 (bit 0 = Monday)")
    start_text, end_text = str(start or "").strip(), str(end or "").strip()
    if bool(start_text) != bool(end_text):
        raise ValueError("Give both schedule_start and schedule_end, or neither")
    if start_text:
        try:
            first, last = _minutes(start_text), _minutes(end_text)
        except ValueError:
            raise ValueError("schedule_start and schedule_end are HH:MM") from None
        if first == last:
            raise ValueError("schedule_start and schedule_end must differ (leave both empty for all day)")
        start_text, end_text = f"{first // 60:02d}:{first % 60:02d}", f"{last // 60:02d}:{last % 60:02d}"
    zone = str(time_zone or "").strip()
    if zone:
        try:
            zoneinfo.ZoneInfo(zone)
        except zoneinfo.ZoneInfoNotFoundError, ValueError:
            raise ValueError(f"'{zone[:64]}' is not an IANA time zone") from None
    return {
        "schedule_days": 0 if mask == ALL_DAYS_MASK else mask,
        "schedule_start": start_text,
        "schedule_end": end_text,
        "schedule_time_zone": zone,
    }


def has_schedule(rule: Mapping) -> bool:
    return bool(int(rule.get("schedule_days") or 0) or rule.get("schedule_start"))


def schedule_active(rule: Mapping, at: datetime) -> bool:
    """Whether the rule is watched at ``at``: on one of its weekdays and
    inside its hours, in its time zone. A band that crosses midnight
    belongs to the day it starts. A stored value that does not parse
    leaves the rule always active."""
    if not has_schedule(rule):
        return True
    mask = int(rule.get("schedule_days") or 0) or ALL_DAYS_MASK
    zone_name = str(rule.get("schedule_time_zone") or "")
    try:
        zone = zoneinfo.ZoneInfo(zone_name) if zone_name else UTC
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        zone = UTC
    local = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(zone)
    start_text, end_text = str(rule.get("schedule_start") or ""), str(rule.get("schedule_end") or "")
    if not start_text or not end_text:
        return bool(mask >> local.weekday() & 1)
    try:
        first, last = _minutes(start_text), _minutes(end_text)
    except ValueError:
        return True
    now = local.hour * 60 + local.minute
    if first < last:
        return first <= now < last and bool(mask >> local.weekday() & 1)
    if now >= first:
        return bool(mask >> local.weekday() & 1)
    if now < last:
        return bool(mask >> ((local.weekday() - 1) % 7) & 1)
    return False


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


def step(
    rule: dict,
    state: HoldState,
    value: float | None,
    read_at: datetime,
    others: Mapping[str, float | None] | None = None,
) -> Step:
    """Advance ``state`` by one poll that read ``value`` (None: not read)
    at ``read_at`` and say what happens to the rule's alert. ``others``:
    the values the poll read of the metrics of the rule's compound
    conditions."""
    kind = rule_type(rule)
    before = state.since
    judged: float | None = None
    level: str | None = None
    if not schedule_active(rule, read_at):
        # Paused: the hold starts again; an open alert is left as it is.
        if kind == RULE_TYPE_RATE and value is not None:
            state.previous = (value, read_at)
        return _clear(state, before)
    compound = rule_conditions(rule) if kind != RULE_TYPE_NO_DATA else None
    if compound is not None:
        judged = value
        if kind == RULE_TYPE_RATE and value is not None:
            judged = rate_per_minute(state.previous, value, read_at)
            state.previous = (value, read_at)
        own_level = level_for(rule, judged) if judged is not None else None
        holds = compound_state(compound, None if judged is None else own_level is not None, others or {})
        if holds is None:
            # A metric the poll did not read decides it: nothing changes.
            return Step()
        if not holds:
            out = _clear(state, before)
            out.value = judged
            out.resolve = True
            return out
        level = own_level or str(rule.get("severity") or "warning")
    elif kind == RULE_TYPE_NO_DATA:
        level = str(rule.get("severity") or "warning") if value is None else None
        if value is not None:
            out = _clear(state, before)
            out.resolve = True
            return out
    if compound is None and kind != RULE_TYPE_NO_DATA:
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


def replay(
    rule: dict,
    points: Iterable[tuple[datetime, float | None]],
    others_at: Callable[[datetime], Mapping[str, float | None]] | None = None,
) -> Replay:
    """Run the rule over a host's stored readings, oldest first (None: a
    poll with no value): the stretches its alert would have been open.
    ``others_at``: the values of the compound conditions' metrics at a
    read time (``values_at``). Cooldown, suppressions and acknowledgements
    are not replayed; the schedule is."""
    state = HoldState()
    result = Replay()
    current: Firing | None = None
    for read_at, value in points:
        result.points += 1
        out = step(rule, state, value, read_at, others_at(read_at) if others_at is not None else None)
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


def values_at(
    series: Mapping[str, list[tuple[datetime, float]]], at: datetime, max_age: timedelta
) -> dict[str, float | None]:
    """Each metric's newest stored value at or before ``at`` and no older
    than ``max_age`` (None: none), from its samples oldest first: the
    values a poll at ``at`` would have read, for the rule Test."""
    out: dict[str, float | None] = {}
    for metric, samples in series.items():
        index = bisect.bisect_right(samples, at, key=lambda sample: sample[0]) - 1
        out[metric] = samples[index][1] if index >= 0 and at - samples[index][0] <= max_age else None
    return out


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
