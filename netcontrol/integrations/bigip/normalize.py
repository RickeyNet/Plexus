"""Turn the read-only BIG-IP collection into devices, HA links and services.

The device that answered also gets what the topology map and path trace
read (``bigip.forwarding``): its forwarding block, its connected subnets
and static routes as tables (the subnet index reads those), a link to each
route gateway and one to each peer of its failover group. A standby or
offline device gets none of it: it carries no traffic, and its virtual
addresses are the active device's.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.bigip.availability import device_role, ha_block, services
from netcontrol.integrations.bigip.collector import NETWORK_READS, READS, VOLUMES_READ, is_true
from netcontrol.integrations.bigip.forwarding import forwarding_block, gateways, self_addresses, static_routes
from netcontrol.integrations.bigip.source import PROVIDER, failure
from netcontrol.integrations.meraki.normalize import (
    SCHEMA_VERSION,
    InventoryIndex,
    _inventory_ref,
    _layout,
    _worst,
    kv_section,
    table_section,
)

SECTION_CONNECTED = "Connected subnets"
SECTION_STATIC_ROUTES = "Static routes"
GATEWAY_NODE_PREFIX = "gw:"


def _network(
    raw: dict, nodes: dict[str, dict], devices: dict[str, str], local_id: str, inventory: InventoryIndex | None
) -> list[dict]:
    """Add the networks of the device that answered to its node, with a
    node for each route gateway, and return the links of the map: to the
    peers of its failover groups and to those gateways (on the VLAN that
    reaches them). The links carry no state, so none is tracked."""
    edges: list[dict] = []

    def link(b: str, kind: str, port: str = "") -> None:
        edges.append(
            {"id": f"e{len(edges) + 1}", "a": local_id, "b": b, "kind": kind, "a_port": port, "b_port": "", "status": ""}
        )

    for group in raw.get("device_groups") or []:
        if group.get("type") != "sync-failover":
            continue
        for member in group.get("devices") or []:
            peer = devices.get(str(member.get("fullPath") or ""))
            if peer and peer != local_id and not any(e["b"] == peer for e in edges):
                link(peer, "stack")
    node = nodes[local_id]
    block = forwarding_block(raw, local_id)
    if block is None:
        return edges
    node["forwarding"] = block
    connected = table_section(
        SECTION_CONNECTED,
        ["Subnet", "Interface", "Address", "Floating"],
        [[s["cidr"], s["vlan"], s["ip"], "Yes" if s["floating"] else "No"] for s in self_addresses(raw) or []],
    )
    routes = table_section(
        SECTION_STATIC_ROUTES,
        ["Destination", "Subnet", "Gateway", "Interface", "Enabled"],
        [
            [r["name"], r["prefix"], "blackhole" if r["blackhole"] else r["gateway"], r["vlan"], "Yes"]
            for r in static_routes(raw) or []
        ],
    )
    node["sections"].extend(section for section in (connected, routes) if section)
    for address, vlan in gateways(raw):
        gateway_id = f"{GATEWAY_NODE_PREFIX}{address}"
        host = inventory.match(ips=[address]) if inventory else None
        nodes[gateway_id] = {
            "id": gateway_id, "site": "bigip", "kind": "external",
            "label": (host or {}).get("hostname") or f"Gateway {address}", "model": "", "ip": address,
            "serial": "", "status": "unknown", "sections": [],
        }
        if host:
            nodes[gateway_id]["inventory"] = _inventory_ref(host)
        link(gateway_id, "lan", vlan)
    return edges


def build_snapshot(raw: dict, inventory: InventoryIndex | None = None) -> dict[str, Any]:
    name = raw.get("name") or "F5 BIG-IP"
    source = raw.get("source") or {}
    nodes: dict[str, dict] = {}
    devices: dict[str, str] = {}
    local_id = ""
    local_role = ""
    for device in raw.get("devices") or []:
        local = is_true(device.get("selfDevice"))
        serial = str(device.get("chassisId") or "").strip()
        ip = str(device.get("managementIp") or "").strip().split("/")[0]
        label = str(device.get("hostname") or device.get("name") or ip or serial)
        if not label:
            continue
        key = f"d:{serial or device.get('fullPath') or label}"
        if local:
            local_id = key
        if device.get("fullPath"):
            devices[device["fullPath"]] = key
        role, status = device_role(device, raw)
        if local:
            local_role = role
        software = source if local else device
        section = kv_section("F5 BIG-IP", [
            ("Reported by", name),
            ("Role", role),
            ("Version", software.get("version")),
            ("Build", software.get("build")),
            ("Edition", software.get("edition")),
        ])
        node = {
            "id": key, "site": "bigip", "kind": "appliance", "label": label,
            "model": device.get("marketingName") or device.get("platformId") or "BIG-IP",
            "ip": ip, "serial": serial, "status": status, "raw_status": role, "sections": [section] if section else [],
        }
        if inventory:
            host = inventory.match(serial=serial, ips=[ip] if ip else [])
            if host:
                node["inventory"] = _inventory_ref(host)
        nodes[key] = node
    appliances = list(nodes.values())
    statuses = [n["status"] for n in appliances]
    # An offline appliance cannot report the health of its applications.
    reporting = bool(local_id) and nodes[local_id]["status"] not in ("offline", "alerting")
    # A standby device carries no traffic: the active one has the virtual addresses.
    carries = reporting and local_role.strip().lower() != "standby"
    edges = _network(raw, nodes, devices, local_id, inventory) if carries else []
    sites: list[dict] = [{
        "id": "bigip", "name": name, "tags": [], "vpn_mode": "", "device_count": len(appliances),
        "status": _worst(statuses), "sections": [],
    }]
    _layout(sites, nodes, edges)
    monitored = services(raw, local_id) if reporting else []
    ha = ha_block(raw, devices, local_id) if local_id else {}
    pools = raw.get("pools") or []
    expected = len(raw.get("virtual_servers") or []) + len(pools) + sum(len(p.get("members") or []) for p in pools)
    parts = raw.get("parts") or {}
    # The network reads report apart (``collector.collect_network``).
    parts = {**parts, **((raw.get("network") or {}).get("parts") or {})}
    warnings = [
        {"scope": name, "path": read.label, "status": None, "message": failure(part["reason"])[1]}
        for read in (*READS, VOLUMES_READ, *NETWORK_READS)
        if (part := parts.get(read.key)) and part.get("reason") and part["reason"] != "not_read"
    ]
    return {
        "schema": SCHEMA_VERSION,
        "provider": PROVIDER,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "org": {"name": name, "id": str(source.get("chassisId") or ""), "url": raw.get("address") or ""},
        "summary": {
            "sites": len(sites), "devices": len(appliances), "devices_by_kind": {"appliance": len(appliances)},
            "devices_by_status": dict(Counter(statuses)),
            "inventory_matches": sum(bool(n.get("inventory")) for n in appliances),
            "virtual_servers": len(raw.get("virtual_servers") or []), "pools": len(raw.get("pools") or []),
            "complete": bool(raw.get("complete")),
            "availability_complete": (
                reporting and bool(raw.get("complete")) and ha.get("complete", False)
                and len(monitored) == expected and all(p.get("members") is not None for p in pools)
                and all(raw.get(read.key) is not None for read in READS)
            ),
        },
        "collection": {"sources": ["F5 BIG-IP API"], "stats": raw.get("stats") or {}, "errors": warnings},
        "sites": sites,
        "nodes": list(nodes.values()),
        "edges": edges,
        "ha": ha,
        "services": monitored,
        # Keep the collector's allow-listed objects, never raw response bodies
        # or exception details. A failed read remains None, not an empty list.
        "bigip": {read.key: raw[read.key] for read in (*READS, VOLUMES_READ) if read.key in raw},
    }
