"""Turn the read-only BIG-IP collection into devices, HA links and services.

The device that answered also gets what the topology map and path trace
read (``bigip.forwarding``): its forwarding block, its connected subnets
and static routes as tables (the subnet index reads those), a link to each
route gateway and one to each peer of its failover group. A standby or
offline device gets none of it: it carries no traffic, and its virtual
addresses are the active device's.

The device that answered also carries its own health (``bigip.metrics``):
``values`` (the history and the alerts read them), ``health`` (each disk,
power supply, fan, sensor and interface) and a table of each. The
certificates of the device are the snapshot's ``certificates``
(``bigip.certificates``), left out when they could not all be read.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.bigip.availability import device_role, ha_block, services
from netcontrol.integrations.bigip.certificates import certificate_records, unmatched_profiles
from netcontrol.integrations.bigip.collector import CERTIFICATE_READS, EXTRA_READS, READS, VOLUMES_READ, is_true
from netcontrol.integrations.bigip.forwarding import forwarding_block, gateways, self_addresses, static_routes
from netcontrol.integrations.bigip.metrics import METRICS, device_health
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
SECTION_HEALTH = "Health"
# The parts read beside a pass, each with the outcome of its reads.
_EXTRA_PARTS = ("network", "health", "certificates")
CERTIFICATES_NOT_JOINED = (
    "The virtual server profiles and certificates could not be matched completely. "
    "Previously tracked certificates are kept."
)
GATEWAY_NODE_PREFIX = "gw:"


def check_ssl_attachments(snapshot: dict, stored: list[dict]) -> None:
    """An absent SSL profile is not a confirmed detachment if its virtual
    server still references it. Only compare against this source's records."""
    unmatched = set(snapshot.pop("_unmatched_profiles", []))
    if not any(unmatched.intersection((row.get("meta") or {}).get("ssl_profiles", [])) for row in stored):
        return
    snapshot.pop("certificates", None)
    snapshot["summary"].update(certificates_complete=False, certificates=0, certificates_tracked=0)
    for node in snapshot["nodes"]:
        node["sections"] = [s for s in node.get("sections", []) if s["title"] != "Certificates"]
    snapshot["collection"]["errors"].append({
        "scope": snapshot["org"]["name"], "path": "certificates", "status": None, "message": CERTIFICATES_NOT_JOINED,
    })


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


def _reading(value: Any, unit: str) -> str:
    return f"{value:g} {unit}".strip() if isinstance(value, (int, float)) else ""


def _megabits(value: Any) -> str:
    return f"{value / 1e6:.1f}" if isinstance(value, (int, float)) else ""


def _health(raw: dict, node: dict) -> None:
    """Put the health of the device that answered on its node: ``values``
    and ``health`` for the history and the alerts, and a table of each
    reading. Nothing when the collection made no health read."""
    found = device_health(raw)
    if found is None:
        return
    node["values"] = found["values"]
    node["health"] = detail = found["detail"]
    summary = kv_section(
        SECTION_HEALTH,
        [
            (described.label, _reading(found["values"][metric], "" if described.unit == "count" else described.unit))
            for metric, described in METRICS.items()
        ],
    )
    tables = (
        table_section(
            "Logical disks",
            ["Disk", "Size (MB)", "In use"],
            [[d["name"], _reading(d["size_mb"], ""), _reading(d["pct"], "%")] for d in detail["disks"] or []],
        ),
        table_section(
            "Power supplies",
            ["Power supply", "Status"],
            [[c["name"], c["status"]] for c in detail["power_supplies"] or []],
        ),
        table_section("Fans", ["Fan", "Status"], [[c["name"], c["status"]] for c in detail["fans"] or []]),
        table_section(
            "Temperatures",
            ["Sensor", "Reading", "Limit"],
            [[t["name"], _reading(t["value"], "C"), _reading(t["limit"], "C")] for t in detail["temperatures"] or []],
        ),
        table_section(
            "Interfaces",
            ["Interface", "Status", "In (Mbit counted)", "Out (Mbit counted)", "Errors"],
            [
                [i["name"], i["status"], _megabits(i["bits_in"]), _megabits(i["bits_out"]), _reading(i["errors"], "")]
                for i in detail["interfaces"] or []
            ],
        ),
    )
    node["sections"].extend(section for section in (summary, *tables) if section)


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
    if local_id:
        _health(raw, nodes[local_id])
    certificates = certificate_records(raw, local_id) if local_id else None
    ha = ha_block(raw, devices, local_id) if local_id else {}
    if local_id:
        for section in (
            table_section(
                "High availability", ["Group", "Status"],
                [[link["name"], link["raw_status"]] for link in ha["links"]],
            ),
            table_section(
                "Certificates", ["Certificate", "Common name", "Expires (UTC)", "Virtual servers"],
                [
                    [c["name"], c["common_name"], c["valid_to"][:10], ", ".join(c["used_by"]) or "Not tracked"]
                    for c in certificates or []
                ],
            ),
        ):
            if section:
                nodes[local_id]["sections"].append(section)
    pools = raw.get("pools") or []
    expected = len(raw.get("virtual_servers") or []) + len(pools) + sum(len(p.get("members") or []) for p in pools)
    parts = raw.get("parts") or {}
    # The reads beside a pass report apart (``collector.collect_extras``).
    for extra in _EXTRA_PARTS:
        parts = {**parts, **((raw.get(extra) or {}).get("parts") or {})}
    warnings = [
        {"scope": name, "path": read.label, "status": None, "message": failure(part["reason"])[1]}
        for read in (*READS, VOLUMES_READ, *EXTRA_READS)
        if (part := parts.get(read.key)) and part.get("reason") and part["reason"] != "not_read"
    ]
    read_certificates = raw.get("certificates") or {}
    if certificates is None and all(isinstance(read_certificates.get(r.key), list) for r in CERTIFICATE_READS):
        # A warning, so that nothing tracked is taken for gone (``clean_entity_types``).
        warnings.append({"scope": name, "path": "certificates", "status": None, "message": CERTIFICATES_NOT_JOINED})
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
            "health_read": bool(local_id) and "values" in nodes[local_id],
            "certificates_complete": certificates is not None,
            "certificates": len(certificates or []),
            "certificates_tracked": sum(bool(c["tracked"]) for c in certificates or []),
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
        **({"certificates": certificates, "_unmatched_profiles": unmatched_profiles(raw)}
           if certificates is not None else {}),
        # Keep the collector's allow-listed objects, never raw response bodies
        # or exception details. A failed read remains None, not an empty list.
        "bigip": {read.key: raw[read.key] for read in (*READS, VOLUMES_READ) if read.key in raw},
    }
