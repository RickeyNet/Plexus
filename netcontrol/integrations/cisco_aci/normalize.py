"""Build a fabric inventory view with APIC runtime observations and health scores."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime

from netcontrol.integrations.meraki.normalize import SCHEMA_VERSION, _layout, kv_section
from netcontrol.integrations.software.versions import aci_version, reported_build

from . import PROVIDER, availability, forwarding, metrics
from .model import FABRIC_ROUTING_PROFILE, FIELDS, attachment, segments
from .source import failure

_PLATFORMS = {"controller": "aci-apic", "leaf": "aci-switch", "spine": "aci-switch"}


def _versions(raw: dict) -> dict:
    """Only use a unique running image under the same node and of the right class."""
    by_node: dict[str, dict] = defaultdict(dict)
    for name in ("firmwareCtrlrRunning", "firmwareRunning", "topSystem"):
        for row in raw[name] or []:
            key = "/".join(row["dn"].split("/")[:3])
            by_node[key].setdefault(name, []).append(row)
    return by_node


def _device(row: dict, details: dict) -> dict:
    dn, role = row["dn"], row["role"]
    platform = _PLATFORMS.get(role)
    running = "firmwareCtrlrRunning" if role == "controller" else "firmwareRunning"
    evidence = {}
    conflict = False
    if platform:
        for name in (running, "topSystem", "fabricNode"):
            matches = [row] if name == "fabricNode" else details.get(name, [])
            if not matches:
                continue
            image = matches[0]
            if len(matches) != 1 or any(
                image.get(key) and row.get(key) and image[key] != row[key] for key in ("role", "serial")
            ):
                conflict = True
                continue
            if build := reported_build(image.get("version")):
                evidence[name] = build
    version = next(iter(evidence.values()), "")
    if platform:
        conflict = conflict or len({aci_version(platform, value) or value for value in evidence.values()}) > 1
    section = kv_section("Cisco ACI", [
        ("Role", role), ("Version", version), ("Version source", next(iter(evidence), "")),
        ("Version conflict", "Check node identity and builds" if conflict else ""),
        *((name, build) for name, build in evidence.items() if conflict),
        ("Fabric membership", row.get("fabricSt")),
    ])
    return {
        "id": dn, "site": dn.rsplit("/", 1)[0], "label": row.get("name") or dn,
        "kind": "switch" if platform == "aci-switch" else "appliance" if platform else "other",
        "role": role, "platform": platform, "model": row.get("model", ""), "serial": row.get("serial", ""),
        "fabric_ip": row.get("address", "").strip(),
        "version": version, "version_evidence": evidence, "version_conflict": conflict,
        "status": "unknown", "sections": [section] if section else [],
    }


def _external(raw: dict) -> tuple[list[dict], list[dict]]:
    visible = {
        name: {row["dn"] for row in raw[name] or []}
        for name in ("fabricNode", "fabricPathEp", "l3extLNodeP", "l3extLIfP", "l2extLIfP")
    }
    connections = []
    routing_subnets = []
    for name in FIELDS:
        if not name.startswith(("l2ext", "l3ext")):
            continue
        for row in raw[name] or []:
            parts = segments(row["dn"])
            entry = {**row, "class": name, "parent": "/".join(parts[:-1])}
            if name == "l3extSubnet" and FABRIC_ROUTING_PROFILE.fullmatch(entry["parent"]):
                routing_subnets.append(entry)
                continue
            entry["out"] = "/".join(parts[:3])
            if relation := attachment(name, row):
                owner, target = relation
                entry["target_class"] = target
                if row.get("state") != "formed":
                    entry["unresolved"] = "not_formed"
                elif entry["parent"] not in visible[owner]:
                    entry["unresolved"] = "parent_not_visible"
                elif row.get("tDn") not in visible[target]:
                    entry["unresolved"] = "target_not_visible"
                else:
                    entry["target"] = row["tDn"]
            connections.append(entry)
    return connections, routing_subnets


def build_snapshot(raw: dict, inventory=None) -> dict:
    """Scoped to one fabric. Keep parallel links and logical paths distinct."""
    versions = _versions(raw)
    nodes = {row["dn"]: _device(row, versions.get(row["dn"], {})) for row in raw["fabricNode"]}
    counts = Counter(node["site"] for node in nodes.values())
    sites = [
        {"id": pod, "name": pod.split("/")[-1], "device_count": counts[pod], "status": "unknown",
         "vpn_mode": "", "tags": [], "sections": []}
        for pod in sorted(set(counts) | {row["dn"] for row in raw["fabricPod"] or []})
    ]
    links = []
    for row in raw["fabricLink"] or []:
        pod = "/".join(row["dn"].split("/")[:2])
        a, b = (f"{pod}/node-{row.get(key, '')}" for key in ("n1", "n2"))
        if a not in nodes or b not in nodes:
            continue
        links.append({
            "id": row["dn"], "kind": "fabric", "a": a, "b": b, "label": "Fabric link",
            "a_port": _port(row, "1"), "b_port": _port(row, "2"), "sections": [],
        })
    external, routing_subnets = _external(raw)
    ports = availability.port_states(raw)
    connections = availability.qualify(raw, nodes, links, versions, external, ports)
    forwarding.attach(raw, nodes, links, sites, external, ports[0])
    _layout(sites, nodes, [{**link, "kind": "lan"} for link in links])
    return {
        "schema": SCHEMA_VERSION, "provider": PROVIDER, "generated_at": datetime.now(UTC).isoformat(),
        "org": {"id": "", "name": raw.get("name") or raw["binding"]["domain"]},
        "summary": {"sites": len(sites), "devices": sum(counts.values()), "links": len(links), "complete": raw["complete"]},
        "collection": {
            "parts": raw["parts"], "stats": raw["stats"],
            "errors": [
                {**e, "scope": "Cisco ACI", "path": e["class"], "message": failure(e["reason"], e["class"])[1]}
                for e in raw["errors"]
            ],
        },
        "sites": sites, "nodes": list(nodes.values()), "edges": links, "external": external,
        "fabric_routing_subnets": routing_subnets,
        "aci_connections": connections, "aci_health": metrics.entity_values(raw),
        "fabric": {name: raw.get(name) for name in FIELDS
                   if not name.startswith(("l2ext", "l3ext")) and name not in ("healthInst", "fabricHealthTotal")},
    }


def _port(row: dict, end: str) -> str:
    slot, port, sub = (row.get(key + end) for key in ("s", "p", "sp"))
    if not slot or not port:
        return ""
    return f"eth{slot}/{port}" + (f"/{sub}" if sub and sub != "0" else "")
