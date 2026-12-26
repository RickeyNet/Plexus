"""The full incident detail of one Meraki alert, for the Monitoring alert page.

``project`` turns a matched row (``incident_match._evidence``: the row's
columns plus its parsed ``detail``) into what a person needs to understand the
incident: where it was reported (source, organization, how Plexus heard of
it), when (started, resolved, first and last seen, the times Meraki sent),
every affected resource, the readings Meraki sent and a validated Dashboard
link.

Object scope: ``visible`` says whether the caller may see a resource
(``None``: all). A resource the caller cannot see is counted (``hidden``) and
never named; when one is hidden the free-form ``alert_data``, ``extra`` and
``scope`` evidence is withheld too, since it can name any device. ``scoped_detail``
is the row's ``detail`` with the same rules, so the raw evidence never reaches
a caller around the projection.

Pure and total: an old row (no ``detail``, a size marker where the resources
should be, no URL, no times) gives a smaller incident and never raises.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from routes.db.alert_evidence import MARKER_KEYS

from netcontrol.integrations.meraki.client import meraki_domain_for
from netcontrol.integrations.meraki.notice import _is_skipped, _label, _unit

MAX_READINGS = 12
MAX_RESOURCES = 25
_MAX_URL = 500
_MAX_VALUE = 120
_NAME_KEYS = ("name", "deviceName", "hostname")
_SERIAL_KEYS = ("serial", "deviceSerial")
_MODEL_KEYS = ("model", "deviceModel")
_TYPE_KEYS = ("productType", "deviceType", "type")
_TIME_KEYS = ("started_at", "resolved_at", "first_seen", "last_seen")
# Withheld whenever a resource is hidden: free-form, so it can name any device.
_FREE_FORM = ("alert_data", "extra", "scope")

Visible = Callable[[dict], bool]


def _text(value: Any) -> str:
    return "" if value is None or isinstance(value, (dict, list, tuple)) else str(value).strip()


def _first(item: dict, keys: tuple[str, ...]) -> str:
    return next((t for k in keys if (t := _text(item.get(k)))), "")


def dashboard_url(value: Any) -> str:
    """``value`` when it is a link to the Meraki Dashboard (https, a host
    under a Meraki domain, no credentials, no whitespace or control
    characters), else ``""``: a stored or webhook URL is never trusted."""
    url = _text(value)
    if not url or len(url) > _MAX_URL or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return ""
    return url if host and meraki_domain_for(f"https://{host}") else ""


def _resources(detail: dict) -> tuple[list[dict], int]:
    """The listed resources (normalised, at most ``MAX_RESOURCES``) and the
    number Meraki says were cut from the list."""
    raw = detail.get("resources")
    listed: list[dict] = []
    cut = 0
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str) and item.strip():
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        if set(item) <= MARKER_KEYS:
            cut += int(item["truncated_items"]) if isinstance(item.get("truncated_items"), int) else 0
            continue
        resource = {
            "name": _first(item, _NAME_KEYS),
            "serial": _first(item, _SERIAL_KEYS),
            "model": _first(item, _MODEL_KEYS),
            "type": _first(item, _TYPE_KEYS),
            "url": dashboard_url(item.get("url")),
        }
        if resource["name"] or resource["serial"]:
            listed.append(resource)
    return listed[:MAX_RESOURCES], cut + max(0, len(listed) - MAX_RESOURCES)


def listed_devices(detail: Any) -> tuple[int, dict[str, str]]:
    """How many devices an alert is about, and the name of each one listed
    with a serial, by serial."""
    detail = detail if isinstance(detail, dict) else {}
    listed, cut = _resources(detail)
    return _count(detail, len(listed), cut), {r["serial"]: r["name"] for r in listed if r["serial"]}


def _count(detail: dict, listed: int, cut: int) -> int:
    declared = detail.get("device_count")
    declared = declared if isinstance(declared, int) and not isinstance(declared, bool) else 0
    return max(declared, listed + cut)


def _readings(detail: dict) -> list[dict[str, str]]:
    data = detail.get("alert_data")
    out: list[dict[str, str]] = []
    for key, value in data.items() if isinstance(data, dict) else []:
        if key == "truncated" or _is_skipped(str(key)):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, str)) or value == "":
            continue
        text = str(value)
        if len(text) > _MAX_VALUE:
            continue
        unit = _unit(str(key)) if isinstance(value, (int, float)) else ""
        out.append({"label": _label(str(key)), "value": f"{text}{unit}"})
        if len(out) == MAX_READINGS:
            break
    return out


def _sent(detail: dict) -> list[dict[str, str]]:
    stamps = detail.get("timestamps")
    return [
        {"label": _label(str(k)), "value": _text(v)}
        for k, v in (stamps.items() if isinstance(stamps, dict) else [])
        if _text(v)
    ]


def _split(detail: dict, visible: Visible | None) -> tuple[list[dict], int, int, int]:
    """(visible resources, hidden, not listed, total)."""
    listed, cut = _resources(detail)
    shown = [r for r in listed if visible is None or visible(r)]
    return shown, len(listed) - len(shown), cut, _count(detail, len(listed), cut)


def project(item: dict, visible: Visible | None = None) -> dict[str, Any]:
    """The incident detail of matched row ``item`` (see the module doc)."""
    raw = item.get("detail")
    detail: dict[str, Any] = raw if isinstance(raw, dict) else {}
    shown, hidden, cut, total = _split(detail, visible)
    withheld = hidden > 0
    return {
        "source": {
            "provider": "meraki",
            "organization": _text(item.get("org_name")),
            "via": [str(v) for v in item.get("seen_via") or []],
            "alert_type": _text(item.get("alert_type")),
            "category": _text(item.get("category")),
        },
        "times": {
            **{k: _text(item.get(k)) for k in _TIME_KEYS},
            "sent": _sent(detail),
        },
        "resources": shown,
        "resource_count": total,
        "hidden_resources": hidden,
        "unlisted_resources": cut,
        "readings": [] if withheld else _readings(detail),
        "dashboard_url": dashboard_url(detail.get("url")),
    }


def scoped_detail(detail: Any, visible: Visible | None = None) -> dict[str, Any]:
    """``detail`` as the caller may read it: the resources it can see, the
    validated link, and no free-form evidence while a resource is hidden."""
    base = detail if isinstance(detail, dict) else {}
    shown, hidden, _cut, _total = _split(base, visible)
    out = {k: v for k, v in base.items() if k not in ("resources", "url")}
    if hidden:
        for key in _FREE_FORM:
            out.pop(key, None)
    if shown:
        out["resources"] = shown
    if url := dashboard_url(base.get("url")):
        out["url"] = url
    return out
