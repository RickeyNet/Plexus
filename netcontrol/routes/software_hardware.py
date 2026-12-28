"""Meraki hardware end-of-support alerts of the software tracker.

:func:`sync_hardware_advisories` runs in every software refresh, when the
setting ``meraki_eox_alerts_enabled`` (off by default) is saved and, with it on,
when a choice of what is monitored is saved. It writes one
generated advisory of the source ``hardware`` per Meraki device at end of
support (``netcontrol.integrations.software.hardware_findings``) and withdraws
(keeps with no affected versions, which resolves its alert) the others: the
status cleared, the device is gone or not monitored, or the setting is off.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol import monitoring_mode
from netcontrol.integrations.provider_keys import provider_key
from netcontrol.integrations.software.hardware_findings import (
    ADVISORY_SOURCE,
    hardware_advisories,
    hardware_advisory_id,
)
from netcontrol.integrations.software.versions import snapshot_device_key, snapshot_devices
from netcontrol.routes.meraki_topology import latest_snapshots

ENABLED_SETTING = "meraki_eox_alerts_enabled"


async def _unmonitored_hosts(host_ids: set[int]) -> set[int]:
    """Those of ``host_ids`` that are not monitored: by their own or their
    group's monitoring mode, or by a choice for their kind."""
    off: set[int] = set()
    for row in await db.get_monitoring_mode_hosts(host_ids=host_ids):
        mode, _origin = monitoring_mode.effective_mode(
            row.get("host_monitoring_mode"), row.get("group_monitoring_mode"), row.get("kind_off")
        )
        linked = monitoring_mode.has_source_link(row)
        if mode == monitoring_mode.MODE_OFF or (mode == monitoring_mode.MODE_SOURCE and not linked):
            off.add(int(row["host_id"]))
    return off


async def _monitored_devices() -> tuple[list[dict], set[str]]:
    """The monitored Meraki devices of the latest collections, and the
    advisory ids of those whose end-of-life status that collection could not
    read (their alert is left as it is)."""
    rules = await db.load_topology_mute_index("meraki")
    found: list[tuple[int, bool, dict]] = []
    for org_ref, snapshot in await latest_snapshots():
        if (provider_key(snapshot.get("provider")) or "meraki") != "meraki":
            continue
        read = bool(snapshot.get("hardware_eox_read"))
        for device in snapshot_devices(snapshot, "meraki"):
            entity = {
                "provider": "meraki",
                "org_ref": org_ref,
                "entity_type": "device",
                "entity_id": device["node_id"],
                "name": device["name"],
                "site": device["site"],
            }
            if rules.match_rule(entity) is None:
                found.append((org_ref, read, device))
    off = await _unmonitored_hosts({int(d["host_id"]) for _, _, d in found if d.get("host_id")})
    devices: list[dict] = []
    unread: set[str] = set()
    for org_ref, read, device in found:
        if device.get("host_id") and int(device["host_id"]) in off:
            continue
        key = snapshot_device_key("meraki", org_ref, device)
        if read:
            devices.append({**device, "device_key": key})
        else:
            unread.add(hardware_advisory_id(key))
    return devices, unread


async def sync_hardware_advisories() -> dict[str, int]:
    """Bring the generated ``hardware`` advisories up to date with the latest
    snapshots and the setting. An administrator's enabled switch is kept."""
    devices: list[dict[str, Any]] = []
    unread: set[str] = set()
    if str((await db.get_software_settings()).get(ENABLED_SETTING) or "").lower() == "true":
        devices, unread = await _monitored_devices()
    found = hardware_advisories(devices)
    current = {a["advisory_id"] for a in found} | unread
    upserted = withdrawn = 0
    for advisory in found:
        existing = await db.get_software_advisory(advisory["advisory_id"])
        if existing:
            advisory["enabled"] = existing.get("enabled", True)
        await db.upsert_software_advisory(advisory)
        upserted += 1
    for existing in await db.list_software_advisories():
        if existing.get("source") != ADVISORY_SOURCE or existing["advisory_id"] in current:
            continue
        if existing.get("affected_versions"):
            await db.upsert_software_advisory({**existing, "affected_versions": []})
            withdrawn += 1
    return {"upserted": upserted, "withdrawn": withdrawn}
