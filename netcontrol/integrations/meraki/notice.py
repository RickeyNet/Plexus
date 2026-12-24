"""The observations a Meraki alert notification carries after its headline.

The headline is the Meraki-reported condition and the affected resource
(``netcontrol.routes.meraki_alerts._message``). ``observations`` adds the
labelled readings Meraki sent with the alert (units where the field names
one) and when it started: ``"Affected: ...; Duration: 300; Since: ..."``.

Pure and total: a row with no detail, or detail it cannot read, gives
``""`` so the notification is just the headline. The text is made when the
alert is raised and stored with it, so the recovery notice repeats it and a
later enrichment of the row never produces another page.
"""

from __future__ import annotations

import re
from typing import Any

from routes.db.alert_evidence import parse_detail

MAX_READINGS = 3
MAX_NAMED = 3
_MAX_VALUE = 60
_NAME_KEYS = ("name", "deviceName", "hostname", "serial", "deviceSerial")
# alert_data fields that say nothing a person can use.
_SKIP_WORDS = frozenset({"url", "mac", "id", "token", "secret", "key"})


def _is_skipped(key: str) -> bool:
    """Whether the field name ends in a word that says nothing a person can
    use. The last word of a camelCase or snake_case name is meant, so
    "networkId" and "api_key" are left out and "ssid" is kept."""
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).replace("_", " ").lower().split()
    return bool(words) and words[-1] in _SKIP_WORDS
# (field-name suffix, unit): the unit a reading carries when its name gives one.
# A bare "duration" is left out: Meraki does not say its unit for every alert type.
_UNITS = (
    ("ms", " ms"),
    ("seconds", " s"),
    ("secs", " s"),
    ("mbps", " Mbps"),
    ("kbps", " kbps"),
    ("dbm", " dBm"),
    ("pct", "%"),
    ("percent", "%"),
    ("bytes", " B"),
)


def _label(key: str) -> str:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).replace("_", " ").strip()
    return words[:1].upper() + words[1:].lower() if words else ""


def _unit(key: str) -> str:
    low = key.lower()
    for suffix, unit in _UNITS:
        if low.endswith(suffix):
            return unit
    return ""


def _affected(detail: dict) -> str:
    resources = [r for r in detail.get("resources") or [] if isinstance(r, dict)]
    names: list[str] = []
    for resource in resources:
        name = next((str(resource[k]) for k in _NAME_KEYS if resource.get(k)), "")
        if name and name not in names:
            names.append(name)
    count = detail.get("device_count")
    total = int(count) if isinstance(count, int) and not isinstance(count, bool) else len(names)
    if total < 2 and len(names) < 2:
        return ""  # the headline already names the one resource
    total = max(total, len(names))
    shown = ", ".join(names[:MAX_NAMED])
    more = f" (+{total - min(len(names), MAX_NAMED)} more)" if total > min(len(names), MAX_NAMED) else ""
    text = f"{total} devices"
    return f"{text}: {shown}{more}" if shown else text


def _readings(detail: dict) -> list[str]:
    data = detail.get("alert_data")
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for key, value in data.items():
        if key == "truncated" or _is_skipped(str(key)):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, str)) or value == "":
            continue
        text = str(value)
        if len(text) > _MAX_VALUE:
            continue
        unit = _unit(str(key)) if isinstance(value, (int, float)) else ""
        out.append(f"{_label(str(key))}: {text}{unit}")
        if len(out) == MAX_READINGS:
            break
    return out


def _since(row: dict, detail: dict) -> str:
    stamp = str(row.get("started_at") or "")
    if not stamp:
        stamp = next((str(v) for v in (detail.get("timestamps") or {}).values() if v), "")
    return f"{stamp[:16]} UTC" if stamp else ""


def observations(row: dict) -> str:
    """The labelled observations of a Meraki alert ``row`` (an event or a
    stored row), ``""`` when it has none."""
    try:
        detail = row.get("detail")
        detail = detail if isinstance(detail, dict) else parse_detail(row.get("detail_json"))
        parts: list[str] = []
        affected = _affected(detail)
        if affected:
            parts.append(f"Affected: {affected}")
        parts.extend(_readings(detail))
        since = _since(row, detail)
        if parts and since:
            parts.append(f"Since: {since}")
        return "; ".join(parts)
    except Exception:  # noqa: BLE001 - a notification never fails on its evidence
        return ""
