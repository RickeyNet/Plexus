"""Turn the read-only BIG-IP collection into devices, HA links and services."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.bigip.availability import device_role, ha_block, services
from netcontrol.integrations.bigip.collector import READS, VOLUMES_READ, is_true
from netcontrol.integrations.bigip.source import PROVIDER, failure
from netcontrol.integrations.meraki.normalize import (
    SCHEMA_VERSION,
    InventoryIndex,
    _inventory_ref,
    _layout,
    _worst,
    kv_section,
)


def build_snapshot(raw: dict, inventory: InventoryIndex | None = None) -> dict[str, Any]:
    name = raw.get("name") or "F5 BIG-IP"
    source = raw.get("source") or {}
    nodes: dict[str, dict] = {}
    devices: dict[str, str] = {}
    local_id = ""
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
    statuses = [n["status"] for n in nodes.values()]
    sites: list[dict] = [{
        "id": "bigip", "name": name, "tags": [], "vpn_mode": "", "device_count": len(nodes),
        "status": _worst(statuses), "sections": [],
    }]
    _layout(sites, nodes, [])
    # An offline appliance cannot report the health of its applications.
    reporting = bool(local_id) and nodes[local_id]["status"] not in ("offline", "alerting")
    monitored = services(raw, local_id) if reporting else []
    ha = ha_block(raw, devices, local_id) if local_id else {}
    pools = raw.get("pools") or []
    expected = len(raw.get("virtual_servers") or []) + len(pools) + sum(len(p.get("members") or []) for p in pools)
    parts = raw.get("parts") or {}
    warnings = [
        {"scope": name, "path": read.label, "status": None, "message": failure(part["reason"])[1]}
        for read in (*READS, VOLUMES_READ)
        if (part := parts.get(read.key)) and part.get("reason") and part["reason"] != "not_read"
    ]
    return {
        "schema": SCHEMA_VERSION,
        "provider": PROVIDER,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "org": {"name": name, "id": str(source.get("chassisId") or ""), "url": raw.get("address") or ""},
        "summary": {
            "sites": len(sites), "devices": len(nodes), "devices_by_kind": {"appliance": len(nodes)},
            "devices_by_status": dict(Counter(statuses)),
            "inventory_matches": sum(bool(n.get("inventory")) for n in nodes.values()),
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
        "edges": [],
        "ha": ha,
        "services": monitored,
        # Keep the collector's allow-listed objects, never raw response bodies
        # or exception details. A failed read remains None, not an empty list.
        "bigip": {read.key: raw[read.key] for read in (*READS, VOLUMES_READ) if read.key in raw},
    }
