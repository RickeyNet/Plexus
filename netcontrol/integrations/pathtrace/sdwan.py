"""Cisco SD-WAN decisions shared by the live and exported path tracer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .model import (
    BLOCKED,
    FULL,
    LINK,
    NONE,
    OK,
    POLICY,
    ROUTE,
    UNKNOWN,
    Network,
    cover,
    item,
    longest_route,
    ports_match,
    protocol_match,
    show,
)

if TYPE_CHECKING:
    from .engine import Flow


def service_vpn(routes: list[dict], address: Network) -> str:
    """A picked router does not distinguish overlapping service VPNs on it."""
    vpn = ""
    covered = False
    for route in routes:
        if route["kind"] != "connected" or route["vrf"] == "0":
            continue
        match = cover([route["prefix"]], address)
        if match == NONE:
            continue
        # Even a smaller subnet in another VPN makes part of this pick ambiguous.
        if vpn and vpn != route["vrf"]:
            return ""
        vpn = route["vrf"]
        covered |= match == FULL
    return vpn if covered else ""


def _includes(lists: dict, refs: list[str], number: int) -> bool:
    return any(low <= number <= high for ref in refs for low, high in lists[ref])


def _match(rule: dict, prefixes: dict, flow: Flow) -> int:
    checks = [
        protocol_match(rule.get("protocol"), flow.protocol),
        ports_match(rule.get("sourcePort"), flow.src_ports),
        ports_match(rule.get("destinationPort"), flow.dst_ports),
    ]
    for side, network in (("source", flow.src), ("destination", flow.dst)):
        if side + "Ip" in rule:
            checks.append(cover(rule[side + "Ip"], network))
        if ref := rule.get(side + "DataPrefixList"):
            checks.append(cover(prefixes[ref], network))
    return min(checks)


def policy(data: dict | None, site: str, vpn: str, direction: str, flow: Flow, items: list[dict]) -> str:
    """Stop at the first possible match. Unknown actions may change the next hop."""
    where = f"Centralized policy (site {site}, VPN {vpn}, from {direction})"
    if data is None or not site.isascii() or not site.isdecimal():
        items.append(item(POLICY, UNKNOWN, where, "The active policy or site assignment could not be read."))
        return ""
    applicable = {
        entry["id"] for entry in data["bindings"]
        if entry["direction"] in (direction, "all")
        and _includes(data["sites"], entry["sites"], int(site))
        and _includes(data["vpns"], entry["vpns"], int(vpn))
    }
    if not applicable:
        items.append(item(POLICY, OK, where, "No centralized data policy applies."))
        return "accept"
    if len(applicable) != 1:
        items.append(item(POLICY, UNKNOWN, where, "Several data policies apply; their order is unknown."))
        return ""
    selected = data["policies"][applicable.pop()]
    where += f": {selected['name']}"
    action, label, number = selected["default"], "Default action", None
    for rule in selected["rules"]:
        match = _match(rule, data["prefixes"], flow)
        if match == NONE:
            continue
        number = rule["sequence"]
        label = f"Sequence {number}"
        if match != FULL or rule["action"] == UNKNOWN:
            items.append(item(POLICY, UNKNOWN, where, f"{label} may apply, but its effect is uncertain.", number))
            return ""
        action = rule["action"]
        break
    if action == "drop":
        items.append(item(POLICY, BLOCKED, where, f"{label}: drop.", number))
        return ""
    text = "accept and use NAT in VPN 0" if action == "internet" else "accept"
    items.append(item(POLICY, OK, where, f"{label}: {text}.", number))
    return action


def lookup(routes: list[dict], vpn: str, destination: Network, items: list[dict]) -> dict | None:
    chosen, narrower = longest_route(routes, destination, vpn)
    where = f"Manager IP table, VPN {vpn}"
    if not chosen:
        items.append(item(ROUTE, UNKNOWN, where, f"No confirmed route covers {show(destination)}."))
        return None
    if narrower or any(
        r["vrf"] == vpn and r["prefix"] == chosen["prefix"] and r != chosen for r in routes
    ):
        items.append(item(ROUTE, UNKNOWN, where, f"Several paths may carry traffic to {show(destination)}."))
        return None
    return chosen


def tunnel(route: dict, links: list[dict], items: list[dict]) -> dict | None:
    """The installed TLOC names the *remote* color. A reverse link proves nothing."""
    candidates = [
        edge for edge in links if edge.get("target_interface") == route["color"]
        and edge.get("encap") == route["encap"]
    ]
    where = f"BFD to {route['system_ip']} ({route['color']}, {route['encap']})"
    if len(candidates) != 1 or candidates[0].get("status") not in ("reachable", "unreachable"):
        items.append(item(LINK, UNKNOWN, where, "No unique directed tunnel with a known state."))
        return None
    edge = candidates[0]
    if edge["status"] == "unreachable":
        items.append(item(LINK, BLOCKED, where, "Manager reports this direction down."))
        return None
    items.append(item(LINK, OK, where, f"Up from {edge['source_interface']} to {route['color']}."))
    return edge
