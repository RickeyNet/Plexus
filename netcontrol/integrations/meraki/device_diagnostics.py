"""Diagnostics for a Meraki alert about a device family with no own reading.

The alert detail already adds family readings for access points, switches,
appliances, cellular gateways and sensors. This module covers the rest: an
MV camera, a Systems Manager device and a product type Meraki reports that
Plexus does not know yet (the generic fallback).

Nothing is called live. The values are only what the stored Meraki alert
carries: the device row (name, model, LAN address), the alert's own data
(a webhook's ``alertData`` or an assurance alert's extra fields) and its
times. Meraki documents no per-camera status or health call that explains an
alert, so what Dashboard shows beyond this has no API equivalent (see
``docs/meraki-alerts.md``). Rules:

  - a value the alert does not carry reads as not reported, never zero;
  - only short plain values are shown: no link (a snapshot link is a
    credential), no nested object, no list, at most :data:`MAX_READINGS`;
  - the family is named as Meraki reports it; an unknown type is never
    treated as a camera or any other family.

Pure: no I/O.
"""

from __future__ import annotations

import re
from typing import Any

from netcontrol.integrations.meraki.incident_match import product_family

MAX_READINGS = 8
_MAX_VALUE = 120
_MAX_DEPTH = 2
# Families with their own diagnostics module.
HANDLED_FAMILIES = frozenset({"appliance", "switch", "wireless", "sensor", "cellularGateway"})
_FAMILY_NAMES = {"camera": "camera", "systemsManager": "Systems Manager device"}
# Device row fields worth showing, in order: (key, label).
# (keys a device row may use, label): an assurance row stores model/mac/lanIp/
# firmware, a webhook row deviceModel/deviceMac.
_DEVICE_FIELDS = (
    (("model", "deviceModel"), "Model"),
    (("lanIp",), "LAN address"),
    (("mac", "deviceMac"), "MAC address"),
    (("firmware",), "Firmware"),
)
# Alert-data keys shown first, then the rest in stored order.
_PRIORITY = ("zone", "zoneName", "motion", "type", "reason", "status", "state", "message")
_SECRET_RE = re.compile(r"secret|token|password|passphrase|key|credential|signature|cookie", re.IGNORECASE)
# A link anywhere in the value (a snapshot link inside a message is a credential).
_LINK_RE = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_SKIP_KEYS = frozenset({"serial", "name", "deviceSerial", "deviceName", "networkId", "networkName", "organizationId"})


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def wants_device(match: dict, entity: dict) -> bool:
    """Whether ``match`` is about a family with no module of its own: a
    camera, Systems Manager, or a type Meraki reports that is not known."""
    family = product_family(match.get("product_type"), match.get("device_model"), entity.get("model"))
    return family not in HANDLED_FAMILIES


def family_of(match: dict, entity: dict) -> str:
    """``camera``, ``systemsManager`` or ``other`` (not known)."""
    family = product_family(match.get("product_type"), match.get("device_model"), entity.get("model"))
    return family if family in _FAMILY_NAMES else "other"


def _shown(value: Any) -> str:
    """A short plain value, or ``""`` for anything not worth showing."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return f"{value:g}"
    text = _text(value) if isinstance(value, str) else ""
    if not text or _LINK_RE.search(text):
        return ""
    return text if len(text) <= _MAX_VALUE else text[: _MAX_VALUE - 1] + "…"


def _label(key: str) -> str:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", key).strip().lower()
    return words[:1].upper() + words[1:]


def _flatten(data: Any, prefix: str = "", depth: int = 0) -> list[tuple[str, str]]:
    """``(label, value)`` of the plain values under a dict, nested keys
    joined into the label; secret-looking keys, links, lists and anything
    deeper than :data:`_MAX_DEPTH` are left out."""
    found: list[tuple[str, str]] = []
    for key, value in _dict(data).items():
        key = _text(key)
        if not key or _SECRET_RE.search(key) or (depth == 0 and key in _SKIP_KEYS):
            continue
        name = f"{prefix} {_label(key).lower()}".strip() if prefix else _label(key)
        if isinstance(value, dict):
            if depth < _MAX_DEPTH:
                found.extend(_flatten(value, name, depth + 1))
            continue
        shown = _shown(value)
        if shown:
            found.append((name[:1].upper() + name[1:], shown))
    return found


def _resource(match: dict, serial: str) -> dict:
    """The device row of the alert's own resources for ``serial``."""
    for row in _dict(match.get("detail")).get("resources") or []:
        row = _dict(row)
        if (_text(row.get("serial")) or _text(row.get("deviceSerial"))).upper() == serial.upper():
            return row
    return {}


def diagnosis(match: dict, serial: str, family: str) -> dict[str, Any]:
    """What the Meraki alert ``match`` carries about a camera, a Systems
    Manager device or an unknown type. ``status`` is ``ok`` (the alert's own data carries
    at least one reading) or ``no_detail``."""
    detail = _dict(match.get("detail"))
    device = _resource(match, serial)
    readings: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(label: str, value: str) -> None:
        if value and label.lower() not in seen and len(readings) < MAX_READINGS:
            seen.add(label.lower())
            readings.append({"label": label, "value": value})

    for keys, label in _DEVICE_FIELDS:
        value = next((v for v in (_shown(device.get(k)) for k in keys) if v), "")
        add(label, value or _shown(match.get(f"device_{keys[0]}")))
    pairs = _flatten(detail.get("alert_data")) + _flatten(_dict(detail.get("extra")))
    pairs.sort(key=lambda p: next((i for i, k in enumerate(_PRIORITY) if _label(k) == p[0]), len(_PRIORITY)))
    before = len(readings)
    for label, value in pairs:
        add(label, value)
    carried = len(readings) - before
    if family == "other":
        add("Product type", _shown(match.get("product_type")))

    name = _text(match.get("device_name"))
    who = f"{name} ({serial})" if name else serial
    kind = _FAMILY_NAMES.get(family, "device")
    if family == "other" and _text(match.get("product_type")):
        kind = f"device of type {_text(match.get('product_type'))}"
    if not carried:
        text = (
            f"{who}: Meraki's alert for this {kind} carries nothing about what happened, and Meraki's API has no "
            "status call that explains it. See Dashboard for more."
        )
        return {"serial": serial, "family": family, "status": "no_detail", "readings": readings, "text": text}
    listed = "; ".join(f"{r['label']} {r['value']}" for r in readings)
    return {
        "serial": serial,
        "family": family,
        "status": "ok",
        "readings": readings,
        "text": f"{who} ({kind}): {listed}. Only what Meraki's alert carries; Dashboard may show more.",
    }
