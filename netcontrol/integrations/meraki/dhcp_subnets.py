"""Meraki appliance DHCP subnets: which appliances are read, and their
subnets as DHCP pools (``netcontrol.dhcp_pools``).

``GET /devices/{serial}/appliance/dhcp/subnets`` (Dashboard API v1,
operation ``getDeviceApplianceDhcpSubnets``; checked against the API
reference at developer.cisco.com/meraki/api-v1) answers a list of the
subnets the appliance serves DHCP on, each ``{"subnet": "192.0.2.0/24",
"vlanId": 100, "usedCount": 2, "freeCount": 251}``. The pool's size is
``usedCount + freeCount``.

One call per appliance network (``appliance_serials``): the primary of a
warm spare pair (``appliance/warmSpare`` ``primarySerial``, read in the
network phase before the device phase), else the network's first
appliance; at most ``MAX_APPLIANCES`` per collection. Not checked against a
live organization: a spare's answer, and an appliance in passthrough mode
(no subnet), are taken as they come.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.dhcp_pools import pool_record

# The most appliances whose DHCP subnets one collection reads (one call each).
MAX_APPLIANCES = 500
RAW_KEY = "dhcp_subnets"


def appliance_serials(raw: dict, devices: list[dict], kind_of) -> list[str]:
    """The serials whose DHCP subnets are read: one appliance per network
    (the warm spare primary when the network has a pair), the first
    ``MAX_APPLIANCES``. ``kind_of(device)`` is the collector's device kind."""
    by_network: dict[str, list[str]] = {}
    for dev in devices:
        if kind_of(dev) == "appliance" and dev.get("serial") and dev.get("networkId"):
            by_network.setdefault(str(dev["networkId"]), []).append(str(dev["serial"]))
    chosen: list[str] = []
    for net_id, serials in by_network.items():
        spare = (raw.get("networks_detail") or {}).get(net_id, {}).get("warm_spare") or {}
        primary = str(spare.get("primarySerial") or "") if isinstance(spare, dict) else ""
        chosen.append(primary if primary in serials else serials[0])
    return chosen[:MAX_APPLIANCES]


def snapshot_pools(raw: dict) -> list[dict[str, Any]] | None:
    """The snapshot's ``dhcp_pools``: one entry per appliance whose subnets
    were read (``node_id``, ``serial``, ``pools``), ``None`` when the
    collection read none (the option off, or every call failed: the stored
    pools are then kept)."""
    found: list[dict[str, Any]] = []
    for serial, detail in (raw.get("devices_detail") or {}).items():
        subnets = (detail or {}).get(RAW_KEY)
        if not isinstance(subnets, list):
            continue
        pools = []
        for row in subnets:
            if not isinstance(row, dict) or not row.get("subnet"):
                continue
            used, free = int(row.get("usedCount") or 0), int(row.get("freeCount") or 0)
            record = pool_record(
                name=str(row["subnet"]),
                size=used + free,
                used=used,
                subnet=str(row["subnet"]),
                vlan=row.get("vlanId"),
            )
            if record is not None:
                pools.append(record)
        found.append({"node_id": f"d:{serial}", "serial": str(serial), "pools": pools})
    return found or None
