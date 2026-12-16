"""Services: a named set of inventory hosts, interfaces of hosts and
synthetic probes with a status of its own (docs/service-monitoring.md).

Pure logic, no database and no I/O; ``netcontrol.routes.services`` stores,
evaluates and serves services.

- ``validate_service``: the writable fields (``name``, ``description``,
  ``enabled``, ``sla``, ``members``) as the API takes them.
- Member states (``up`` / ``down`` / ``unknown``): ``host_member_state``
  from the host's stored availability state, ``interface_member_state``
  from the newest interface table the poll stored for the host,
  ``probe_member_state`` from the probe's status.
- ``service_status``: ``down`` when a required member (no ``group_name``) is
  down or every member of a redundancy group (members sharing a
  ``group_name``) is down; ``degraded`` when some member of a redundancy
  group is down; ``unknown`` when no member has a known state (or there are
  no members, or the service is disabled); else ``up``.
- ``periods_uptime`` / ``daily_uptime``: time-weighted uptime from the
  stored status periods with the rule of the availability page
  (``routes.db.topology_availability.topology_uptime``: degraded counts as
  available, unknown time is left out).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from routes.db.topology_availability import topology_uptime

from netcontrol.interface_rules import normalize_interface_name

MEMBER_TYPES: tuple[str, ...] = ("host", "interface", "probe")
STATUSES: tuple[str, ...] = ("up", "degraded", "down", "unknown")
MEMBER_STATES: tuple[str, ...] = ("up", "down", "unknown")
MAX_SERVICES = 200
MAX_MEMBERS = 200
NAME_MAX = 120
DESCRIPTION_MAX = 500
GROUP_NAME_MAX = 60
IF_NAME_MAX = 100
WINDOW_DAYS_RANGE = (1, 365)
DEFAULT_WINDOW_DAYS = 30
SLA_FIELDS: tuple[str, ...] = (
    "uptime_target_pct",
    "uptime_warning_pct",
    "latency_target_ms",
    "latency_warning_ms",
    "window_days",
)
WRITABLE_FIELDS: tuple[str, ...] = ("name", "description", "enabled", "sla", "members")
SLA_METRICS: tuple[str, ...] = ("uptime", "latency")
# How an alert level ranks: a service alert is sent when the status gets
# worse than the level already sent.
ALERT_LEVELS = {"up": 0, "unknown": 0, "degraded": 1, "down": 2}

_FMT = "%Y-%m-%d %H:%M:%S"


class ServiceValidationError(ValueError):
    """A writable field is not valid; the message says which."""


def _text(name: str, value: Any, max_len: int, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ServiceValidationError(f"{name} must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise ServiceValidationError(f"{name} is required")
    if len(value) > max_len:
        raise ServiceValidationError(f"{name} must be at most {max_len} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" or ord(ch) == 127 for ch in value):
        raise ServiceValidationError(f"{name} must not contain control characters")
    return value


def _number(name: str, value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ServiceValidationError(f"sla.{name} must be a number or null")
    return float(value)


def _positive_id(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ServiceValidationError(f"{name} must be an id")
    return value


def validate_sla(value: Any, current: dict | None = None) -> dict[str, Any]:
    """The SLA object: each target with its warning (both null: no target
    for that metric). Uptime: 0..100, warning <= target. Latency: warning >=
    target > 0. ``window_days`` 1..365. Keys left out keep ``current``
    (or their default)."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ServiceValidationError("sla must be an object")
    unknown = sorted(set(value) - set(SLA_FIELDS))
    if unknown:
        raise ServiceValidationError(f"sla: unknown fields: {', '.join(unknown)}")
    base = {k: (current or {}).get(k) for k in SLA_FIELDS}
    if base.get("window_days") is None:
        base["window_days"] = DEFAULT_WINDOW_DAYS
    merged = {**base, **value}
    out: dict[str, Any] = {k: _number(k, merged.get(k)) for k in SLA_FIELDS if k != "window_days"}
    days = merged.get("window_days")
    if isinstance(days, float) and days.is_integer():
        days = int(days)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
        raise ServiceValidationError("sla.window_days must be a whole number from 1 to 365")
    out["window_days"] = days
    target, warning = out["uptime_target_pct"], out["uptime_warning_pct"]
    if (target is None) != (warning is None):
        raise ServiceValidationError("sla: set uptime_target_pct and uptime_warning_pct together (or neither)")
    if target is not None and warning is not None:
        if not (0 <= target <= 100 and 0 <= warning <= 100):
            raise ServiceValidationError("sla: uptime targets must be from 0 to 100")
        if warning > target:
            raise ServiceValidationError("sla: uptime_warning_pct must be at most uptime_target_pct")
    target, warning = out["latency_target_ms"], out["latency_warning_ms"]
    if (target is None) != (warning is None):
        raise ServiceValidationError("sla: set latency_target_ms and latency_warning_ms together (or neither)")
    if target is not None and warning is not None:
        if not target > 0:
            raise ServiceValidationError("sla: latency_target_ms must be above 0")
        if warning < target:
            raise ServiceValidationError("sla: latency_warning_ms must be at least latency_target_ms")
    return out


def validate_members(value: Any) -> list[dict[str, Any]]:
    """The member list (it replaces all members): at most ``MAX_MEMBERS``
    of ``{"member_type", "host_id", "if_name", "probe_id", "group_name"}``.
    Exact repeats are dropped. Whether the hosts and probes exist is the
    route's check."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ServiceValidationError("members must be a list")
    if len(value) > MAX_MEMBERS:
        raise ServiceValidationError(f"members: at most {MAX_MEMBERS}")
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for index, raw in enumerate(value):
        where = f"members[{index}]"
        if not isinstance(raw, dict):
            raise ServiceValidationError(f"{where} must be an object")
        member_type = raw.get("member_type")
        if member_type not in MEMBER_TYPES:
            raise ServiceValidationError(f"{where}.member_type must be one of {', '.join(MEMBER_TYPES)}")
        group = raw.get("group_name")
        group_name = _text(f"{where}.group_name", "" if group is None else group, GROUP_NAME_MAX)
        member: dict[str, Any] = {
            "member_type": member_type,
            "host_id": None,
            "if_name": "",
            "probe_id": None,
            "group_name": group_name,
        }
        if member_type in ("host", "interface"):
            if raw.get("host_id") is None:
                raise ServiceValidationError(f"{where}: a {member_type} member needs host_id")
            member["host_id"] = _positive_id(f"{where}.host_id", raw.get("host_id"))
        if member_type == "interface":
            if_name = raw.get("if_name")
            member["if_name"] = _text(f"{where}.if_name", "" if if_name is None else if_name, IF_NAME_MAX)
            if not member["if_name"]:
                raise ServiceValidationError(f"{where}: an interface member needs if_name")
        if member_type == "probe":
            if raw.get("probe_id") is None:
                raise ServiceValidationError(f"{where}: a probe member needs probe_id")
            member["probe_id"] = _positive_id(f"{where}.probe_id", raw.get("probe_id"))
        key = (
            member_type,
            member["host_id"],
            normalize_interface_name(member["if_name"]),
            member["probe_id"],
            group_name,
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(member)
    return out


def validate_service(body: Any, current: dict | None = None) -> dict[str, Any]:
    """The writable fields of a service from a request body, checked. A
    create (no ``current``) needs ``name``; an update changes only the
    fields given (``members``, when given, replaces all members). Keys that
    are not writable are ignored."""
    if not isinstance(body, dict):
        raise ServiceValidationError("The body must be a JSON object")
    out: dict[str, Any] = {}
    if current is None or "name" in body:
        if body.get("name") is None:
            raise ServiceValidationError("name is required")
        out["name"] = _text("name", body.get("name"), NAME_MAX, allow_empty=False)
    if current is None or "description" in body:
        description = body.get("description")
        out["description"] = _text("description", "" if description is None else description, DESCRIPTION_MAX)
    if current is None or "enabled" in body:
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ServiceValidationError("enabled must be true or false")
        out["enabled"] = enabled
    if current is None or "sla" in body:
        out["sla"] = validate_sla(body.get("sla"), (current or {}).get("sla"))
    if current is None or "members" in body:
        out["members"] = validate_members(body.get("members"))
    return out


# ── Member states ────────────────────────────────────────────────────────────


def host_member_state(host_state: str | None) -> tuple[str, str]:
    """A host member's ``(state, detail)`` from the host's stored
    availability state (the newest host transition; down includes a host
    unreachable behind another; ``unknown``: an up host no longer polled,
    ``netcontrol.poll_staleness``)."""
    if host_state == "up":
        return "up", ""
    if host_state == "down":
        return "down", "host down"
    if host_state == "unknown":
        return "unknown", "not polled"
    return "unknown", "not polled yet"


def interface_member_state(host_state: str | None, interfaces: Sequence[dict] | None, if_name: str) -> tuple[str, str]:
    """An interface member's ``(state, detail)``: ``down`` while its host
    is down; else from the newest interface table the poll stored for the
    host (``if_details``: ``up``; ``down`` or ``admin_down``: down), names
    compared as ``normalize_interface_name`` does; ``unknown`` when the
    table has no such interface (or none was stored)."""
    if host_state == "down":
        return "down", "host down"
    wanted = normalize_interface_name(if_name)
    for row in interfaces or []:
        if normalize_interface_name(str(row.get("name") or "")) != wanted:
            continue
        status = str(row.get("status") or "")
        if status == "up":
            return "up", ""
        if status == "admin_down":
            return "down", "admin down"
        return "down", "down"
    if not interfaces:
        return "unknown", "no interface data"
    return "unknown", "interface not found"


def probe_member_state(probe: dict | None) -> tuple[str, str]:
    """A probe member's ``(state, detail)``: the probe's status and its
    last detail."""
    if probe is None:
        return "unknown", "probe not found"
    status = str(probe.get("status") or "unknown")
    if not probe.get("enabled"):
        return "unknown", "probe disabled"
    return (status if status in MEMBER_STATES else "unknown"), str(probe.get("last_detail") or "")


def service_status(members: Iterable[tuple[str, str]], *, enabled: bool = True) -> str:
    """The status of a service from its members' ``(state, group_name)``."""
    rows = list(members)
    if not enabled or not rows or all(state not in ("up", "down") for state, _group in rows):
        return "unknown"
    groups: dict[str, list[str]] = {}
    for state, group in rows:
        if group:
            groups.setdefault(group, []).append(state)
        elif state == "down":
            return "down"
    if any(all(state == "down" for state in states) for states in groups.values()):
        return "down"
    if any("down" in states for states in groups.values()):
        return "degraded"
    return "up"


# ── Uptime ───────────────────────────────────────────────────────────────────


def _parse(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


def _text_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_FMT)


def parse_utc(value: Any) -> datetime | None:
    """A stored time (a ``TIMESTAMPTZ`` as PostgreSQL prints it, naive UTC
    text, ISO text or a ``datetime``) as an aware UTC datetime; None for
    none."""
    return _parse(value)


def iso_z(value: Any) -> str | None:
    """A stored time as the API returns it: ISO 8601 UTC with ``Z``
    (``2026-11-30T10:00:00Z``); None for none."""
    moment = _parse(value)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def period_transitions(periods: Sequence[dict]) -> list[tuple[str, str]]:
    """``(at, status)`` in time order from status periods (``status``,
    ``started_at``, ``ended_at``; time order), with a change to ``unknown``
    where a period ended and no other began at once."""
    transitions: list[tuple[str, str]] = []
    rows = [p for p in periods if _parse(p.get("started_at")) is not None]
    rows.sort(key=lambda p: _parse(p.get("started_at")) or datetime.min.replace(tzinfo=UTC))
    for index, period in enumerate(rows):
        started = _parse(period.get("started_at"))
        assert started is not None
        transitions.append((_text_utc(started), str(period.get("status") or "unknown")))
        ended = _parse(period.get("ended_at"))
        following = _parse(rows[index + 1].get("started_at")) if index + 1 < len(rows) else None
        if ended is not None and (following is None or following > ended):
            transitions.append((_text_utc(ended), "unknown"))
    return transitions


def periods_uptime(periods: Sequence[dict], window_start: datetime, now: datetime) -> dict[str, Any]:
    """Time-weighted availability over ``[window_start, now]`` from the
    status periods of one service (``topology_uptime``): ``uptime_pct``
    (None when no state was known), ``up_seconds``, ``degraded_seconds``,
    ``down_seconds``, ``unknown_seconds``."""
    out = topology_uptime(
        "unknown",
        period_transitions(periods),
        window_start=_text_utc(window_start),
        now=_text_utc(now),
    )
    out.pop("outages", None)
    return out


def daily_uptime(periods: Sequence[dict], window_start: datetime, now: datetime) -> list[dict[str, Any]]:
    """One entry per UTC day from the day of ``window_start`` to the day of
    ``now``, oldest first: ``{"day", "uptime_pct"}`` over the part of the
    day inside the window (None for a day with no known state)."""
    start = window_start.astimezone(UTC)
    end = now.astimezone(UTC)
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    out: list[dict[str, Any]] = []
    while day <= end:
        lo = max(day, start)
        hi = min(day + timedelta(days=1), end)
        value = periods_uptime(periods, lo, hi)["uptime_pct"] if hi > lo else None
        out.append({"day": day.strftime("%Y-%m-%d"), "uptime_pct": value})
        day += timedelta(days=1)
    return out
