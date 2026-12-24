"""Wireless diagnostics for a Meraki MR link or power alert.

When a Meraki alert that explains a topology availability alert
(``incident_match``) is about an MR access point's wired link or power, the
alert detail adds what the access point's Ethernet port reports:

``GET /organizations/{organizationId}/wireless/devices/ethernet/statuses``
(``getOrganizationWirelessDevicesEthernetStatuses``; ``perPage`` 3..1000,
paginated, rows wrapped in ``{"items": [...], "meta": ...}``; scope
``wireless:telemetry:read``): per AP ``serial``, ``network.id``, ``power``
(``mode``, ``ac.isConnected``, ``poe.isConnected``), ``ports`` (``name``,
``poe.standard``, ``linkNegotiation.duplex`` / ``speed`` in Mbps) and
``aggregation``. One call per organization covers every AP (the route module
batches and caches it per source).

Other wireless conditions (state, clients, radios off, utilization) need no
call: they come from the last topology collection's ``wireless`` section.

A reading is **context**, never a cause, unless the Meraki alert itself is
about speed, duplex or negotiation: a 100 Mbps full-duplex port is shown with
its port name and the time it was observed, and says Meraki does not call it
the cause. Pure: no I/O.
"""

from __future__ import annotations

import re
from typing import Any

from netcontrol.integrations.meraki.radios import number

ETHERNET_PATH = "wireless/devices/ethernet/statuses"
PER_PAGE = 1000
# A port at or below this speed is a reduced link for an access point.
REDUCED_MBPS = 100

# Meraki text that makes an MR alert one about the wired link or power.
_LINK_POWER_RE = re.compile(
    r"\b(link|port|ethernet|duplex|negotiat\w*|speed|poe|power\w*|uplink|cable|lan|wired)\b", re.IGNORECASE
)
# Radio wording that contains a link or power word but is not about the wired link.
_RADIO_WORDS_RE = re.compile(
    r"\b((transmit|tx|radio|rf|signal|channel)\s+power\w*|power\s+(level|setting)s?|wireless\s+lan|wlan)\b", re.IGNORECASE
)
# Meraki text that says speed, duplex or negotiation is the problem.
_SPEED_RE = re.compile(r"\b(speed|duplex|negotiat\w*|mbps|half)\b", re.IGNORECASE)
_TEXT_FIELDS = ("alert_type", "title", "message", "condition")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _words(match: dict) -> str:
    return " ".join(_text(match.get(f)).replace("_", " ") for f in _TEXT_FIELDS)


def wants_ethernet(match: dict) -> bool:
    """Whether ``match`` (an evidence item of ``incident_match.explain``) is a
    link or power alert of a wireless device."""
    if _text(match.get("product_type")).lower() not in ("", "wireless"):
        return False
    return bool(_LINK_POWER_RE.search(_RADIO_WORDS_RE.sub(" ", _words(match))))


def meraki_blames_speed(match: dict) -> bool:
    """Whether the Meraki alert itself says speed, duplex or negotiation is
    the problem."""
    return bool(_SPEED_RE.search(_words(match)))


def parse_ethernet(rows: Any) -> dict[str, dict[str, Any]]:
    """``{SERIAL: {"power": {...}, "ports": [...]}}`` from the statuses rows;
    anything malformed is skipped."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not _text(row.get("serial")):
            continue
        power = _dict(row.get("power"))
        ports = []
        for port in _list(row.get("ports")):
            if not isinstance(port, dict):
                continue
            nego = _dict(port.get("linkNegotiation"))
            speed = number(nego.get("speed"))
            ports.append(
                {
                    "name": _text(port.get("name")),
                    "speed_mbps": int(speed) if speed is not None else None,
                    "duplex": _text(nego.get("duplex")).lower(),
                    "poe_standard": _text(_dict(port.get("poe")).get("standard")),
                }
            )
        ac, poe = _dict(power.get("ac")), _dict(power.get("poe"))
        out[_text(row["serial"]).upper()] = {
            "power": {
                "mode": _text(power.get("mode")),
                "ac_connected": _bool(ac.get("isConnected")),
                "poe_connected": _bool(poe.get("isConnected")),
            },
            "ports": ports,
        }
    return out


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _speed_text(port: dict) -> str:
    speed = port.get("speed_mbps")
    duplex = port.get("duplex")
    if speed is None and not duplex:
        return "no link negotiation reported"
    return " ".join(
        p for p in (f"{speed} Mbps" if speed is not None else "", f"{duplex} duplex" if duplex else "") if p
    )


def power_text(power: dict) -> str:
    """The power source of an AP as a sentence part, ``""`` when not reported:
    ``Power: PoE (PoE connected, AC not connected)``."""
    mode = _text(power.get("mode"))
    parts = [
        f"{label} {'connected' if power[key] else 'not connected'}"
        for key, label in (("poe_connected", "PoE"), ("ac_connected", "AC"))
        if isinstance(power.get(key), bool)
    ]
    if not mode and not parts:
        return ""
    return f"Power: {mode.upper() if mode else 'source not reported'}" + (f" ({', '.join(parts)})" if parts else "")


def ethernet_diagnosis(match: dict, entry: dict[str, Any], observed_at: str, *, stale: bool) -> dict[str, Any]:
    """The Ethernet reading of one AP (``parse_ethernet`` entry) for the
    Meraki alert ``match``, observed at ``observed_at``. Each port says
    whether it is a reduced link; ``cause`` is true only when Meraki's own
    alert is about speed, duplex or negotiation, otherwise the reading is
    ``context``."""
    blamed = meraki_blames_speed(match)
    ports = []
    for port in entry.get("ports") or []:
        reduced = port.get("speed_mbps") is not None and port["speed_mbps"] <= REDUCED_MBPS
        ports.append({**port, "reduced": reduced, "text": f"{port.get('name') or 'Port'}: {_speed_text(port)}"})
    power = entry.get("power") or {}
    reduced_ports = [p for p in ports if p["reduced"]]
    if reduced_ports:
        text = "; ".join(p["text"] for p in reduced_ports)
        text += (
            ". Meraki reports this link speed as a cause."
            if blamed
            else ". Context only: Meraki does not say this speed caused the problem."
        )
    else:
        text = "; ".join(p["text"] for p in ports) or "No Ethernet port reported."
    return {
        "observed_at": observed_at,
        "stale": stale,
        "ports": ports,
        "power": power,
        "power_text": power_text(power),
        "reduced": bool(reduced_ports),
        "role": "cause" if reduced_ports and blamed else "context",
        "text": text,
    }


def telemetry_for(ap: dict | None, observed_at: str) -> dict[str, Any] | None:
    """What the last collection knew of an AP (a snapshot ``wireless``
    item): state, clients, and the bands that are off or busy."""
    if not isinstance(ap, dict):
        return None
    bands = [
        {"label": b.get("label") or b.get("band"), "enabled": b.get("enabled"), "utilization": b.get("utilization")}
        for b in ap.get("bands") or []
        if isinstance(b, dict)
    ]
    return {
        "observed_at": observed_at,
        "status": _text(ap.get("status")),
        "clients": ap.get("clients"),
        "bands": bands,
        "radios_off": [str(b["label"]) for b in bands if b["enabled"] is False],
    }
