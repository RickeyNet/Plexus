"""Which Meraki alerts explain a topology availability alert.

The availability tracker (``netcontrol.routes.topology_availability``) raises
a generic alert when a Meraki entity turns ``degraded`` or ``down`` ("Device
AP-1 at Branch is degraded (was up)"). Meraki itself usually says why, in an
open assurance alert or a webhook (``meraki_alerts`` rows,
``netcontrol.integrations.meraki.alerts``). :func:`explain` picks the rows
that are about the same resource while the availability alert was open, so
the alert can carry Meraki's own description and evidence.

A row matches by source (the caller reads one organization's rows: the
entity's ``org_ref``), resource identity and time:

  - ``resource``: the row is about the entity itself: a device's serial, or
    a site's network (a network-wide row);
  - ``scope``: a multi-device row (an assurance alert scoped to several
    devices, kept in ``detail["resources"]``) lists the device;
  - ``endpoint``: a link, uplink or tunnel whose end device the row is about
    or lists;
  - ``network``: a network-wide row of the device's network, of the
    device's product family (or of none);
  - ``member``: for a site, a row about one of its devices.

In time, a row matches when it began before the window ended and was still
open at its start (or resolved at most :data:`GRACE` before it). A row
Plexus first saw after the window started is ``late``: evidence that came
after the alert. Several rows at the best level make the explanation
``ambiguous``: all are listed and none is called the cause. Works for every
product family (appliance, switch, wireless, camera, cellular gateway,
sensor): identity is the serial or network, the family only narrows the
network-wide rows. Pure: no I/O.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.integrations.meraki.normalize import _device_kind
from netcontrol.integrations.meraki.notice import observations

__all__ = ["GRACE", "MATCH_LEVELS", "MAX_MATCHES", "explain", "parse_when", "product_family", "summary_text"]

# Best first.
MATCH_LEVELS = ("resource", "scope", "endpoint", "network", "member")
# A row resolved this long before the window started still explains it
# (Meraki may close its alert just before the collection that saw the state).
GRACE = timedelta(minutes=15)
MAX_MATCHES = 10
# Text limits of the one-line summary added to an alert message.
_MAX_DESCRIPTION = 160
_MAX_LISTED = 3
_FAMILIES = {
    family.lower(): family
    for family in ("appliance", "switch", "wireless", "camera", "cellularGateway", "sensor", "systemsManager")
}
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "informational": 2, "info": 2}
# Evidence fields copied from a matched row.
_ROW_FIELDS = (
    "alert_key",
    "title",
    "message",
    "condition",
    "alert_type",
    "category",
    "severity",
    "status",
    "started_at",
    "resolved_at",
    "first_seen",
    "last_seen",
    "device_serial",
    "device_name",
    "device_model",
    "product_type",
    "network_id",
    "network_name",
    "host_id",
    "org_name",
)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def parse_when(value: Any) -> datetime | None:
    """A stored time (``YYYY-MM-DD HH:MM:SS``, ISO 8601 with ``T``, ``Z``,
    an offset or fractions, or a ``datetime``) as an aware UTC datetime;
    ``None`` for anything else."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def product_family(*values: Any) -> str:
    """The Meraki product family (``appliance``, ``switch``, ``wireless``,
    ``camera``, ``cellularGateway``, ``sensor``, ``systemsManager``) the
    first telling value names: a product type in any letter case, or a
    model (``MR46`` is ``wireless``). ``""`` when none tells."""
    for value in values:
        text = _text(value)
        if not text:
            continue
        family = _FAMILIES.get(text.lower().replace("_", "").replace(" ", ""))
        if family:
            return family
        kind = _device_kind({"model": text})
        if kind != "other":
            return kind
    return ""


def _serial(node_id: Any) -> str:
    text = _text(node_id)
    return text[2:].upper() if text.startswith("d:") and len(text) > 2 else ""


def _identity(entity: dict) -> dict[str, Any]:
    entity_type = _text(entity.get("entity_type"))
    meta = _dict(entity.get("meta"))
    own: set[str] = set()
    ends: set[str] = set()
    network_id = network_name = ""
    if entity_type == "device":
        own = {s for s in (_serial(entity.get("entity_id")), _text(meta.get("serial")).upper()) if s}
        network_name = _text(entity.get("site"))
    elif entity_type == "site":
        network_id = _text(entity.get("entity_id"))
        network_name = _text(entity.get("name")) or _text(entity.get("site"))
    else:
        ends = {s for s in (_serial(meta.get("a")), _serial(meta.get("b"))) if s}
    return {
        "type": entity_type,
        "own": own,
        "ends": ends,
        "network_id": network_id,
        "network_name": network_name,
        "family": product_family(meta.get("kind"), entity.get("model")) if entity_type == "device" else "",
    }


def _scope_serials(detail: Any) -> set[str]:
    """The serials a row's affected-resources evidence lists."""
    resources = _dict(detail).get("resources")
    found: set[str] = set()
    for item in resources if isinstance(resources, list) else []:
        if isinstance(item, dict):
            serial = _text(item.get("serial")) or _text(item.get("deviceSerial"))
            if serial:
                found.add(serial.upper())
    return found


def _same_network(ident: dict, row: dict) -> bool:
    row_id, row_name = _text(row.get("network_id")), _text(row.get("network_name"))
    if ident["network_id"] and row_id:
        return ident["network_id"] == row_id
    return bool(ident["network_name"] and row_name and ident["network_name"].casefold() == row_name.casefold())


def _level(ident: dict, row: dict) -> str:
    """How row ``row`` is about the entity (one of :data:`MATCH_LEVELS`), or
    ``""`` when it is not."""
    serial = _text(row.get("device_serial")).upper()
    scope = _scope_serials(row.get("detail"))
    if ident["own"]:
        if serial in ident["own"]:
            return "resource"
        if ident["own"] & scope:
            return "scope"
    if ident["ends"] and (serial in ident["ends"] or ident["ends"] & scope):
        return "endpoint"
    if not _same_network(ident, row):
        return ""
    if ident["type"] == "site":
        return "member" if serial or scope else "resource"
    if serial or scope or not ident["own"]:
        return ""  # another device's row, or an edge (matched by its ends only)
    detail = _dict(row.get("detail"))
    family = product_family(row.get("product_type"), detail.get("device_type"), row.get("device_model"))
    return "network" if not family or not ident["family"] or family == ident["family"] else ""


def _active(row: dict, start: datetime, end: datetime | None) -> bool:
    began = parse_when(row.get("started_at")) or parse_when(row.get("first_seen"))
    if end is not None and began is not None and began > end:
        return False  # began after the window
    if _text(row.get("status")) != "resolved":
        return True
    resolved = parse_when(row.get("resolved_at")) or parse_when(row.get("last_seen"))
    return resolved is not None and resolved >= start - GRACE


def row_evidence(row: dict, level: str, start: datetime) -> dict[str, Any]:
    item: dict[str, Any] = {field: row.get(field) for field in _ROW_FIELDS}
    first_seen = parse_when(row.get("first_seen"))
    item["match"] = level
    item["late"] = bool(first_seen and first_seen > start)
    item["seen_via"] = list(row.get("seen_via") or [])
    item["detail"] = _dict(row.get("detail"))
    return item


def _order(item: dict) -> tuple:
    began = parse_when(item.get("started_at")) or parse_when(item.get("first_seen"))
    return (
        MATCH_LEVELS.index(item["match"]),
        0 if item.get("status") != "resolved" else 1,
        _SEVERITY_ORDER.get(_text(item.get("severity")), 3),
        -(began.timestamp() if began else 0.0),
        _text(item.get("alert_key")),
    )


def explain(entity: dict, rows: list[dict], *, start: Any, end: Any = None) -> dict[str, Any]:
    """The rows of ``rows`` (``meraki_alerts`` rows of the entity's
    organization, ``detail`` parsed) that explain ``entity`` (a topology
    entity: ``entity_type``, ``entity_id``, ``name``, ``site``, ``model``,
    ``meta``) between ``start`` and ``end`` (``None``: still open).

    Returns ``{"source": "meraki", "matches": [...], "total", "ambiguous"}``:
    at most :data:`MAX_MATCHES` matches, best first (level, open before
    resolved, worst severity, newest), each a row's evidence with ``match``
    (its level) and ``late``; ``total`` counts every match; ``ambiguous`` is
    true when more than one row is at the best level."""
    begin = parse_when(start) or datetime.now(UTC)
    finish = parse_when(end)
    ident = _identity(entity)
    found = []
    seen: set[str] = set()
    for row in rows:
        key = _text(row.get("alert_key"))
        if key in seen:
            continue
        level = _level(ident, row)
        if not level or not _active(row, begin, finish):
            continue
        seen.add(key)
        found.append(row_evidence(row, level, begin))
    found.sort(key=_order)
    best = found[0]["match"] if found else ""
    return {
        "source": "meraki",
        "matches": found[:MAX_MATCHES],
        "total": len(found),
        "ambiguous": sum(1 for item in found if item["match"] == best) > 1,
    }


def _describe(item: dict) -> str:
    text = _text(item.get("message")) or _text(item.get("title")) or _text(item.get("alert_type")) or "an alert"
    where = _text(item.get("device_name")) or _text(item.get("device_serial"))
    if item.get("match") != "resource" and where and where not in text:
        text = f"{text} on {where}"
    return text if len(text) <= _MAX_DESCRIPTION else text[: _MAX_DESCRIPTION - 3] + "..."


def summary_text(result: dict | None) -> str:
    """What Meraki reports, as a suffix of the alert message (``""`` when
    nothing matched): the one best row, or every row at the best level
    (at most three named) when the match is ambiguous."""
    matches = (result or {}).get("matches") or []
    if not matches:
        return ""
    if not result or not result.get("ambiguous"):
        extra = observations(matches[0])
        return f". Meraki reports: {_describe(matches[0])}" + (f". {extra}" if extra else "")
    best = [m for m in matches if m["match"] == matches[0]["match"]]
    count = len(best)
    listed = "; ".join(_describe(m) for m in best[:_MAX_LISTED])
    more = f"; and {count - _MAX_LISTED} more" if count > _MAX_LISTED else ""
    return f". Meraki reports {count} alerts that may explain it: {listed}{more}"
