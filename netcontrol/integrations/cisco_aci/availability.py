"""Qualify APIC observations within one collection, before tracking changes."""

from __future__ import annotations

import re
from collections import defaultdict

_MEMBERSHIP = {"active": "up", "inactive": "down", "discovering": "degraded"}
_SYSTEM = {
    "in-service": "up", "out-of-service": "down", "requesting-tep": "degraded",
    "downloading-boot-script": "degraded", "downloading-firmware": "degraded", "invalid-ver": "degraded",
}
_FITNESS_WARNINGS = {
    "data-layer-synchronization-in-progress", "data-layer-partially-diverged", "data-layer-entirely-diverged",
    "data-layer-partially-degraded-leadership", "data-layer-entirely-degraded-leadership",
}
_BGP = {
    "established": "up", "idle": "down", "error": "down", "active": "degraded", "connect": "degraded",
    "open-sent": "degraded", "open-confirm": "degraded", "closing": "degraded",
}
_OSPF = {
    "full": "up", "down": "down", "attempt": "degraded", "initializing": "degraded",
    "exstart": "degraded", "exchange": "degraded", "loading": "degraded",
}
_PORT = {"up": "up", "down": "down", "link-up": "degraded"}
_NODE_STATUS = {"up": "online", "down": "offline", "degraded": "alerting", "unknown": "unknown"}
_EDGE_STATUS = {"up": "reachable", "down": "unreachable", "degraded": "degraded", "unknown": "unknown"}
SINGLE_PORT = re.compile(r"(topology/pod-\d+)/paths-(\d+)/pathep-\[(eth\d+/\d+(?:/\d+)?)\]")


def _switch(node: dict, systems: list[dict]) -> str:
    membership = _MEMBERSHIP.get(node.get("fabricSt", ""))
    if not membership:
        return "unknown"
    if not systems:
        return membership
    system = systems[0]
    if len(systems) != 1 or system["dn"] != node["dn"] + "/sys" or any(
        node.get(k) and system.get(k) and node[k] != system[k] for k in ("serial", "role")
    ):
        return "unknown"
    runtime = _SYSTEM.get(system.get("state", ""))
    if not runtime or {membership, runtime} == {"up", "down"}:
        return "unknown"
    return next(state for state in ("down", "degraded", "up") if state in (membership, runtime))


def _controller(views: list[dict]) -> str:
    """An observer's own identity is in the DN; the member it sees is in the attributes."""
    if not views or any(
        v.get("adminSt") != "in-service" or v.get("apicMode") not in ("active", "standby") for v in views
    ):
        return "unknown"
    reports = {v.get("operSt") for v in views}
    if reports == {"unavailable"} and len({v["dn"].split("/av/")[0] for v in views}) >= 2:
        return "down"
    if reports == {"available"}:
        return "degraded" if any(v.get("health") in _FITNESS_WARNINGS for v in views) else "up"
    return "unknown"


def port_states(raw: dict) -> tuple[dict[str, str], set[str]]:
    runtime = {r["dn"]: r for r in raw["ethpmPhysIf"] or []}
    shutdown = {"admin-down", "channel-admin-down", "administratively-down"}
    disabled = {
        dn.removesuffix("/phys") for dn, reading in runtime.items()
        if reading.get("operStQual") in shutdown or reading.get("operSt") in shutdown
    }
    states = {}
    for port in raw["l1PhysIf"] or []:
        dn = port["dn"]
        if port.get("adminSt") == "down":
            disabled.add(dn)
        if dn in disabled or port.get("adminSt") != "up" or not dn.endswith(f"/phys-[{port.get('id')}]"):
            continue
        reading = runtime.get(dn + "/phys", {})
        states[dn] = _PORT.get(reading.get("operSt", ""), "unknown")
    return states, disabled


def _link(row: dict, ends: list[str]) -> str:
    # A deliberately disabled peer can drop carrier at the other end.
    if "unknown" in ends:
        return "unknown"
    if "down" in ends:
        return "down"
    wiring = row.get("wiringIssues")
    if "degraded" in ends or row.get("linkState") == "invalid" or wiring not in (None, "", "none", "unknown"):
        return "degraded"
    return "up" if row.get("linkState") == "ok" and wiring == "none" else "unknown"


def qualify(raw: dict, nodes: dict, links: list[dict], systems: dict, external: list[dict],
            port_evidence: tuple[dict[str, str], set[str]]) -> list[dict]:
    """Set map statuses and return non-map runtime connections, keyed by their full DNs."""
    observers = {dn for dn, n in nodes.items() if n["role"] == "controller"}
    views: dict[str, list[dict]] = defaultdict(list)
    for view in raw["infraWiNode"] or []:
        observer, sep, member = view["dn"].partition("/av/")
        if observer in observers and sep and member == f"node-{view.get('id')}":
            views[f"topology/pod-{view.get('podId')}/{member}"].append(view)
    switches = set()
    for row in raw["fabricNode"]:
        dn = row["dn"]
        node = nodes[dn]
        if row["role"] == "controller":
            state = _controller(views[dn])
            evidence = [f"{v.get('adminSt')}/{v.get('operSt')}/{v.get('health')}" for v in views[dn]]
        elif row["role"] in ("leaf", "spine"):
            runtime = systems.get(dn, {}).get("topSystem", [])
            state = _switch(row, runtime)
            evidence = [row.get("fabricSt", ""), *(s.get("state", "") for s in runtime)]
            if row.get("fabricSt") in _MEMBERSHIP:
                switches.add(dn)
        else:
            continue
        node.update(status=_NODE_STATUS[state], raw_status=", ".join(evidence) or "unknown")

    ports, disabled = port_evidence
    by_id = {row["dn"]: row for row in raw["fabricLink"] or []}
    for link in links:
        row = by_id[link["id"]]
        ends = [
            ports.get(f"{link[k]}/sys/phys-[{link[k + '_port']}]", "unknown") if link[k] in switches else "unknown"
            for k in ("a", "b")
        ]
        link.update(status=_EDGE_STATUS[_link(row, ends)], raw_status=", ".join([
            row.get("linkState", ""), row.get("wiringIssues", ""), *ends,
        ]))

    connections = {}

    def add(owner: str, kind: str, dn: str, label: str, state: str, status: str) -> None:
        if owner not in nodes or nodes[owner]["role"] not in ("leaf", "spine"):
            return
        connections[dn] = {
            "entity_type": kind, "entity_id": dn, "name": f"{nodes[owner]['label']}: {label}",
            "state": state if owner in switches else "unknown", "raw_status": status,
            "site": nodes[owner]["site"].split("/")[-1], "meta": {"b" if kind == "uplink" else "a": owner},
        }

    for attachment in external:
        # A resolved policy is not reachability. Follow only a single physical
        # port; never guess a member of a protected pair or port channel.
        target = attachment.get("target", "")
        if match := SINGLE_PORT.fullmatch(target):
            pod, number, port = match.groups()
            owner = f"{pod}/node-{number}"
            state = ports.get(f"{owner}/sys/phys-[{port}]", "unknown")
            add(owner, "uplink", target, f"External {port}", state, state)
    for family, label, states in (
        ("tunnelIf", "Tunnel", {"up": "up", "down": "down"}),
        ("bgpPeerEntry", "BGP", _BGP), ("ospfAdjEp", "OSPF", _OSPF),
    ):
        for row in raw[family] or []:
            dn = row["dn"]
            owner = dn.partition("/sys/")[0]
            status = row.get("operSt", "")
            state = states.get(status, "unknown")
            tunnel = family == "tunnelIf"
            if tunnel and row.get("adminSt") != "up":
                state = "unknown"
            if family == "ospfAdjEp" and (iface := re.search(r"/if-\[(eth\d+/\d+(?:/\d+)?)\]/adj-", dn)):
                if f"{owner}/sys/phys-[{iface[1]}]" in disabled:
                    state = "unknown"
            peer = row.get("addr") or row.get("peerIp") or row.get("id") or dn
            add(owner, "tunnel" if tunnel else "peering", dn, f"{label} {peer}", state, status)
    return list(connections.values())
