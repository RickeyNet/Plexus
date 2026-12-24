"""WAN diagnostics added to the Meraki evidence of an availability alert.

``attach`` adds ``wan`` to each matched appliance (MX, Z) or cellular gateway
(MG) alert of ``meraki_incident_evidence.alert_evidence`` that is about a
WAN: the uplink or tunnel the alert names and the readings that bear on it
(``wan_diagnostics``).

Nothing is called live. The readings come from the WAN nodes and edges of the
last topology collection (the snapshot), read once per source and snapshot id
and cached. Nothing here raises or changes whether an alert is raised, muted
or notified.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.integrations.meraki import wan_diagnostics as wd
from netcontrol.integrations.meraki.incident_match import product_family
from netcontrol.routes.meraki_wireless_diagnostics import _serial_of
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_wan_diagnostics")

# org_ref -> (snapshot id, created_at, {SERIAL: parse_snapshot entry})
_views: dict[int, tuple[int, str, dict[str, dict[str, Any]]]] = {}


def clear() -> None:
    """Drop every cached read (tests)."""
    _views.clear()


async def _wan_views(org_ref: int) -> tuple[str, dict[str, dict[str, Any]]]:
    """The last collection's WAN readings by serial, and when it was
    collected; cached by snapshot id."""
    try:
        latest = await db.list_meraki_snapshots(org_ref, 1)
        if not latest:
            return "", {}
        snap_id, created = int(latest[0]["id"]), str(latest[0].get("created_at") or "")
        cached = _views.get(org_ref)
        if cached and cached[0] == snap_id:
            return cached[1], cached[2]
        body = await db.get_meraki_snapshot(snap_id)
        views = wd.parse_snapshot((body or {}).get("snapshot"))
        _views[org_ref] = (snap_id, created, views)
        return created, views
    except Exception as exc:  # noqa: BLE001 - no WAN reading, the rest still shows
        LOGGER.warning("meraki wan diagnostics: source %s snapshot not read: %s", org_ref, type(exc).__name__)
        return "", {}


def _is_wan_device(match: dict, entity: dict) -> bool:
    family = product_family(match.get("product_type"), match.get("device_model"), entity.get("model"))
    return family in ("appliance", "cellularGateway")


def _wan_serial(match: dict, entity: dict) -> str:
    """The device the readings are for: the device being viewed when the alert
    lists it among several, else the alert's own device."""
    own = _serial_of(match, entity)
    node = str(entity.get("entity_id") or "")
    viewed = node[2:].upper() if entity.get("entity_type") == "device" and node.startswith("d:") else ""
    return viewed if viewed and viewed in wd.listed_serials(match) else own


async def attach(entity: dict, result: dict, org_ref: int) -> dict:
    """Add ``wan`` (``{"serial", **wd.diagnosis}``) to each WAN alert of an
    appliance or cellular gateway in ``result``; returns ``result``. Never
    raises."""
    try:
        targets = [
            (m, serial)
            for m in result.get("matches") or []
            if _is_wan_device(m, entity) and (serial := _wan_serial(m, entity)) and wd.wants_wan(wd.for_device(m, serial))
        ]
        if not targets:
            return result
        observed_at, views = await _wan_views(org_ref)
        for match, serial in targets:
            own = wd.for_device(match, serial)
            match["wan"] = {
                "serial": serial,
                **wd.name_device(match, serial, wd.diagnosis(own, views.get(serial), observed_at)),
            }
    except Exception as exc:  # noqa: BLE001 - the evidence goes out without diagnostics
        LOGGER.warning("meraki wan diagnostics: not added: %s", type(exc).__name__)
    return result
