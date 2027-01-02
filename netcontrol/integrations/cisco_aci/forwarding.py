"""APIC application groups and external connections on the map, scoped to one snapshot."""

from __future__ import annotations

import ipaddress
from collections import Counter, defaultdict

from netcontrol.integrations.meraki.normalize import kv_section, table_section

from .availability import SINGLE_PORT
from .model import EPG, segments


def attach(raw: dict, nodes: dict, links: list, sites: list, external: list, ports: dict) -> None:
    """One node per group or Out, one edge per attachment, not one per client.

    Keep even an unplaced address on its group. It cannot then fall through
    to a broader external policy prefix or a configured static binding.
    """
    children: dict[tuple[str, str], list] = defaultdict(list)
    for name in ("fvRsCons", "fvRsProv", "fvCEp", "fvIp", "fvRsCEpToPathEp", "fvRsPathAtt"):
        for row in raw.get(name) or []:
            children[name, row["parent"]].append(row)
    paths = {r["dn"]: r["name"] for r in raw["fabricPathEp"] or []}
    tenants = {r["dn"]: r.get("name") for r in raw.get("fvTenant") or []}
    groups = {r["dn"] for r in raw.get("fvAEPg") or [] if EPG.fullmatch(r["dn"])}
    by_out: dict[str, list] = defaultdict(list)
    for entry in external:
        by_out[entry["out"]].append(entry)
    seen_sites = set()

    def node(dn: str, kind: str, role: str) -> dict:
        tenant = "/".join(dn.split("/")[:2])
        if tenant not in seen_sites:
            seen_sites.add(tenant)
            sites.append({"id": tenant, "name": tenants.get(tenant) or tenant, "device_count": 0,
                          "status": "unknown", "vpn_mode": "none", "tags": [], "sections": []})
        details = [("Object", dn)]
        for owner in [dn, *(e["dn"] for e in by_out.get(dn, []) if e["class"].endswith("InstP"))]:
            for name, label in (("fvRsCons", "Consumes"), ("fvRsProv", "Provides")):
                for row in children[name, owner]:
                    details.append((label, f"{owner} → {row.get('tDn') or 'unresolved'} ({row.get('state', '?')})"))
        label = dn.split("/")[-1].partition("-")[2]
        nodes[dn] = {
            "id": dn, "site": tenant, "kind": kind, "role": role, "label": f"{role} {label}",
            "status": "unknown", "sections": [kv_section("Cisco ACI", details)],
        }
        return nodes[dn]

    def connect(owner: str, target: str, label: str) -> str:
        """Show both members of a logical pair, but only trace a verified port."""
        if target not in paths:
            return ""
        parts = segments(target)
        pod = "/".join(parts[:2])
        single = SINGLE_PORT.fullmatch(target)
        for number in parts[2].split("-")[1:]:
            leaf = f"{pod}/node-{number}"
            if nodes.get(leaf, {}).get("role") != "leaf":
                continue
            port = paths[target]
            state = ports.get(f"{leaf}/sys/phys-[{port}]") if single else None
            edge = f"{owner}/[{target}]/node-{number}"
            links.append({
                "id": edge, "a": owner, "b": leaf, "b_port": port, "kind": "aci-attachment",
                "label": label if single else f"{label} (logical path)", "sections": [],
                "status": {"up": "reachable", "down": "unreachable"}.get(state or "", "unknown"),
            })
            if single:
                return edge
        return ""

    for group in sorted(groups):
        epg = node(group, "epg", "EPG")
        clients = children["fvCEp", group]
        learned: Counter[str] = Counter()
        bindings = {r.get("tDn", "") for r in children["fvRsPathAtt", group] if r.get("state") == "formed"}
        addresses = []
        for client in clients:
            dn = client["dn"]
            targets = {r.get("tDn", "") if r.get("state") == "formed" else ""
                       for r in children["fvRsCEpToPathEp", dn]}
            learned.update(targets)
            for row in children["fvIp", dn]:
                try:
                    addr = str(ipaddress.ip_address(row.get("addr", "")))
                except ValueError:
                    continue
                addresses.append([addr, client.get("mac", ""), ", ".join(sorted(targets)) or "Unresolved"])
        edges = {}
        for target in sorted(set(learned) | bindings):
            labels = []
            if target in learned:
                labels.append(f"{learned[target]} learned")
            if target in bindings:
                labels.append("static binding")
            edges[target] = connect(group, target, ", ".join(labels))
        epg["forwarding"] = {"aci": group, "attachments": edges}
        if table := table_section("ACI endpoints", ["Address", "MAC", "Learned path"], addresses):
            epg["sections"].append(table)

    for out, rows in by_out.items():
        role = next((e["class"] for e in rows if e["dn"] == out), "")
        if role not in ("l3extOut", "l2extOut"):
            continue
        connection = node(out, "aci_out", "L3Out" if role == "l3extOut" else "L2Out")
        graph_edges = {}
        for row in rows:
            if row.get("target_class") == "fabricPathEp" and row.get("target"):
                target = row["target"]
                if target not in graph_edges:
                    graph_edges[target] = connect(out, target, connection["role"])
        connection["forwarding"] = {"aci": out, "attachments": graph_edges}
        if table := table_section("External policy", ["Group", "Prefix", "Scope"], [
            [r["parent"], r["ip"], r.get("scope")] for r in rows if r["class"] == "l3extSubnet"
        ]):
            connection["sections"].append(table)
