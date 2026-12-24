"""Sensor diagnostics for a Meraki MT alert.

When a Meraki alert that explains a topology availability alert
(``incident_match``) is about an MT sensor, the alert detail adds what the
Meraki alert itself carries about the sensor: which sensor, the metric, the
reading that tripped it, its unit, the threshold and the time it was
observed.

Nothing is called live. The values come only from the stored Meraki alert
(``detail.alert_data``: a webhook's ``trigger`` / ``triggerData`` with a
timestamp, and the sensor alert profile's ``conditions`` with ``threshold``,
``unit``, ``direction`` and ``duration``). Rules:

  - a threshold is shown only when a condition of the alert states one; it is
    never worked out from the reading or from a typical value;
  - a reading always carries the time Meraki observed it, and is marked
    ``stale`` when the Meraki alert has resolved or the reading is older than
    :data:`STALE_AFTER` against the time the alert is viewed (an open alert)
    or the last time it was seen (a resolved one is always stale); it is never
    called the current value;
  - an offline sensor shows no reading at all (the last one says nothing
    about now) and the time the Meraki alert started;
  - a value, unit, threshold or time the alert does not carry reads as not
    reported, never zero.

Pure: no I/O.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.meraki.incident_match import parse_when
from netcontrol.integrations.meraki.radios import number

STALE_AFTER = timedelta(hours=1)
_FMT = "%Y-%m-%d %H:%M:%S"
_TEXT_FIELDS = ("alert_type", "title", "message", "condition")
_MAX_DEPTH = 4

# Meraki text that says the sensor itself is not reporting.
_OFFLINE_RE = re.compile(
    r"\b(offline|unreachable|disconnect\w*|not\s+reporting|went\s+down|is\s+down)\b", re.IGNORECASE
)
# Leaves of a metric's value object, with the unit the key itself names.
_VALUE_KEYS: tuple[tuple[str, str], ...] = (
    ("celsius", "°C"),
    ("fahrenheit", "°F"),
    ("relativePercentage", "%"),
    ("percentage", "%"),
    ("level", ""),
    ("concentration", ""),
    ("value", ""),
)
_UNITS = {"celsius": "°C", "fahrenheit": "°F", "percent": "%", "percentage": "%", "%": "%"}
_BOOL_METRICS = {"door": ("open", "open", "closed"), "water": ("present", "water detected", "no water")}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _words(match: dict) -> str:
    return " ".join(_text(match.get(f)).replace("_", " ") for f in _TEXT_FIELDS)


def is_offline(match: dict) -> bool:
    """Whether the Meraki alert says the sensor itself is offline."""
    return bool(_OFFLINE_RE.search(_words(match)))


def _alert_data(match: dict) -> dict:
    return _dict(_dict(match.get("detail")).get("alert_data"))


def _when(value: Any) -> str:
    """UTC ``YYYY-MM-DD HH:MM:SS`` of an epoch (seconds or milliseconds) or
    an ISO time; ``""`` when it is neither."""
    if isinstance(value, bool):
        return ""
    stamp = number(value) if isinstance(value, int | float) else None
    if stamp is not None and stamp > 1e9:
        try:
            return datetime.fromtimestamp(stamp / 1000 if stamp > 1e11 else stamp, UTC).strftime(_FMT)
        except OverflowError, OSError, ValueError:
            return ""
    moment = parse_when(value) if isinstance(value, str) else None
    return moment.astimezone(UTC).strftime(_FMT) if moment else ""


def _triggers(data: dict) -> list[dict]:
    """The trigger objects of the alert data, newest listed last as sent."""
    found = [_dict(data.get("trigger"))]
    listed = data.get("triggerData")
    for item in listed if isinstance(listed, list) else []:
        item = _dict(item)
        found.append({**item, **_dict(item.get("trigger"))} if item.get("trigger") else item)
    return [t for t in found if t]


def _conditions(data: dict) -> list[dict]:
    raw = data.get("conditions", data.get("condition"))
    return [c for c in (raw if isinstance(raw, list) else [raw]) if isinstance(c, dict)]


def _leaf(value: Any, depth: int = 0) -> tuple[float, str] | None:
    """The first number under a metric's value object and the unit its key
    names."""
    if isinstance(value, dict) and depth <= _MAX_DEPTH:
        for key, unit in _VALUE_KEYS:
            got = value.get(key)
            nested = _leaf(got, depth + 1) if isinstance(got, dict) else None
            n = number(got) if not isinstance(got, dict) else None
            if n is not None:
                return n, unit
            if nested:
                return nested
    return None


def _metric(trigger: dict, conditions: list[dict], match: dict) -> str:
    for source in (trigger.get("type"), trigger.get("metric"), *(c.get("type") or c.get("metric") for c in conditions)):
        if _text(source):
            return _text(source).lower()
    words = _words(match).lower()
    for name in ("temperature", "humidity", "water", "door", "battery", "co2", "tvoc", "pm25", "noise", "power"):
        if re.search(rf"\b{name}\b", words):
            return name
    return ""


def _reading(trigger: dict, metric: str) -> dict[str, Any] | None:
    """``{"value", "unit", "text"}`` of the reading, or ``None``."""
    flag = _BOOL_METRICS.get(metric)
    if flag:
        got = _dict(trigger.get(metric)).get(flag[0], trigger.get(flag[0]))
        if isinstance(got, bool):
            return {"value": got, "unit": "", "text": flag[1] if got else flag[2]}
    leaf = _leaf(trigger.get(metric)) if metric else None
    if leaf is None and number(trigger.get("sensorValue")) is not None:
        leaf = (number(trigger.get("sensorValue")) or 0.0, "")
    if leaf is None:
        return None
    return {"value": leaf[0], "unit": leaf[1], "text": ""}


def _fmt(value: float) -> str:
    return f"{value:g}"


def _limit(cond: dict, metric: str) -> tuple[float, str] | None:
    """The limit of a condition and the unit its own keys name. Flat form:
    ``threshold`` is a number, the unit is the condition's ``unit``. Nested
    form (sensor alert profiles): ``threshold`` is ``{"temperature":
    {"celsius": 30}}``, the key names the unit."""
    raw = cond.get("threshold")
    if isinstance(raw, dict):
        for key in (metric, *raw):
            leaf = _leaf(raw.get(key)) if isinstance(raw.get(key), dict) else None
            if leaf is None and key and number(raw.get(key)) is not None:
                leaf = (number(raw.get(key)) or 0.0, "")
            if leaf is not None:
                return leaf
        return _leaf(raw)
    limit = number(raw)
    return None if limit is None else (limit, "")


def _threshold(conditions: list[dict], metric: str) -> dict[str, Any] | None:
    """The threshold a condition states for ``metric``; ``None`` when none
    does. A condition naming another metric is not used."""
    for cond in conditions:
        kind = _text(cond.get("type") or cond.get("metric")).lower()
        if kind and metric and kind != metric:
            continue
        found = _limit(cond, metric)
        if found is None:
            continue
        limit, leaf_unit = found
        raw_unit = _text(cond.get("unit"))
        unit = leaf_unit or _UNITS.get(raw_unit.lower(), raw_unit)
        duration = number(cond.get("duration"))
        return {
            "value": limit,
            "unit": unit,
            "direction": _text(cond.get("direction")),
            "duration_seconds": int(duration) if duration is not None else None,
        }
    return None


def _unit_text(unit: str) -> str:
    return "" if not unit else (unit if unit in ("%", "°C", "°F") else f" {unit}")


def diagnosis(match: dict, serial: str) -> dict[str, Any]:
    """The sensor reading of the Meraki alert ``match``. ``status`` is
    ``offline`` (the alert says the sensor is offline: no reading),
    ``ok`` (the alert carries a reading) or ``no_reading`` (it carries none)."""
    name = _text(match.get("device_name"))
    started = _text(match.get("started_at")) or _text(match.get("first_seen"))
    out: dict[str, Any] = {
        "serial": serial,
        "sensor_name": name,
        "metric": "",
        "reading": None,
        "threshold": None,
        "observed_at": "",
        "stale": False,
    }
    who = f"{name} ({serial})" if name else serial
    if is_offline(match):
        since = f" since {started} UTC" if started else ""
        return {
            **out,
            "status": "offline",
            "observed_at": started,
            "text": f"{who} is offline{since}. Its last reading is not shown: it says nothing about now.",
        }
    data = _alert_data(match)
    conditions = _conditions(data)
    triggers = _triggers(data)
    trigger, metric, reading = _newest_reading(triggers, conditions, match)
    out["metric"] = metric
    threshold = _threshold(conditions, metric)
    if reading is None:
        return {
            **out,
            "status": "no_reading",
            "threshold": threshold,
            "text": f"{who}: Meraki's alert does not carry a reading, so none is shown.",
        }
    # A reading with no unit of its own stays unitless: the condition's unit
    # is the threshold's, not necessarily the reading's.
    unit = reading["unit"]
    observed = _when(trigger.get("ts", trigger.get("timestamp", trigger.get("occurredAt"))))
    stale = _is_stale(match, observed)
    label = metric or "reading"
    shown = reading["text"] or f"{_fmt(reading['value'])}{_unit_text(unit)}"
    parts = [f"{who}: {label} {shown}"]
    parts.append(f"observed {observed} UTC" if observed else "observation time not reported")
    if threshold:
        direction = f" {threshold['direction']}" if threshold["direction"] else ""
        lasting = f" for {threshold['duration_seconds']} s" if threshold["duration_seconds"] else ""
        parts.append(f"threshold{direction} {_fmt(threshold['value'])}{_unit_text(threshold['unit'])}{lasting}")
    else:
        parts.append("threshold not reported")
    text = "; ".join(parts) + "."
    if stale:
        text += " This was the reading at that time and may be out of date."
    return {
        **out,
        "status": "ok",
        "reading": {"value": reading["value"], "unit": unit, "text": reading["text"]},
        "threshold": threshold,
        "observed_at": observed,
        "stale": stale,
        "text": text,
    }


def _newest_reading(
    triggers: list[dict], conditions: list[dict], match: dict
) -> tuple[dict, str, dict[str, Any] | None]:
    """The trigger, metric and reading to show: the newest trigger (they are
    listed oldest first) that carries a reading. With none that does, the
    newest trigger, so the metric still reads right."""
    for trigger in reversed(triggers):
        metric = _metric(trigger, conditions, match)
        reading = _reading(trigger, metric)
        if reading is not None:
            return trigger, metric, reading
    trigger = triggers[-1] if triggers else {}
    return trigger, _metric(trigger, conditions, match), None


def _now() -> datetime:
    return datetime.now(UTC)


def _is_stale(match: dict, observed: str) -> bool:
    """Whether the reading is not current: the Meraki alert has resolved,
    the time is not reported, or it is older than :data:`STALE_AFTER`
    against the later of the last sighting and now: an open webhook-only
    alert keeps showing its reading until the webhook expiry resolves it, so
    the last sighting alone would never age it."""
    if _text(match.get("status")) == "resolved" or not observed:
        return True
    seen = parse_when(match.get("last_seen")) or parse_when(match.get("started_at"))
    at = parse_when(observed)
    if not at:
        return True
    current = _now()
    reference = max(seen, current) if seen else current
    return reference - at > STALE_AFTER
