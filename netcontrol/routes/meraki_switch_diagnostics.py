"""Switch diagnostics added to the Meraki evidence of an availability alert.

``attach`` adds ``switch`` to each matched MS alert of
``meraki_incident_evidence.alert_evidence`` that is about a port: the port's
readings that bear on the alert (``switch_diagnostics``).

Nothing is called live. The readings come from the "Switch ports" table of the
last topology collection (the snapshot ``nodes``), read once per source and
snapshot id and cached. Nothing here raises or changes whether an alert is
raised, muted or notified.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.integrations.meraki import switch_diagnostics as sd
from netcontrol.integrations.meraki.incident_match import product_family
from netcontrol.routes.meraki_wireless_diagnostics import _serial_of
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_switch_diagnostics")

# org_ref -> (snapshot id, created_at, {SERIAL: parse_ports output})
_tables: dict[int, tuple[int, str, dict[str, dict[str, Any]]]] = {}


def clear() -> None:
    """Drop every cached read (tests)."""
    _tables.clear()


async def _switch_tables(org_ref: int) -> tuple[str, dict[str, dict[str, Any]]]:
    """The last collection's switch port tables by serial, and when it was
    collected; cached by snapshot id."""
    try:
        latest = await db.list_meraki_snapshots(org_ref, 1)
        if not latest:
            return "", {}
        snap_id, created = int(latest[0]["id"]), str(latest[0].get("created_at") or "")
        cached = _tables.get(org_ref)
        if cached and cached[0] == snap_id:
            return cached[1], cached[2]
        body = await db.get_meraki_snapshot(snap_id)
        tables: dict[str, dict[str, Any]] = {}
        for node in ((body or {}).get("snapshot") or {}).get("nodes") or []:
            node_id = str(node.get("id") or "") if isinstance(node, dict) else ""
            if not node_id.startswith("d:"):
                continue
            table = sd.parse_ports(node)
            if table is not None:
                tables[node_id[2:].upper()] = table
        _tables[org_ref] = (snap_id, created, tables)
        return created, tables
    except Exception as exc:  # noqa: BLE001 - no port table, the rest still shows
        LOGGER.warning("meraki switch diagnostics: source %s snapshot not read: %s", org_ref, type(exc).__name__)
        return "", {}


def _is_switch(match: dict, entity: dict) -> bool:
    return product_family(match.get("product_type"), match.get("device_model"), entity.get("model")) == "switch"


async def attach(entity: dict, result: dict, org_ref: int) -> dict:
    """Add ``switch`` (``{"serial", **sd.diagnosis}``) to each port alert of a
    switch in ``result``; returns ``result``. Never raises."""
    try:
        targets = [
            (m, serial)
            for m in result.get("matches") or []
            if _is_switch(m, entity) and sd.wants_ports(m) and (serial := _serial_of(m, entity))
        ]
        if not targets:
            return result
        observed_at, tables = await _switch_tables(org_ref)
        for match, serial in targets:
            match["switch"] = {"serial": serial, **sd.diagnosis(match, tables.get(serial), observed_at)}
    except Exception as exc:  # noqa: BLE001 - the evidence goes out without diagnostics
        LOGGER.warning("meraki switch diagnostics: not added: %s", type(exc).__name__)
    return result
