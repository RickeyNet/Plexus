"""The forwarding block of a BIG-IP, for the topology map and path trace.

Built from one pass (``collector.collect_bigip``) and its network reads
(``collector.collect_network``): the self addresses are the interfaces, by
VLAN; their subnets and the static routes are the route table; each virtual
server is a destination translation to a pool member that is up, a rule of
the rule set ``RULE_SET`` and, with source address translation, a source
translation. The schema is ``netcontrol.integrations.meraki.forwarding``.

How a BIG-IP decides, and how that is written down
--------------------------------------------------
A BIG-IP takes only what a virtual server listens for and drops the rest,
so ``RULE_SET`` ends in a deny. The most specific listener wins (the longest
destination mask, then the longest source mask, then a port before any
port), so the virtual servers are written in that order. A virtual server
that is disabled, rejects, or has no member left still owns its address:
its traffic is refused and does not fall to a wider listener.

The rule of a virtual server that translates matches only a flow that
virtual server translated (``translated_by``): a flow sent straight to a
member's address is not let through by it.

What is not known is never guessed
----------------------------------
A virtual server with an iRule, a pool or member state that was not read, a
member no monitor checks, a SNAT pool that was not read, a translation Plexus
does not model or an address in another route domain gets an ``opaque`` rule
with the reasons in ``unresolved``: the trace then says it cannot be decided.

Pure (no I/O).
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from netcontrol.integrations.bigip.availability import services
from netcontrol.integrations.bigip.collector import is_true
from netcontrol.integrations.meraki.forwarding import (
    ANY,
    INTERFACE,
    canonical,
    interface,
    is_address,
    nat,
    new_block,
    note,
    policy_set,
    route,
    rule,
)

RULE_SET = "Virtual servers"
NAT_VIRTUAL_SERVER = "virtual_server"
NAT_AUTOMAP = "snat_automap"
NAT_SNAT_POOL = "snat_pool"
# What a BIG-IP may apply to a flow that no read covers.
NOT_READ = "Local traffic policies, packet filters and SNAT or NAT objects outside virtual servers"
ROUTES_NOT_READ = "Static routes and dynamic routing"
OTHER_ROUTE_DOMAINS = "Route domains other than 0"

_ROUTE_DOMAIN = re.compile(r"%(\d+)")
_MEMBER_PORT = re.compile(r"[:.](\d+)$")
_PROTOCOLS = {"tcp": "tcp", "udp": "udp", "any": ANY, "": ANY}
_DEFAULTS = {"default": "0.0.0.0/0", "default-inet6": "::/0"}
# Wildcard destinations in BIG-IP configuration, not local socket binds.
_WILDCARDS = {"any": str(ipaddress.IPv4Address(0)), "any6": str(ipaddress.IPv6Address(0))}
# The raw states (``availability.services``) of a member a person took out.
_NO_NEW_CONNECTIONS = ("disabled", "forced offline")


def _leaf(value: Any) -> str:
    """``/Partition/folder/name`` without its partition and folders."""
    return str(value or "").strip().rsplit("/", 1)[-1]


def _domain(text: str) -> tuple[str, bool]:
    """``text`` without its route domain (``%2``), and whether that is a
    route domain other than 0, whose addresses Plexus does not follow."""
    found = _ROUTE_DOMAIN.search(text)
    if not found:
        return text, False
    return _ROUTE_DOMAIN.sub("", text, count=1), found.group(1) != "0"


def _network(address: str, mask: Any) -> str:
    """The network of ``address`` under a mask written as an address
    (``255.255.255.0``), ``any`` or nothing (a host)."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return ""
    text = str(mask or "").strip().lower()
    if text in ("any", "any6"):
        prefix = 0
    elif not text:
        prefix = parsed.max_prefixlen
    else:
        try:
            prefix = bin(int(ipaddress.ip_address(text))).count("1")
        except ValueError:
            return ""
    return str(ipaddress.ip_network(f"{parsed}/{prefix}", strict=False))


def _prefix_length(cidr: str) -> int:
    return ipaddress.ip_network(cidr).prefixlen


# ── Interfaces and routes ────────────────────────────────────────────────────


def self_addresses(raw: dict) -> list[dict[str, Any]] | None:
    """The self addresses of route domain 0 as ``name``, ``vlan``, ``ip``,
    ``cidr`` and ``floating``, the fixed ones first; ``None`` when they were
    not read."""
    rows = (raw.get("network") or {}).get("self_ips")
    if rows is None:
        return None
    found = []
    for row in rows:
        text, foreign = _domain(str(row.get("address") or "").strip())
        ip = text.split("/", 1)[0]
        cidr = canonical(text)
        vlan = str(row.get("vlan") or "").strip()
        if foreign or not cidr or not is_address(ip) or not vlan:
            continue
        found.append({
            "name": str(row.get("fullPath") or row.get("name") or ip), "vlan": vlan, "ip": ip, "cidr": cidr,
            "floating": _word(row.get("floating")) in ("enabled", "true"),
        })
    return sorted(found, key=lambda item: item["floating"])


def _word(value: Any) -> str:
    return str(value if value is not None else "").strip().lower()


def has_other_route_domains(raw: dict) -> bool:
    rows = (raw.get("network") or {}).get("self_ips") or []
    return any(_domain(str(row.get("address") or ""))[1] for row in rows)


def static_routes(raw: dict) -> list[dict[str, Any]] | None:
    """The static routes of route domain 0 as ``name``, ``prefix``,
    ``gateway``, ``vlan`` and ``blackhole``; ``None`` when they were not
    read. A route to a pool of gateways is left out."""
    rows = (raw.get("network") or {}).get("routes")
    if rows is None:
        return None
    found = []
    for row in rows:
        text, foreign = _domain(str(row.get("network") or "").strip())
        prefix = _DEFAULTS.get(text.lower()) or canonical(text)
        gateway, far = _domain(str(row.get("gw") or "").strip())
        if foreign or far or not prefix:
            continue
        blackhole = is_true(row.get("blackhole"))
        vlan = str(row.get("tmInterface") or "").strip()
        if not blackhole and not is_address(gateway) and not vlan:
            continue
        found.append({
            "name": str(row.get("fullPath") or row.get("name") or prefix), "prefix": prefix,
            "gateway": gateway if is_address(gateway) else "", "vlan": vlan, "blackhole": blackhole,
        })
    return found


def _vlan_of(address: str, selfs: list[dict]) -> str:
    """The VLAN whose subnet holds ``address`` most narrowly."""
    if not is_address(address):
        return ""
    parsed = ipaddress.ip_address(address)
    best, longest = "", -1
    for item in selfs:
        network = ipaddress.ip_network(item["cidr"])
        if network.version == parsed.version and parsed in network and network.prefixlen > longest:
            best, longest = item["vlan"], network.prefixlen
    return best


def _egress_vlan(address: str, selfs: list[dict], routes: list[dict]) -> str:
    """The VLAN a packet for ``address`` leaves on: the one that holds it,
    else the one of the most specific static route to it."""
    direct = _vlan_of(address, selfs)
    if direct or not is_address(address):
        return direct
    parsed = ipaddress.ip_address(address)
    best: dict | None = None
    for item in routes:
        network = ipaddress.ip_network(item["prefix"])
        if network.version != parsed.version or parsed not in network or item["blackhole"]:
            continue
        if best is None or network.prefixlen > _prefix_length(best["prefix"]):
            best = item
    if best is None:
        return ""
    return best["vlan"] or _vlan_of(best["gateway"], selfs)


def _automap(address: str, selfs: list[dict], routes: list[dict]) -> str:
    """The address automap hides a source behind on the way to ``address``:
    a floating self address of the egress VLAN before a fixed one; the
    interface's own (``INTERFACE``) when the VLAN is not known."""
    vlan = _egress_vlan(address, selfs, routes)
    version = ipaddress.ip_address(address).version if is_address(address) else 4
    on_vlan = [s for s in selfs if s["vlan"] == vlan and ipaddress.ip_address(s["ip"]).version == version]
    floating = [s for s in on_vlan if s["floating"]]
    chosen = floating or on_vlan
    return f"{chosen[0]['ip']}/{ipaddress.ip_address(chosen[0]['ip']).max_prefixlen}" if chosen else INTERFACE


def gateways(raw: dict) -> list[tuple[str, str]]:
    """``(gateway address, VLAN)`` of every static route, each once: the
    routers the map links the device to."""
    selfs = self_addresses(raw) or []
    found: dict[str, str] = {}
    for item in static_routes(raw) or []:
        if item["gateway"] and not item["blackhole"]:
            found.setdefault(item["gateway"], item["vlan"] or _vlan_of(item["gateway"], selfs))
    return list(found.items())


# ── Virtual servers ──────────────────────────────────────────────────────────


def _listener(virtual: dict) -> dict[str, Any] | None:
    """What a virtual server listens for: ``dst`` and ``src`` (networks),
    ``port`` (``""``: any), ``protocol``, and ``doubts`` about them.
    ``None`` when its destination is no address."""
    text, foreign = _domain(_leaf(virtual.get("destination")))
    address, _, port = text.rpartition(":") if text.count(":") == 1 else text.rpartition(".")
    address = _WILDCARDS.get(address.lower(), address)
    dst = _network(address, virtual.get("mask"))
    if not dst:
        return None
    doubts: list[str] = []
    if foreign:
        doubts.append("a route domain other than 0")
    if port.lower() in ("0", "any"):
        port = ""
    elif not port.isdigit():
        doubts.append(f"port {port}")
        port = ""
    source, far = _domain(str(virtual.get("source") or "").strip())
    src = canonical(source) if source else ANY
    if far or not src:
        doubts.append("a route domain other than 0" if far else f"source {source}")
        src = ANY
    if src in ("0.0.0.0/0", "::/0"):
        src = ANY
    protocol = _PROTOCOLS.get(_word(virtual.get("ipProtocol")))
    if protocol is None:
        doubts.append(f"protocol {virtual.get('ipProtocol')}")
        protocol = ANY
    return {"dst": dst, "src": src, "port": port, "protocol": protocol, "doubts": doubts}


def _order(entry: dict) -> tuple:
    """Most specific first, as a BIG-IP picks a listener."""
    listener = entry["listener"]
    src = 0 if listener["src"] == ANY else _prefix_length(listener["src"])
    return (-_prefix_length(listener["dst"]), -src, 0 if listener["port"] else 1)


def _vlans(virtual: dict, names: list[str]) -> list[str] | None:
    """The VLANs a virtual server listens on; ``None`` for every one."""
    listed = [str(v) for v in virtual.get("vlans") or []]
    if is_true(virtual.get("vlansEnabled")):
        return listed
    if listed:
        return [name for name in names if name not in listed]
    return None


def _member(pool: dict, states: dict[str, dict]) -> tuple[dict | None, str, str]:
    """The member of ``pool`` a new connection goes to: ``(member, doubt,
    refusal)``. A member that is up before one whose state is not known
    (``doubt`` says so); none left is a ``refusal``."""
    path = pool["fullPath"]
    members = pool.get("members")
    if members is None:
        return None, f"the members of pool {path} (not read)", ""
    up: list[dict] = []
    maybe: list[dict | None] = []
    ranked = sorted(members, key=lambda m: -int(m["priorityGroup"]) if _is_int(m.get("priorityGroup")) else 0)
    for member in ranked:
        state = states.get(f"member:{path}:{member.get('fullPath')}")
        if state is not None and (state["raw_status"] in _NO_NEW_CONNECTIONS or state["status"] == "offline"):
            continue
        address, foreign = _domain(str(member.get("address") or "").strip())
        if foreign or not is_address(address):
            maybe.append(None)
            continue
        found = _MEMBER_PORT.search(str(member.get("name") or ""))
        item = {"address": address, "port": found.group(1) if found else "", "name": str(member.get("name") or address)}
        if state is not None and state["status"] == "online":
            up.append(item)
        else:
            # Not read, at its limit, or checked by no monitor.
            maybe.append(item)
    if up:
        return up[0], "", ""
    known = next((m for m in maybe if m is not None), None)
    if maybe:
        return known, f"the state of the members of pool {path} (not known)", ""
    return None, "", f"No member of pool {path} is up."


def _is_int(value: Any) -> bool:
    return str(value if value is not None else "").strip().lstrip("-").isdigit()


def _decide(virtual: dict, raw: dict, states: dict[str, dict], snat_pools: dict[str, list[str]] | None) -> dict | None:
    """One virtual server: its listener, the member it translates to
    (``member``), what it does with a flow (``action``, ``why``), its source
    translation (``snat``: ``""``, ``"automap"`` or an address) and the
    ``doubts`` that leave the flow undecided."""
    listener = _listener(virtual)
    path = str(virtual.get("fullPath") or "")
    if listener is None or not path:
        return None
    entry: dict[str, Any] = {
        "path": path, "listener": listener, "member": None, "action": "deny", "why": "", "snat": "",
        "doubts": list(listener["doubts"]), "keep_port": _word(virtual.get("translatePort")) == "disabled",
    }
    state = states.get(f"virtual:{path}") or {}
    if is_true(virtual.get("disabled")) or _word(virtual.get("enabled")) == "false" or state.get("raw_status") == "disabled":
        entry["why"] = "The virtual server is disabled."
        entry["doubts"] = []
        return entry
    if is_true(virtual.get("reject")):
        entry["why"] = "A reject virtual server: it refuses the traffic."
        entry["doubts"] = []
        return entry
    rules = [str(r) for r in virtual.get("rules") or []]
    if rules:
        entry["doubts"].append(f"iRule {', '.join(rules)}")
    pool_path = str(virtual.get("pool") or "")
    forwards = is_true(virtual.get("ipForward")) or is_true(virtual.get("l2Forward"))
    if pool_path:
        pools = raw.get("pools")
        pool = next((p for p in pools or [] if p.get("fullPath") == pool_path), None)
        if pool is None:
            entry["doubts"].append(f"pool {pool_path} (not read)")
        else:
            member, doubt, refusal = _member(pool, states)
            if refusal and not rules:
                entry["why"] = refusal
                entry["doubts"] = []
                return entry
            if doubt:
                entry["doubts"].append(doubt)
            if member is not None and _word(virtual.get("translateAddress")) == "disabled":
                entry["doubts"].append("the next hop of a pool member with address translation off")
            elif member is not None:
                entry["member"] = member
                entry["why"] = f"Pool {pool_path}, member {member['name']}."
            translation = virtual.get("sourceAddressTranslation") or {}
            kind = _word(translation.get("type"))
            if _word(pool.get("allowSnat")) == "no" or kind in ("", "none"):
                pass
            elif kind == "automap":
                entry["snat"] = "automap"
            elif kind == "snat":
                name = str(translation.get("pool") or "")
                addresses = (snat_pools or {}).get(name)
                if addresses:
                    entry["snat"] = addresses[0]
                else:
                    entry["doubts"].append(f"SNAT pool {name} (not read)")
            else:
                entry["doubts"].append(f"source address translation {kind}")
        entry["action"] = "allow"
    elif forwards:
        entry["action"] = "allow"
        entry["why"] = "A forwarding virtual server: the traffic is routed on unchanged."
        if _word((virtual.get("sourceAddressTranslation") or {}).get("type")) not in ("", "none"):
            entry["doubts"].append("source address translation of forwarded traffic")
    elif rules:
        entry["action"] = "allow"
    else:
        entry["why"] = "The virtual server has no pool."
    return entry


def _snat_pools(raw: dict) -> dict[str, list[str]] | None:
    rows = (raw.get("network") or {}).get("snat_pools")
    if rows is None:
        return None
    found: dict[str, list[str]] = {}
    for row in rows:
        addresses = []
        for member in row.get("members") or []:
            address, foreign = _domain(_leaf(member))
            if not foreign and is_address(address):
                addresses.append(f"{address}/{ipaddress.ip_address(address).max_prefixlen}")
        found[str(row.get("fullPath") or "")] = addresses
    return found


def _host(address: str) -> str:
    return f"{address}/{ipaddress.ip_address(address).max_prefixlen}"


def _overlap(a: dict, b: dict) -> bool:
    """Whether two listeners can take the same packet."""
    one, other = ipaddress.ip_network(a["dst"]), ipaddress.ip_network(b["dst"])
    if one.version != other.version or not one.overlaps(other):
        return False
    if ANY not in (a["protocol"], b["protocol"]) and a["protocol"] != b["protocol"]:
        return False
    return not a["port"] or not b["port"] or a["port"] == b["port"]


def forwarding_block(raw: dict, device: str) -> dict[str, Any] | None:
    """The forwarding block of the BIG-IP that answered (snapshot node
    ``device``); ``None`` when its self addresses were not read, so nothing
    says where it forwards."""
    selfs = self_addresses(raw)
    if selfs is None:
        return None
    block = new_block()
    names: list[str] = []
    for item in selfs:
        first = item["vlan"] not in names
        if first:
            names.append(item["vlan"])
        block["interfaces"].append(
            interface(
                item["vlan"] if first else item["name"], "vlan", ip=item["ip"], cidr=item["cidr"],
                zone=item["vlan"], of="" if first else item["vlan"],
            )
        )
    connected: set[str] = set()
    for item in selfs:
        if item["cidr"] not in connected:
            connected.add(item["cidr"])
            block["routes"].append(
                route(item["cidr"], "connected", interface=item["vlan"], source=f"Connected {item['vlan']}")
            )
    routes = static_routes(raw)
    if routes is None:
        note(block, ROUTES_NOT_READ)
    for item in routes or []:
        default = item["prefix"] in _DEFAULTS.values()
        block["routes"].append(
            route(
                item["prefix"],
                "blackhole" if item["blackhole"] else "default" if default else "static",
                next_hop=item["gateway"],
                interface=item["vlan"] or _vlan_of(item["gateway"], selfs),
                source=f"Static route {item['name']}",
            )
        )
    if has_other_route_domains(raw):
        note(block, OTHER_ROUTE_DOMAINS)
    note(block, NOT_READ)

    virtuals = raw.get("virtual_servers")
    if virtuals is None:
        # Nothing says what the device listens for: any address of its
        # networks may be one it answers for.
        note(block, RULE_SET)
        block["virtual_addresses"] = sorted(connected)
        return block
    states = {str(s["id"]): s for s in services(raw, device)}
    snat_pools = _snat_pools(raw)
    entries = [e for e in (_decide(v, raw, states, snat_pools) for v in virtuals) if e is not None]
    entries.sort(key=_order)
    rules: list[dict] = []
    source_nat: list[dict] = []
    for index, entry in enumerate(entries, start=1):
        listener, member, path = entry["listener"], entry["member"], entry["path"]
        virtual = next(v for v in virtuals if v.get("fullPath") == path)
        vlans = _vlans(virtual, names)
        src = [listener["src"]]
        doubts = list(dict.fromkeys(entry["doubts"]))
        if member is not None:
            port = listener["port"] if entry["keep_port"] or member["port"] in ("", "0") else member["port"]
            for vlan in vlans if vlans is not None else [""]:
                block["nat"].append(
                    nat(
                        index, NAT_VIRTUAL_SERVER, name=path, original_src=src, original_dst=[listener["dst"]],
                        translated_dst=[_host(member["address"])], protocol=listener["protocol"],
                        original_port=listener["port"], translated_port=port if port != listener["port"] else "",
                        src_interface=vlan,
                    )
                )
            rules.append(
                rule(
                    index, "allow", name=f"Virtual server {path}", protocol=listener["protocol"], src=src,
                    dst=[_host(member["address"])], dst_ports=port or ANY, comment=entry["why"],
                    unresolved=doubts, opaque=bool(doubts), translated_by=path,
                )
            )
            target = _host(member["address"])
        else:
            # Its address stays its own: a wider listener that translates does not take it.
            if any(later["member"] is not None and _overlap(listener, later["listener"]) for later in entries[index:]):
                block["nat"].append(
                    nat(
                        index, NAT_VIRTUAL_SERVER, name=path, original_src=src, original_dst=[listener["dst"]],
                        translated_dst=[listener["dst"]], protocol=listener["protocol"],
                        original_port=listener["port"],
                    )
                )
            rules.append(
                rule(
                    index, entry["action"], name=f"Virtual server {path}", protocol=listener["protocol"], src=src,
                    dst=[listener["dst"]], dst_ports=listener["port"] or ANY, src_zones=vlans or [],
                    comment=entry["why"], unresolved=doubts, opaque=bool(doubts),
                )
            )
            target = listener["dst"]
        if entry["snat"] and entry["action"] == "allow":
            automap = entry["snat"] == "automap"
            address = member["address"] if member is not None else ""
            source_nat.append(
                nat(
                    len(entries) + index, NAT_AUTOMAP if automap else NAT_SNAT_POOL, name=path, original_src=src,
                    original_dst=[target], protocol=listener["protocol"],
                    translated_src=[_automap(address, selfs, routes or []) if automap else entry["snat"]],
                )
            )
    # A self address takes what its port lockdown allows, which is not read.
    own = list(dict.fromkeys(_host(item["ip"]) for item in selfs))
    if own:
        rules.append(
            rule(
                len(entries) + 1, "allow", name="Self addresses", dst=own, opaque=True,
                unresolved=["the port lockdown of the self address"],
            )
        )
    block["virtual_addresses"] = list(
        dict.fromkeys(e["listener"]["dst"] for e in entries if _prefix_length(e["listener"]["dst"]) > 0)
    )
    block["nat"].extend(source_nat)
    # A virtual server whose destination could not be read may take what no rule here does.
    unmatched = "deny" if len(entries) == len(virtuals) else "unknown"
    block["policies"].append(policy_set(RULE_SET, "firewall", "traffic", rules, default=unmatched))
    return block
