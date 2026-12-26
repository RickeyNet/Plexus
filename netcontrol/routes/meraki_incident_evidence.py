"""Meraki's own description and evidence for a topology availability alert.

The availability tracker (``netcontrol.routes.topology_availability``) raises
a generic "is degraded" / "is down" alert for a Meraki entity. This module
looks up the Meraki alerts (``meraki_alerts``) that explain it
(``netcontrol.integrations.meraki.incident_match``):

  - when the alert is raised (``for_transition``): the rows open then, so
    the message and the notification name what Meraki reports;
  - when the alert is read (``alert_evidence``, the alert detail): the rows
    open at any time while the alert was open, so evidence that came after
    the alert (a webhook or poll after the collection) and a row's later
    resolution are shown too.

Nothing here changes an alert's dedup key, its muting or whether it is
notified: only its text and its detail view. Never raises.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.integrations.meraki import incident_detail
from netcontrol.integrations.meraki.enrich import load_inventory_index
from netcontrol.integrations.meraki.incident_match import GRACE, explain, parse_when, row_evidence
from netcontrol.routes import (
    meraki_device_diagnostics,
    meraki_sensor_diagnostics,
    meraki_switch_diagnostics,
    meraki_wan_diagnostics,
    meraki_wireless_diagnostics,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_incident_evidence")

_FMT = "%Y-%m-%d %H:%M:%S"
_ALERT_TYPE = "topology_availability"
_KEY_PREFIX = "topo:meraki:"
# The keys of the tracker's failover and certificate expiry alerts: not a
# state alert, so not explained here.
_OTHER_KEY_RE = re.compile(r":(?:failover|expiry):[A-Za-z_]+$")
_VENDOR_TYPE = "meraki_alert"
_VENDOR_PREFIX = "meraki_alert:"
# Rows read per organization. The transition read runs once per poll for every
# state alert, so it stays small; the detail view of one alert reads further, so
# an old alert's resolved matches are not cut by newer unrelated rows.
_TRANSITION_ROW_LIMIT = 500
_DETAIL_ROW_LIMIT = 5000


async def load_rows(org_ref: int, start: Any, *, limit: int | None = None) -> list[dict] | None:
    """The Meraki alerts of ``org_ref`` open at or after ``start`` (less
    ``GRACE``), open first then most recently seen, at most ``limit`` (default
    ``_TRANSITION_ROW_LIMIT``); ``None`` when they cannot be read."""
    since = (parse_when(start) or datetime.now(UTC)) - GRACE
    cap = _TRANSITION_ROW_LIMIT if limit is None else limit
    try:
        rows = await db.list_meraki_alerts_active_since(int(org_ref), since.strftime(_FMT), limit=cap)
        if len(rows) >= cap:
            LOGGER.warning("meraki incident evidence: org %s read stopped at %s alerts", org_ref, cap)
        return rows
    except Exception as exc:  # noqa: BLE001 - the alert goes out without the evidence
        LOGGER.warning("meraki incident evidence: org %s not read: %s", org_ref, type(exc).__name__)
        return None


def for_transition(t: dict, rows: list[dict] | None) -> dict | None:
    """What explains transition ``t`` (a Meraki entity turning degraded or
    down, with its ``meta``) among ``rows`` (``load_rows`` at the
    transition): the rows active at ``transition_at``. ``None`` for another
    provider or when the rows could not be read."""
    if t.get("provider") != "meraki" or rows is None:
        return None
    return explain(t, rows, start=t.get("transition_at"))


def entity_of_key(dedup_key: str) -> dict | None:
    """The Meraki entity a state alert's dedup key
    (``topology_availability.dedup_key``) is about: ``provider``,
    ``org_ref``, ``entity_type``, ``entity_id``; ``None`` for any other key."""
    key = str(dedup_key or "")
    if not key.startswith(_KEY_PREFIX) or _OTHER_KEY_RE.search(key):
        return None
    parts = key.split(":", 4)
    if len(parts) != 5 or not parts[2].isdigit() or not parts[3] or not parts[4]:
        return None
    return {"provider": "meraki", "org_ref": int(parts[2]), "entity_type": parts[3], "entity_id": parts[4]}


async def alert_evidence(alert: dict, readable_hosts: frozenset[int] | None = None) -> dict | None:
    """What Meraki reported while topology availability alert ``alert`` was
    open (``incident_match.explain``), for its detail view; ``None`` for
    any other alert or when it cannot be read. ``readable_hosts`` (the
    caller's object scope; ``None``: unrestricted) keeps only the rows
    raised on a host the caller may read, as the Meraki alert list does."""
    if alert.get("alert_type") != _ALERT_TYPE:
        return None
    entity = entity_of_key(str(alert.get("dedup_key") or ""))
    if entity is None:
        return None
    try:
        stored = await db.list_topology_entity_states(
            "meraki", entity["org_ref"], entity["entity_type"], entity_id=entity["entity_id"]
        )
    except Exception as exc:  # noqa: BLE001 - match on the key alone
        LOGGER.warning("meraki incident evidence: entity not read: %s", type(exc).__name__)
        stored = []
    if stored:
        row = stored[0]
        entity |= {k: row.get(k) for k in ("name", "site", "model")} | {"meta": row.get("meta") or {}}
    start = alert.get("created_at")
    end = alert.get("resolved_at") or alert.get("cleared_at") or None
    rows = await load_rows(entity["org_ref"], start, limit=_DETAIL_ROW_LIMIT)
    if rows is None:
        return None
    hidden = 0
    if readable_hosts is not None:
        # Rows with no inventory host (network-wide, unmatched devices) are not
        # the caller's to read; only their count is kept, so the page can say
        # some Meraki alerts are hidden instead of "no alert".
        all_total = int(explain(entity, rows, start=start, end=end).get("total") or 0)
        rows = [r for r in rows if r.get("host_id") is not None and int(r["host_id"]) in readable_hosts]
        hidden = max(0, all_total - int(explain(entity, rows, start=start, end=end).get("total") or 0))
    # Scope first: the diagnostics below read the match's detail, so they never see what the caller may not.
    result = await _scope(explain(entity, rows, start=start, end=end), readable_hosts, entity["org_ref"])
    if hidden:
        result["hidden"] = hidden
    result = await meraki_wireless_diagnostics.attach(entity, result, entity["org_ref"])
    result = await meraki_switch_diagnostics.attach(entity, result, entity["org_ref"])
    result = await meraki_sensor_diagnostics.attach(entity, result, entity["org_ref"])
    result = await meraki_device_diagnostics.attach(entity, result, entity["org_ref"])
    return await meraki_wan_diagnostics.attach(entity, result, entity["org_ref"])


async def _org_serials_by_name(org_ref: int) -> dict[str, str]:
    """The serial of each device of Meraki organization ``org_ref`` by its
    lower-cased name; a name two devices share is left out, as it names no
    one device."""
    try:
        states = await db.list_topology_entity_states("meraki", org_ref, "device")
    except Exception as exc:  # noqa: BLE001 - a name-only resource stays hidden
        LOGGER.warning("meraki incident evidence: org devices not read: %s", type(exc).__name__)
        return {}
    found: dict[str, str | None] = {}
    for state in states:
        name = str(state.get("name") or "").strip().lower()
        serial = str(state.get("entity_id") or "").removeprefix("d:").strip().upper()
        if name and serial:
            found[name] = serial if found.get(name, serial) == serial else None
    return {name: serial for name, serial in found.items() if serial}


async def _visible(readable_hosts: frozenset[int] | None, own: set[str], org_ref: int = 0) -> Any:
    """The test of whether the caller may see a resource (``None``: all):
    its serial is the alert's own device, or an inventory host the caller
    may read has that serial. A resource that carries only a name is taken
    as the device of that name within the alert's own organization (an
    equal name elsewhere is another device), then judged by its serial. A
    device Plexus does not hold is hidden from a scoped caller, as there is
    nothing to show it is theirs."""
    if readable_hosts is None:
        return None
    by_name = await _org_serials_by_name(org_ref) if org_ref else {}
    try:
        index = await load_inventory_index()
    except Exception as exc:  # noqa: BLE001 - hide everything rather than risk showing it
        LOGGER.warning("meraki incident evidence: inventory not read: %s", type(exc).__name__)
        index = None

    def visible(resource: dict) -> bool:
        serial = str(resource.get("serial") or "").strip().upper()
        if serial and serial in own:
            return True
        if not serial:
            serial = by_name.get(str(resource.get("name") or "").strip().lower(), "")
            if serial in own:
                return True
        if index is None or not serial:
            return False
        host = index.match(serial=serial)
        return bool(host and host.get("id") is not None and int(host["id"]) in readable_hosts)

    return visible


async def _scope(result: dict, readable_hosts: frozenset[int] | None, org_ref: int = 0) -> dict:
    """Give each match its ``incident`` and the detail the caller may read;
    ``org_ref`` is the organization of the alert."""
    for match in result.get("matches") or []:
        own = {str(match.get("device_serial") or "").strip().upper()} - {""}
        visible = await _visible(readable_hosts, own, org_ref)
        match["incident"] = incident_detail.project(match, visible)
        match["detail"] = incident_detail.scoped_detail(match.get("detail"), visible)
    return result


async def vendor_alert_evidence(alert: dict, readable_hosts: frozenset[int] | None = None) -> dict | None:
    """The incident detail of a Meraki vendor alert (``meraki_alerts``):
    the same shape as ``alert_evidence`` with the one Meraki alert row it was
    raised for; ``None`` for any other alert or a row no longer stored (an
    old alert whose row was purged). A row on a host the caller cannot read is
    not returned."""
    key = str(alert.get("dedup_key") or "")
    if alert.get("alert_type") != _VENDOR_TYPE or not key.startswith(_VENDOR_PREFIX):
        return None
    try:
        row = await db.get_meraki_alert(key.removeprefix(_VENDOR_PREFIX))
    except Exception as exc:  # noqa: BLE001 - the page shows the alert without it
        LOGGER.warning("meraki incident evidence: alert row not read: %s", type(exc).__name__)
        return None
    if row is None:
        return None
    if readable_hosts is not None and (row.get("host_id") is None or int(row["host_id"]) not in readable_hosts):
        return None
    start = parse_when(alert.get("created_at")) or datetime.now(UTC)
    result = {"source": "meraki", "matches": [row_evidence(row, "resource", start)], "total": 1, "ambiguous": False}
    org_ref = int(row.get("org_ref") or 0)
    result = await _scope(result, readable_hosts, org_ref)
    serial = str(row.get("device_serial") or "").strip()
    if serial:
        entity: dict[str, Any] = {
            "provider": "meraki",
            "org_ref": org_ref,
            "entity_type": "device",
            "entity_id": f"d:{serial}",
            "name": row.get("device_name"),
            "site": row.get("network_name"),
            "model": row.get("device_model"),
            "meta": {},
        }
        result = await meraki_wireless_diagnostics.attach(entity, result, org_ref)
        result = await meraki_switch_diagnostics.attach(entity, result, org_ref)
        result = await meraki_sensor_diagnostics.attach(entity, result, org_ref)
        result = await meraki_device_diagnostics.attach(entity, result, org_ref)
        result = await meraki_wan_diagnostics.attach(entity, result, org_ref)
    return result
