"""Project installed IPv4 routes and the active centralized data policy for Path Mode."""

from __future__ import annotations

import re
from ipaddress import IPv4Address, IPv4Network
from typing import Any

from netcontrol.integrations.meraki.forwarding import interface, new_block, route
from netcontrol.integrations.meraki.normalize import table_section

from .client import CiscoSdwanApiError


def _require(valid: object) -> None:
    if not valid:
        raise CiscoSdwanApiError("Incomplete Manager forwarding data")


def _text(value: Any) -> str:
    _require(isinstance(value, str) and value.strip() and len(value) <= 256)
    return value.strip()


def _number(value: Any, maximum: int) -> int:
    _require(type(value) in (str, int) and re.fullmatch("[0-9]{1,10}", str(value)) and int(value) <= maximum)
    return int(value)


def _objects(value: Any) -> list[dict]:
    _require(isinstance(value, list) and all(isinstance(entry, dict) for entry in value))
    return value


def _object(value: Any) -> dict:
    _require(isinstance(value, dict) and "error" not in value and "errors" not in value)
    return value


def _prefix(value: Any) -> str:
    try:
        return str(IPv4Network(_text(value)))
    except ValueError:
        raise CiscoSdwanApiError("Invalid Manager IPv4 prefix") from None


def installed(rows: list, address: str) -> list[dict]:
    """The IP table reflects control policy and route selection, unlike received advertisements."""
    routes = []
    for row in _objects(rows):
        _require(row.get("vdevice-name") == address and not ("error" in row or "errors" in row))
        if row.get("address-family") == "ipv6":
            continue
        _require(row.get("address-family") == "ipv4")
        vpn = _number(row.get("vpn-id"), 65535)
        if vpn == 512 or vpn > 65530:
            continue
        status = set(_text(row.get("rstatus")).split())
        # Never skip an unfamiliar status and thereby authorize a broader default.
        _require({"F", "S"} <= status and not status - {"F", "S", "B"})
        protocol = _text(row.get("protocol")).lower()
        name = _text(row["nexthop-ifname"]) if row.get("nexthop-ifname") else ""
        entry = route(_prefix(row.get("prefix")), "unknown", vrf=str(vpn), interface=name, source="Manager IP table")
        if protocol == "connected" and name and entry["prefix"] != "0.0.0.0/0":
            entry["kind"] = "connected"
        elif protocol == "omp" and row.get("nexthop-type") == "ipv4-indirect":
            try:
                peer = str(IPv4Address(_text(row.get("ip"))))
            except ValueError:
                raise CiscoSdwanApiError("Invalid Manager route peer") from None
            entry.update(kind="omp", system_ip=peer, color=_text(row.get("color")), encap=_text(row.get("encap")))
        elif protocol == "static" and row.get("nexthop-type") == "ipv4" and name and vpn == 0:
            try:
                hop = IPv4Address(_text(row.get("nexthop-addr")))
            except ValueError:
                raise CiscoSdwanApiError("Invalid Manager next hop") from None
            if not hop.is_unspecified and name.lower() not in ("null0", "discard"):
                entry.update(kind="transport", next_hop=str(hop))
        routes.append(entry)
    return routes


def attach(node: dict, routes: list[dict], peers: dict[str, str]) -> None:
    """Only connected service subnets are picks. A TLOC is local to one Manager."""
    block = node["forwarding"] = new_block()
    block["sdwan"] = True
    local, overlay = [], []
    for original in routes:
        entry = original.copy()
        prefix, vpn, name = entry["prefix"], entry["vrf"], entry["interface"]
        if entry["kind"] == "connected" and vpn != "0":
            local.append([prefix, name, f"VPN {vpn}"])
            block["interfaces"].append(interface(name, "lan", cidr=prefix, vrf=vpn))
        elif entry["kind"] == "omp":
            entry["peer"] = {"org_node": peers.get(entry["system_ip"], "")}
            overlay.append([vpn, prefix, entry["system_ip"], entry["color"], entry["encap"]])
        block["routes"].append(entry)
    for section in (
        table_section("Connected subnets", ["Subnet", "Interface", "Zone"], local),
        table_section("Installed OMP routes", ["VPN", "Prefix", "Peer system IP", "Color", "Encapsulation"], overlay),
    ):
        if section:
            node["sections"].append(section)


def active(rows: list) -> list[dict]:
    """An unreadable activation flag, competing policies or CLI policy is not an empty policy."""
    selected = []
    for row in _objects(rows):
        _require(type(row.get("isPolicyActivated")) is bool)
        if row["isPolicyActivated"]:
            selected.append(row)
    _require(len(selected) <= 1)
    if not selected:
        return []
    policy = selected[0]
    body = _object(policy.get("policyDefinition"))
    _require(policy.get("policyType") == "feature" and body.get("assembly"))
    bindings = []
    for part in _objects(body.get("assembly")):
        # Control and membership determine the routes already installed on each edge.
        if part.get("type") in ("control", "vpnMembershipGroup", "cflowd"):
            continue
        _require(part.get("type") == "data" and part.get("entries"))
        for entry in _objects(part["entries"]):
            _require(entry.get("direction") in ("service", "tunnel", "all"))
            _require(set(entry) == {"siteLists", "vpnLists", "direction"})
            for key in ("siteLists", "vpnLists"):
                _require(isinstance(entry[key], list) and entry[key])
            bindings.append({
                "id": _text(part.get("definitionId")), "direction": entry["direction"],
                "sites": [_text(ref) for ref in entry["siteLists"]],
                "vpns": [_text(ref) for ref in entry["vpnLists"]],
            })
    return bindings


def _lists(rows: list, refs: set[str], field: str, maximum: int = 0) -> dict:
    result: dict[str, list] = {}
    for row in _objects(rows):
        key = _text(row.get("listId"))
        if key not in refs:
            continue
        _require(key not in result)
        entries = result[key] = []
        for entry in _objects(row.get("entries")):
            _require(set(entry) == {field})
            if not maximum:
                entries.append(_prefix(entry[field]))
                continue
            ends = str(entry[field]).split("-")
            _require(len(ends) <= 2)
            low, high = _number(ends[0], maximum), _number(ends[-1], maximum)
            _require(low <= high)
            entries.append([low, high])
    return result


def _sequence(row: dict, prefixes: dict) -> dict:
    seq = _number(row.get("sequenceId"), 2**32 - 1)
    rule: dict[str, Any] = {"sequence": seq, "action": "unknown"}
    if row.get("sequenceType") != "data" or row.get("sequenceIpType") != "ipv4":
        return rule
    match = _object(row.get("match"))
    _require(set(match) == {"entries"})
    for entry in _objects(match["entries"]):
        field = _text(entry.get("field"))
        if field in rule or set(entry) != {"field", "ref" if field.endswith("List") else "value"}:
            return rule
        if field in ("sourceIp", "destinationIp"):
            rule[field] = [_prefix(entry["value"])]
        elif field in ("sourceDataPrefixList", "destinationDataPrefixList"):
            ref = _text(entry["ref"])
            if not prefixes.get(ref):
                return rule
            rule[field] = ref
        elif field == "protocol" and str(entry["value"]) in ("6", "17", "1", "tcp", "udp", "icmp"):
            rule[field] = str(entry["value"])
        elif field in ("sourcePort", "destinationPort"):
            value = str(entry["value"])
            _require(len(value) <= 256)
            for span in value.split(","):
                ends = span.split("-")
                _require(len(ends) <= 2 and _number(ends[0], 65535) <= _number(ends[-1], 65535))
            rule[field] = value
        else:
            return rule  # An unmodelled match can never become a wildcard permit or deny.
    action = row.get("baseAction")
    if action not in ("accept", "drop"):
        return rule
    for extra in _objects(row.get("actions")):
        if extra.get("type") in ("count", "log"):
            continue
        if action == "accept" and extra.get("type") == "nat" and extra.get("parameter") == {
            "field": "useVpn", "value": "0",
        }:
            action = "internet"
        else:
            return rule
    rule["action"] = action
    return rule


def centralized(bindings: list[dict], lists: dict, definitions: dict) -> dict:
    """Keep shared lists and ordered sequences once per snapshot, without raw templates."""
    sites = _lists(lists["site"], {ref for b in bindings for ref in b["sites"]}, "siteId", 2**32 - 1)
    vpns = _lists(lists["vpn"], {ref for b in bindings for ref in b["vpns"]}, "vpn", 65535)
    referenced = {
        _text(entry.get("ref"))
        for definition in definitions.values()
        for rule in _objects(_object(definition).get("sequences"))
        for entry in _objects(_object(rule.get("match")).get("entries"))
        if entry.get("field") in ("sourceDataPrefixList", "destinationDataPrefixList")
    }
    prefixes = _lists(lists["dataprefix"], referenced, "ipPrefix")
    policies: dict[str, dict] = {}
    for binding in bindings:
        _require(all(sites.get(key) for key in binding["sites"]) and all(vpns.get(key) for key in binding["vpns"]))
        key = binding["id"]
        if key in policies:
            continue
        definition = _object(definitions.get(key))
        _require(definition.get("definitionId") == key and definition.get("type") == "data")
        default = _object(definition.get("defaultAction"))
        _require(default in ({"type": "accept"}, {"type": "drop"}))
        rules = [_sequence(row, prefixes) for row in _objects(definition.get("sequences"))]
        _require(len({rule["sequence"] for rule in rules}) == len(rules))
        policies[key] = {
            "name": _text(definition.get("name")), "default": default["type"],
            "rules": sorted(rules, key=lambda rule: rule["sequence"]),
        }
    return {"bindings": bindings, "policies": policies, "sites": sites, "vpns": vpns, "prefixes": prefixes}
