"""Switch diagnostics for a Meraki MS (Dashboard-managed switch) alert.

When a Meraki alert that explains a topology availability alert
(``incident_match``) is about a switch port, the alert detail adds what the
last collection knew of **that port** and only the readings that bear on the
alert. Nothing is called live: the readings come from the node's "Switch
ports" table of the cached topology snapshot, which holds the port settings
(``GET /networks/{networkId}/switch/ports`` per organization: ``enabled``,
``poeEnabled``, ``linkNegotiation``) and, when the source collects port
statuses (``GET /devices/{serial}/switch/ports/statuses``: ``status``,
``speed``, ``duplex``, ``errors``, ``clientCount``), the live status.

The port comes from the Meraki alert's own data (``portNum``, ``portId``
or ``ports`` in its alert data, scope or resources) or, failing that, from a
"port 12" in its text. Without a port nothing port-specific is shown: a
switch's other ports are never listed as evidence. Which readings are shown
follows the alert:

  - errors (CRC, FCS, discards, collisions): the port's ``errors``;
  - link (port up/down, disconnect, flap): enabled and link status;
  - negotiation (speed, duplex): speed, duplex and the configured negotiation;
  - PoE or power: whether PoE is enabled on the port.

Pure: no I/O.
"""

from __future__ import annotations

import re
from typing import Any

SECTION_TITLE = "Switch ports"
_TEXT_FIELDS = ("alert_type", "title", "message", "condition")
_PORT_KEYS = ("portNum", "portId", "port_id", "portNumber", "ports")
# A bare ``port`` key is not read: it is as likely a TCP/UDP port of the traffic.
_DETAIL_PARTS = ("alert_data", "scope", "resources", "extra")
_PORT_TEXT_RE = re.compile(r"\bport\s*(?:#|number|id|:)?\s*(\d+(?:[/_]\d+)*)\b", re.IGNORECASE)
# A module port id such as ``1_MA-MOD-4X10G_1`` named without the word "port".
_MODULE_PORT_RE = re.compile(r"(?<![\w-])(\d+_[A-Za-z]{2}-[A-Za-z]+-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*_\d+)(?![\w-])")
_MAX_DEPTH = 4

# Meraki text that makes an alert about one kind of port reading.
KINDS: dict[str, re.Pattern[str]] = {
    "errors": re.compile(r"\b(crc\w*|fcs|errors?|discard\w*|collision\w*|runts?|giants?|align\w*)\b", re.I),
    "negotiation": re.compile(r"\b(speed|duplex|negotiat\w*|mbps|half|mismatch\w*)\b", re.I),
    "poe": re.compile(r"\b(poe|power\w*)\b", re.I),
    "link": re.compile(r"\b(link|down|up|disconnect\w*|flap\w*|status|port|cable|connect\w*|unreachable)\b", re.I),
}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _words(match: dict) -> str:
    return " ".join(_text(match.get(f)).replace("_", " ") for f in _TEXT_FIELDS)


def kinds_of(match: dict) -> list[str]:
    """The kinds of reading the Meraki alert is about, in ``KINDS`` order.
    ``link`` is the fallback for any other port alert."""
    words = _words(match)
    found = [k for k in ("errors", "negotiation", "poe") if KINDS[k].search(words)]
    if not found and KINDS["link"].search(words):
        found.append("link")
    return found


def wants_ports(match: dict) -> bool:
    """Whether ``match`` (an evidence item of ``incident_match.explain``) is
    about a switch port: it names one, or its text says port."""
    return bool(port_of(match) or re.search(r"\bports?\b", _words(match), re.IGNORECASE))


def _port_in(value: Any, depth: int = 0, scalars: bool = False) -> str:
    """The first port id found under a port key of ``value``. ``scalars`` is
    true only for the list that is the value of a port key: its plain numbers
    and texts are port ids."""
    if depth > _MAX_DEPTH:
        return ""
    if isinstance(value, dict):
        for key in _PORT_KEYS:
            got = value.get(key)
            if isinstance(got, bool):
                continue
            if isinstance(got, int | float) and not isinstance(got, bool):
                return str(int(got))
            if isinstance(got, str) and got.strip():
                return got.strip()
            if isinstance(got, dict | list):
                inner = _port_in(got, depth + 1, scalars=isinstance(got, list))
                if inner:
                    return inner
        for key, got in value.items():
            if key in _PORT_KEYS or not isinstance(got, dict | list):
                continue
            inner = _port_in(got, depth + 1)
            if inner:
                return inner
    elif isinstance(value, list):
        for item in value[:10]:
            if scalars and isinstance(item, int | float) and not isinstance(item, bool):
                return str(int(item))
            if scalars and isinstance(item, str) and item.strip():
                return item.strip()
            inner = _port_in(item, depth + 1)
            if inner:
                return inner
    return ""


def port_of(match: dict) -> str:
    """The port id the Meraki alert is about, ``""`` when it names none."""
    raw = match.get("detail")
    detail = raw if isinstance(raw, dict) else {}
    for part in _DETAIL_PARTS:
        found = _port_in(detail.get(part))
        if found:
            return found
    for field in ("title", "message", "condition"):
        hit = _PORT_TEXT_RE.search(_text(match.get(field)))
        if hit:
            return hit.group(1)
    for field in ("title", "message", "condition"):
        hit = _MODULE_PORT_RE.search(_text(match.get(field)))
        if hit:
            return hit.group(1)
    return ""


_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_PORT_DOWN_RE = re.compile(r"\b(down|disconnect\w*|unplug\w*|link lost|no link|lost link)\b", re.IGNORECASE)
# Another problem than an end device leaving the port.
_OTHER_PROBLEM_RE = re.compile(
    r"\b(poe|power\w*|psu|wan|uplinks?|cellular|vpn|errors?|crc|fcs|speed|duplex|stack\w*|loops?|stp|"
    r"aggregat\w*|lacp|flap\w*|switch down|device down|unreachable|offline)\b",
    re.IGNORECASE,
)
_SWITCH_MODEL_RE = re.compile(r"(?:MS|C9)\d", re.IGNORECASE)
# "port 3 and 5", "port 3-5": more ports than the text names one by one.
_PORT_LIST_TEXT_RE = re.compile(r"\bport\s*\d+\s*(?:,|-|&|and\b|to\b|through\b)\s*(?:port\s*)?\d", re.IGNORECASE)


def is_port_down(row: dict) -> bool:
    """Whether a Meraki alert says only that a switch port lost its link."""
    product = _text(row.get("product_type")).lower()
    if product and "switch" not in product:
        return False
    if not product and not _SWITCH_MODEL_RE.match(_text(row.get("device_model"))):
        return False
    words = " ".join(
        _CAMEL_RE.sub(" ", _text(row.get(f))).replace("_", " ") for f in ("alert_type", "title", "condition")
    )
    return (
        re.search(r"\bports?\b", words, re.IGNORECASE) is not None
        and _PORT_DOWN_RE.search(words) is not None
        and _OTHER_PROBLEM_RE.search(words) is None
    )


def _all_ports_in(value: Any, depth: int = 0, scalars: bool = False) -> set[str]:
    """Every port id under a port key of ``value`` (see ``_port_in``)."""
    if depth > _MAX_DEPTH:
        return set()
    if isinstance(value, dict):
        found: set[str] = set()
        for key, got in value.items():
            named = key in _PORT_KEYS
            if isinstance(got, dict | list):
                found |= _all_ports_in(got, depth + 1, scalars=named and isinstance(got, list))
            elif named:
                found |= _all_ports_in([got], depth, scalars=True)
        return found
    if isinstance(value, list):
        found = set()
        for item in value:
            if isinstance(item, dict | list):
                found |= _all_ports_in(item, depth + 1)
            elif scalars and not isinstance(item, bool) and _text(item):
                found.add(str(int(item)) if isinstance(item, float) else _text(item))
        return found
    return set()


def ports_of(row: dict) -> set[str]:
    """Every port id a Meraki alert names, in its data and its text; empty
    when it names none, or a list of them its text only sums up."""
    raw = row.get("detail")
    detail = raw if isinstance(raw, dict) else {}
    found: set[str] = set()
    for part in _DETAIL_PARTS:
        found |= _all_ports_in(detail.get(part))
    if found:
        return found
    texts = [_text(row.get(field)) for field in ("title", "message", "condition")]
    if any(_PORT_LIST_TEXT_RE.search(text) for text in texts):
        return set()
    return {hit for text in texts for pattern in (_PORT_TEXT_RE, _MODULE_PORT_RE) for hit in pattern.findall(text)}


def parse_ports(node: Any) -> dict[str, Any] | None:
    """``{"ports": {port id: {column: value}}, "live": bool}`` from a snapshot
    node's "Switch ports" table; ``None`` when it has none. ``live`` is true
    when the table carries the live status columns."""
    for section in (node.get("sections") if isinstance(node, dict) else None) or []:
        if not isinstance(section, dict) or section.get("title") != SECTION_TITLE:
            continue
        columns = [str(c) for c in section.get("columns") or []]
        ports: dict[str, dict[str, str]] = {}
        for row in section.get("rows") or []:
            if isinstance(row, list) and row:
                cells = {col: _text(row[i]) for i, col in enumerate(columns) if i < len(row)}
                if cells.get("Port"):
                    ports[cells["Port"]] = cells
        return {"ports": ports, "live": "Link" in columns}
    return None


def _reading(label: str, value: str, empty: str = "not reported") -> dict[str, str]:
    return {"label": label, "value": value or empty}


def _readings(kind: str, row: dict[str, str], live: bool) -> list[dict[str, str]]:
    if kind == "errors":
        return [_reading("Errors", row.get("Errors", ""), "none listed")] if live else []
    if kind == "negotiation":
        out = [_reading("Speed", row.get("Speed", "")), _reading("Duplex", row.get("Duplex", ""))] if live else []
        return [*out, _reading("Negotiation setting", row.get("Negotiation", ""))]
    if kind == "poe":
        return [_reading("PoE enabled", row.get("PoE", ""))]
    return [_reading("Port enabled", row.get("Enabled", ""))] + (
        [_reading("Link", row.get("Link", ""))] if live else []
    )


def diagnosis(match: dict, table: dict[str, Any] | None, observed_at: str) -> dict[str, Any]:
    """The reading of the port ``match`` is about, from ``parse_ports``
    output of the switch and the collection time ``observed_at``. ``status``
    is ``ok``, ``no_port`` (the alert names no port), ``no_table`` (the
    collection holds no port table for the switch) or ``missing`` (the port
    is not in it); only ``ok`` carries readings."""
    port = port_of(match)
    out: dict[str, Any] = {"port": port, "observed_at": observed_at, "kinds": kinds_of(match), "readings": []}
    if not port:
        return {**out, "status": "no_port", "text": "Meraki does not say which port this alert is about."}
    if table is None:
        return {**out, "status": "no_table", "text": f"The last collection holds no port table for port {port}."}
    row = table["ports"].get(port)
    if row is None:
        return {**out, "status": "missing", "text": f"Port {port} is not in the last collection's port table."}
    readings: list[dict[str, str]] = []
    for kind in out["kinds"]:
        readings += _readings(kind, row, table["live"])
    name = row.get("Name", "")
    out |= {"status": "ok", "port_name": name, "live": table["live"], "readings": readings}
    shown = "; ".join(f"{r['label']}: {r['value']}" for r in readings)
    note = "" if table["live"] else " Live port status is not collected for this source."
    out["text"] = f"Port {port}{f' ({name})' if name else ''}: {shown or 'nothing to show'}.{note}"
    return out
