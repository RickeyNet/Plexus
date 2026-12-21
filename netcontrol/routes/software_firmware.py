"""Firmware status findings of the software tracker.

:func:`sync_firmware_advisories` runs in every software refresh, right after
the lifecycle advisories. It reads the firmware status the Meraki collection
stored with each snapshot (``netcontrol.integrations.meraki.firmware``) and
writes one generated advisory of the source ``firmware`` per finding and
device (behind the latest stable release, a beta or candidate release, an
upgrade scheduled; ``netcontrol.integrations.software.firmware_findings``).
The tracker matches, alerts and notifies on them like any advisory. A
finding that no longer holds is withdrawn (kept with no affected versions),
which resolves its alerts, as an end-of-life advisory is.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.integrations.provider_keys import provider_key
from netcontrol.integrations.software.firmware_findings import ADVISORY_SOURCE, firmware_advisories
from netcontrol.integrations.software.versions import snapshot_device_key, snapshot_devices
from netcontrol.routes.meraki_topology import latest_snapshots


async def sync_firmware_advisories() -> dict[str, int]:
    """Bring the generated ``firmware`` advisories up to date with the
    latest snapshots. An administrator's enabled switch is kept."""
    devices: list[dict[str, Any]] = []
    for org_ref, snapshot in await latest_snapshots():
        provider = provider_key(snapshot.get("provider")) or "meraki"
        for device in snapshot_devices(snapshot, provider):
            if device.get("firmware_status"):
                devices.append({**device, "device_key": snapshot_device_key(provider, org_ref, device)})
    found = firmware_advisories(devices)
    current = {a["advisory_id"] for a in found}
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
