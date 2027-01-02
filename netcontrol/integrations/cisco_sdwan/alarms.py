"""Manager alarm revisions and their source-local device or site associations."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from uuid import UUID

from netcontrol.integrations.traffic import store_time

from .client import CiscoSdwanApiError
from .source import PROVIDER

# Only reachability rules stand for the tracker's outage. A certificate or
# resource alarm on the same router still needs its own notification.
_OUTAGES = {
    "device": {
        "device-down", "device-unreachable", "device-connectivity", "vedge-connectivity",
        "vedge-down", "vedge-unreachable", "wan-edge-down", "wan-edge-unreachable",
        "vsmart-connectivity", "vbond-connectivity", "vmanage-connectivity", "controller-down",
    },
    "site": {"site-down", "site-connectivity", "site-unreachable", "site-bfd-connectivity"},
}


def _flag(value: object) -> bool | None:
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    return None


def _ms(value: object) -> int:
    text = str(value)
    return int(text) if re.fullmatch(r"[1-9][0-9]{12}", text) else 0


def _text(value: object, size: int) -> str:
    if not isinstance(value, str) or not value.isprintable():
        return ""
    return value.strip()[:size]


def _device_ips(devices: object) -> tuple[str, ...] | None:
    """Keep every distinct system IP. Never silently drop a malformed member."""
    if isinstance(devices, str):
        try:
            devices = json.loads(devices)
        except (ValueError, RecursionError):
            return None
    if not isinstance(devices, list) or len(devices) > 10_000:
        return None
    ips = set()
    for device in devices:
        if not isinstance(device, dict) or not (ip := _text(device.get("system-ip"), 64)):
            return None
        ips.add(ip)
    return tuple(sorted(ips))


def project(item: dict) -> dict:
    """Keep only bounded alarm fields. Never retain a raw page or device list."""
    try:
        uid = str(UUID(str(item["uuid"])))
    except (KeyError, ValueError):
        raise CiscoSdwanApiError("Invalid Manager alarm identifier") from None
    site = item.get("site_id", "")
    return {
        "uuid": uid, "entry": _ms(item.get("entry_time")), "update": _ms(item.get("update_time", item.get("entry_time"))),
        "clear": 0 if item.get("cleared_time") in (None, "", 0, "0") else _ms(item["cleared_time"]) or -1,
        "active": _flag(item.get("active")), "suppressed": _flag(item.get("suppressed", False)),
        "acknowledged": _flag(item.get("acknowledged", False)),
        "severity": _text(item.get("severity"), 64), "rule": _text(item.get("rulename"), 160),
        "message": _text(item.get("message"), 800), "ips": _device_ips(item.get("devices", [])),
        "site": str(site).strip() if type(site) in (int, str) else None,
    }


def ownership_windows(tracked: dict) -> list:
    """Exclusive IP ownership intervals, including the latest collection period."""
    history = tracked["meta"]["sdwan_quality"]
    windows = list(history.get("previous_ip_windows", []))
    after = max(tracked["first_seen"], history.get("after", ""))
    until = tracked["last_seen"] if tracked.get("missing") or history.get("paused") else ""
    if not until or after < until:
        windows.append((after, until))
    return windows


def _subject(row: dict, devices: dict, rule: str, started: str) -> dict:
    site, ips = row["site"], row["ips"]
    if ips is None or site is None or (site and not re.fullmatch(r"[0-9]{1,10}", site)):
        return {}
    if site and rule in _OUTAGES["site"]:
        # A site outage may name every WAN edge. All listed devices must
        # agree with the explicit site; never pick a host from the list.
        if any(devices.get(ip, {}).get("site") != site for ip in ips):
            return {}
    elif ips:
        if len(ips) != 1:
            return {}
        device = devices.get(ips[0])
        if not device or (site and site != device["site"]):
            return {}
        if not any(
            after < started and (not until or started < until)
            for after, until in device.get("ownership_windows", ())
        ):
            return {}
        site = device["site"]
        if rule not in _OUTAGES["site"]:
            return {
                "entity_type": "device", "entity_id": device["id"], "entity_name": device["name"],
                "site": f"Site {site}" if site else "",
            }
    if site:
        return {"entity_type": "site", "entity_id": site, "entity_name": f"Site {site}", "site": f"Site {site}"}
    return {}


def event(row: dict, org: dict, devices: dict, now_ms: int) -> dict | None:
    """A clear is a dated revision of this UUID, never an inference from absence."""
    entry, update, clear = row["entry"], row["update"], row["clear"]
    active = row["active"]
    if (None in (active, row["suppressed"], row["acknowledged"]) or not entry or update < entry
            or clear < 0 or (clear and (active or clear <= entry)) or max(update, clear) > now_ms):
        return None
    revision = max(update, clear)
    key = f"{PROVIDER}:{org['id']}:{row['uuid']}"
    if not active and revision <= entry:
        return None
    started = store_time(datetime.fromtimestamp(entry / 1000, UTC))
    rule = re.sub(r"[\s_-]+", "-", row["rule"].lower())
    subject = _subject(row, devices, rule, started)
    severity = row["severity"].lower()
    return {
        "key": key, "state": "open" if active else "resolved", "org_ref": org["id"], "org_name": org["name"], **subject,
        "tracker_scope": "entity" if rule in _OUTAGES.get(subject.get("entity_type", ""), set()) else "",
        "condition": rule or "alarm", "event_type": "Alarm", "event_sub_type": row["severity"],
        "title": row["rule"] or "Manager alarm",
        # Free text can name unrelated devices. Only source-wide entries
        # are visible exclusively to unrestricted readers.
        "message": "" if subject else row["message"],
        "severity": "critical" if severity == "critical" else (
            "warning" if severity in ("major", "medium", "minor") else "info"
        ),
        "started_at": started, "clear_ms": 0 if active else clear or update,
        "resolved_at": "" if active else store_time(datetime.fromtimestamp((clear or update) / 1000, UTC)),
        "vendor_event_id": row["uuid"], "revision_ms": revision, "vendor_suppressed": row["suppressed"],
        "detail": {"revision_ms": revision, "acknowledged": row["acknowledged"],
                   "suppressed": row["suppressed"], "severity": row["severity"]},
    }
