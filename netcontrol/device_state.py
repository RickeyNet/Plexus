"""The running state of a device as one comparable record: its routes,
routing neighbors, interface states, and how many MAC and ARP entries it
holds (docs/deployments.md "State before and after").

A state capture (``netcontrol/routes/state_captures.py``) sends a device the
commands ``first_commands`` and ``route_commands`` name, all on its driver's
allow list (``drivers/show_commands.py``), and ``parse_state`` turns the
output into ``{area: {"status", "error", "count", "items"}}`` for ``AREAS``:

* ``status``: ``ok``; ``failed`` (the device was asked and gave nothing
  usable, ``error`` says why); ``absent`` (the platform has no such table).
* ``items``: what is compared, a text per name: a route's protocol and next
  hops, a neighbor's state, an interface's state. ``None`` where only the
  count is kept: MAC and ARP, and a route table or any other table area of more
  than ``MAX_ROUTES`` items (a switch with hundreds of VLANs on many trunks).

Ages, timers, metrics and prefix counts are left out: they differ between
any two reads of a network nothing happened to.

``compare_states`` says what differs, ``judge`` whether a deployment's rule
(``StateRule``) lets it pass.

Pure (no I/O).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from netcontrol.drivers import DriverCapabilityError, RouteTableCommands, get_driver
from netcontrol.drivers.cisco_xe import parse_stack_members
from netcontrol.drivers.show_commands import JUNIPER_JUNOS, command_rejected
from netcontrol.integrations.pathtrace.inventory import parse_route_table
from netcontrol.integrations.pathtrace.route_tables import route_entry
from netcontrol.route_monitor import build_table
from netcontrol.routes.route_capture import _parse_route_summary_count

# Area -> its name, in the order they are shown.
AREAS: dict[str, str] = {
    "routes": "Routes",
    "neighbors": "Routing neighbors",
    "interfaces": "Interfaces",
    "mac": "MAC addresses",
    "arp": "ARP entries",
    "stp": "Spanning tree",
    "trunks": "Trunks",
    "port_channels": "Port-channels",
    "modules": "Modules",
    "stack": "Stack and redundancy",
    "environment": "Power supplies and fans",
    "cdp_lldp": "CDP and LLDP neighbors",
    "fhrp": "HSRP and VRRP",
    "vlans": "VLANs",
    "poe": "PoE",
    "err_disabled": "Err-disabled ports",
}
# The five areas every capture reads, and the eleven only a capture on demand
# or an upgrade's snapshot reads: a deployment's capture keeps the five, so its
# timing and its stored rule do not change.
BASE_AREAS: tuple[str, ...] = ("routes", "neighbors", "interfaces", "mac", "arp")
UPGRADE_AREAS: tuple[str, ...] = tuple(area for area in AREAS if area not in BASE_AREAS)
ALL_AREAS: tuple[str, ...] = (*BASE_AREAS, *UPGRADE_AREAS)
# Areas a deployment's rule can limit; the others are shown, not judged.
_JUDGED = ("routes", "neighbors", "interfaces", "mac", "arp")
_PROTOCOLS = {"bgp": "BGP", "ospf": "OSPF", "isis": "IS-IS", "eigrp": "EIGRP"}

# A larger route table is compared by its size only.
MAX_ROUTES = 10_000
# The differences listed per device and area; the totals count all of them.
MAX_LISTED = 200
# A MAC or ARP table smaller than this before the change is not judged: a
# few idle hosts ageing out would be a large share of it.
MIN_JUDGED_COUNT = 10
DEFAULT_ROUTES = ("0.0.0.0/0", "::/0")


class StateRule(BaseModel):
    """What a deployment's verification accepts. Each limit is the most that
    may be lost; ``None``: that is not checked. A default route that is lost
    fails whenever routes are checked."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    neighbors_lost: int | None = Field(default=0, ge=0, le=10_000)
    interfaces_down: int | None = Field(default=0, ge=0, le=10_000)
    routes_lost_pct: int | None = Field(default=10, ge=0, le=100)
    mac_drop_pct: int | None = Field(default=50, ge=0, le=100)
    arp_drop_pct: int | None = Field(default=50, ge=0, le=100)
    # The switching areas: ``None`` (the default) leaves one unjudged, so a
    # stored deployment rule judges exactly what it did before they existed.
    stp_changes: int | None = Field(default=None, ge=0, le=10_000)
    trunk_losses: int | None = Field(default=None, ge=0, le=10_000)
    port_channel_losses: int | None = Field(default=None, ge=0, le=10_000)
    modules_lost: int | None = Field(default=None, ge=0, le=10_000)
    stack_losses: int | None = Field(default=None, ge=0, le=10_000)
    environment_losses: int | None = Field(default=None, ge=0, le=10_000)
    cdp_lldp_lost: int | None = Field(default=None, ge=0, le=10_000)
    fhrp_losses: int | None = Field(default=None, ge=0, le=10_000)
    vlans_lost: int | None = Field(default=None, ge=0, le=10_000)
    poe_lost: int | None = Field(default=None, ge=0, le=10_000)
    err_disabled_new: int | None = Field(default=None, ge=0, le=10_000)


# What an upgrade accepts: every loss in the switching areas is something the
# new release broke. A reload clears every MAC and ARP entry and quiet hosts
# stay out of the tables for minutes, so those two are shown, not judged.
UPGRADE_STATE_RULE = StateRule(
    mac_drop_pct=None,
    arp_drop_pct=None,
    stp_changes=0,
    trunk_losses=0,
    port_channel_losses=0,
    modules_lost=0,
    stack_losses=0,
    environment_losses=0,
    cdp_lldp_lost=0,
    fhrp_losses=0,
    vlans_lost=0,
    poe_lost=0,
    err_disabled_new=0,
)


def stored_rule(text: str | None) -> StateRule:
    """The rule of a stored deployment; the defaults when it has none (a
    deployment made before there was one)."""
    if not text:
        return StateRule()
    try:
        return StateRule.model_validate_json(text)
    except ValidationError:
        return StateRule()


# ── What to send ─────────────────────────────────────────────────────────────


def _route_table(device_type: str | None) -> RouteTableCommands | None:
    try:
        return get_driver(device_type).route_table_commands()
    except DriverCapabilityError:
        return None


def _area_of(read: str) -> str:
    return "neighbors" if read in _PROTOCOLS else read


def first_commands(device_type: str | None, areas: Iterable[str] = ALL_AREAS) -> tuple[str, ...]:
    """The commands of a capture of ``areas`` but for the route table itself,
    its summary first. Empty for a platform whose state is not read."""
    reads = get_driver(device_type).show_commands.state
    if not reads:
        return ()
    wanted = set(areas)
    table = _route_table(device_type)
    summary = (table.summary,) if table and table.summary and "routes" in wanted else ()
    return (
        *summary,
        *(command for read, commands in reads.items() if _area_of(read) in wanted for command in commands),
    )


def _neighbor_reads(device_type: str | None, protocol: str) -> dict[str, tuple[str, ...]]:
    reads = get_driver(device_type).show_commands.state
    return {read: reads[read] for read in _PROTOCOLS if reads.get(read) and protocol in ("", read)}


def neighbor_commands(device_type: str | None, protocol: str = "") -> tuple[str, ...]:
    """The commands that print the routing neighbors of ``protocol`` (one of
    the driver's, such as ``bgp``; empty: of each). Empty: the platform's
    driver reads none."""
    return tuple(command for commands in _neighbor_reads(device_type, protocol).values() for command in commands)


def read_neighbors(device_type: str | None, outputs: dict[str, tuple[str, str]], protocol: str = "") -> dict[str, Any]:
    """The ``neighbors`` area of ``parse_state`` from the answers to
    ``neighbor_commands`` alone."""
    plain = {command: (text.replace("\r", ""), error) for command, (text, error) in outputs.items()}
    return _neighbors(_neighbor_reads(device_type, protocol), plain)


def route_summary_command(device_type: str | None) -> str:
    """The command that prints the size of the route table; empty when the
    platform has none."""
    table = _route_table(device_type)
    return (table.summary or "") if table else ""


def neighbor_is_up(state: str) -> bool:
    """Whether a neighbor's state, as ``parse_state`` spells it, is up."""
    return state in _GOOD["neighbors"]


def route_commands(device_type: str | None, outputs: dict[str, tuple[str, str]]) -> tuple[str, ...]:
    """The commands that print the route table, given what the first ones
    answered: none when the summary counts more than ``MAX_ROUTES``."""
    table = _route_table(device_type)
    if table is None or (_summary_count(table, outputs) or 0) > MAX_ROUTES:
        return ()
    return (table.table, table.all_vrfs) if table.all_vrfs else (table.table,)


def _summary_count(table: RouteTableCommands, outputs: dict[str, tuple[str, str]]) -> int | None:
    """The size the route summary printed, or ``None``."""
    return _parse_route_summary_count(outputs.get(table.summary or "", ("", ""))[0])


# ── Reading the output ───────────────────────────────────────────────────────


def _area(status: str, *, error: str = "", count: int = 0, items: dict[str, str] | None = None) -> dict[str, Any]:
    return {"status": status, "error": error, "count": len(items) if items is not None else count, "items": items}


def _unread(error: str) -> dict[str, Any]:
    late = "timeout" in error.lower()
    return _area("failed", error="The device did not finish answering in time" if late else f"Not read ({error})")


def _address(text: str) -> str:
    """``text`` as an address, or empty (``192.0.2.1,`` is a sentence's)."""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


_PANOS_FLAGS = {"S": "Static route", "C": "Connected", "B": "BGP", "R": "RIP", "H": "Local address"}


def _panos_routes(text: str) -> list[dict]:
    """The active routes of ``show routing route`` (the path trace has no
    reader for it)."""
    routes: list[dict] = []
    router = ""
    for line in text.splitlines():
        header = re.match(r"^VIRTUAL ROUTER:\s+(\S+)", line)
        if header:
            router = "" if header.group(1) == "default" else header.group(1)
            continue
        words = line.split()
        if len(words) < 3 or "/" not in words[0] or not _address(words[0].split("/")[0]):
            continue
        flags = [w for w in words[2:] if re.fullmatch(r"[A-Z?~][io12]?", w)]
        if "A" not in flags:
            continue
        protocol = next((_PANOS_FLAGS[f] for f in flags if f in _PANOS_FLAGS), "")
        if not protocol and any(f.startswith("O") for f in flags):
            protocol = "OSPF"
        iface = next((w for w in words[3:] if re.match(r"[a-z][a-z-]*[\d/.]", w)), "")
        routes.append(route_entry(words[0], "dynamic", next_hop=words[1], iface=iface, vrf=router, source=protocol))
    return routes


def _routes(device_type: str, outputs: dict[str, tuple[str, str]]) -> dict[str, Any]:
    table = _route_table(device_type)
    if table is None:
        return _area("absent")
    if table.table not in outputs:
        size = _summary_count(table, outputs)
        return _area("ok", count=size) if size else _unread("NotRead")
    text, error = outputs[table.table]
    if error:
        return _unread(error)
    if command_rejected(text):
        return _area("failed", error="The device does not accept the route table command")
    vrfs, vrf_error = outputs.get(table.all_vrfs or "", ("", ""))
    if vrf_error:
        return _unread(vrf_error)
    if vrfs and not command_rejected(vrfs):
        text += "\n\n" + vrfs
    parsed = _panos_routes(text) if device_type.startswith("paloalto") else parse_route_table(text, device_type)[0]
    if not parsed:
        return _area("failed", error="No route table in the device's answer")
    items: dict[str, str] = {}
    for (vrf, prefix), route in build_table(parsed).routes.items():
        if route.protocol == "ARP adjacency":  # NX-OS lists each neighbor of a subnet as a host route
            continue
        items[f"{prefix} ({vrf})" if vrf else prefix] = f"{route.protocol} via {route.hops_text() or '-'}"
    return _area("ok", count=len(items)) if len(items) > MAX_ROUTES else _area("ok", items=items)


_BGP_CONTEXT = (
    re.compile(r"^For address family:\s*(?P<name>.+?)\s*$"),
    re.compile(r"^BGP summary information for VRF (?P<name>[^\s,]+)"),
    re.compile(r"^Address[ -]Family\s*:\s*(?P<name>.+?)\s*$", re.IGNORECASE),
    re.compile(r"^VRF\s*:\s*(?P<name>\S+)"),
)
_BGP_STATE = re.compile(r"\b(Idle|Connect|Active|OpenSent|OpenConfirm|Estab\w*|Shut\w*)\b", re.IGNORECASE)
_BGP_PANOS = re.compile(r"^\s*peer\s+(?P<name>.+?):\s+AS\s+\d+,\s*(?P<state>[^,]+?),\s*IP\s+(?P<ip>\S+)")


def _bgp(text: str) -> dict[str, str]:
    """The peers of a BGP summary: the first address of a line and, after
    it, a state word, else a received-prefix count, which only an
    established session has. An IPv6 peer's line may be wrapped."""
    peers: dict[str, str] = {}
    context = wrapped = ""
    for line in text.splitlines():
        named = next((m.group("name") for m in (p.match(line) for p in _BGP_CONTEXT) if m), None)
        if named is not None:
            context = "" if named.lower() in ("default", "ipv4 unicast") else named
            continue
        panos = _BGP_PANOS.match(line)
        if panos:
            peers[f"BGP {panos['ip']}"] = panos["state"]
            continue
        words = (f"{wrapped} {line}" if wrapped else line).split()
        wrapped = ""
        at = next((i for i, w in enumerate(words) if _address(w.lstrip("*").split("+")[0])), None)
        if at is None:
            continue
        peer, rest = _address(words[at].lstrip("*").split("+")[0]), words[at + 1 :]
        if not rest and at == 0:
            wrapped = words[0]
            continue
        if len(rest) < 3:
            continue
        said = _BGP_STATE.search(" ".join(rest))
        if said:
            state = "Established" if said.group(1).lower().startswith("estab") else said.group(1)
        else:
            state = "Established" if rest[-1][0].isdigit() else rest[-1].strip("()")
        peers[f"BGP {peer} ({context})" if context else f"BGP {peer}"] = state
    return peers


_OSPF_STATE = re.compile(
    r"(?<![\w.-])(FULL|2-?WAY|INIT|DOWN|ATTEMPT|EX-?START|EXCHANGE|LOADING)(?![\w.-])", re.IGNORECASE
)
_OSPF_PANOS = re.compile(r"^\s*(?P<key>neighbor address|status):\s*(?P<value>\S+)", re.IGNORECASE)


def _ospf_word(word: str) -> str:
    return "2-Way" if word.lower().replace("-", "") == "2way" else word.capitalize()


def _ospf(text: str) -> dict[str, str]:
    """The neighbors of an OSPF neighbor table: a line with the router ID,
    the address and a state. The role (DR, BDR) is left out."""
    neighbors: dict[str, str] = {}
    block = ""
    for line in text.splitlines():
        panos = _OSPF_PANOS.match(line)
        if panos:
            if panos["key"].lower() != "status":
                block = panos["value"]
            elif block:
                neighbors[f"OSPF {block}"], block = _ospf_word(panos["value"]), ""
            continue
        said = _OSPF_STATE.search(line)
        addresses = [a for a in (_address(w) for w in line.split()) if a]
        if said and len(addresses) >= 2:
            neighbors[f"OSPF {addresses[0]} / {addresses[1]}"] = _ospf_word(said.group(1))
    return neighbors


def _isis(text: str) -> dict[str, str]:
    """The adjacencies of an IS-IS table: the words before the state name
    one (system, level, interface), those after it are timers."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        words = line.split()
        at = next((i for i, w in enumerate(words) if i and w.lower() in ("up", "down", "init")), None)
        if at is not None and len(words) > at + 1:
            found["IS-IS " + " ".join(words[:at])] = words[at].capitalize()
    return found


_EIGRP_LINE = re.compile(r"^\s*\d+\s+(?P<ip>[0-9A-Fa-f:.]+)\s+(?P<iface>[A-Za-z]\S*)\s+\d+\s")


def _eigrp(text: str) -> dict[str, str]:
    lines = (_EIGRP_LINE.match(line) for line in text.splitlines())
    return {f"EIGRP {m['ip']} on {m['iface']}": "Up" for m in lines if m and _address(m["ip"])}


_NEIGHBOR_READERS = {"bgp": _bgp, "ospf": _ospf, "isis": _isis, "eigrp": _eigrp}


def _neighbors(reads: dict[str, tuple[str, ...]], outputs: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """Every protocol's neighbors. A device that refuses a protocol's
    command does not run it, so it has no neighbors of it."""
    asked = [(read, command) for read in _PROTOCOLS for command in reads.get(read, ())]
    if not asked:
        return _area("absent")
    items: dict[str, str] = {}
    for read, command in asked:
        text, error = outputs.get(command, ("", "NotRead"))
        if error:
            return _unread(error)
        if not command_rejected(text):
            items.update(_NEIGHBOR_READERS[read](text))
    return _area("ok", items=items)


# One line per interface, as each platform prints it: ``admin`` and ``oper``.
_INTERFACE_LINES = (
    # IOS, XR and EOS "show interfaces description", Junos "terse", ASA "ip brief".
    re.compile(
        r"^(?P<name>\S+)\s+(?:\S+\s+(?:YES|NO)\s+\S+\s+)?"
        r"(?P<admin>admin(?:istratively)?[ -]down|up|down|deleted|reset)\s+"
        r"(?P<oper>up|down|admin-down|deleted|lowerlayerdown|notpresent|dormant|testing|unknown)\b",
        re.IGNORECASE,
    ),
    # NX-OS "show interface status": the state before the VLAN and duplex.
    re.compile(
        r"^(?P<name>\S+)\s+(?:.*?\s)??(?P<admin>(?P<oper>[A-Za-z-]+))\s+(?:\d+|trunk|routed|f-path|--)\s+"
        r"(?:auto|full|half|a-full|a-half|--)\s+\S+"
    ),
    # PAN-OS "show interface all": speed/duplex/state.
    re.compile(
        r"^(?P<name>\S+)\s+\d+\s+(?:\[n/a\]|[^/\s]+)/(?:\[n/a\]|[^/\s]+)/(?P<admin>(?P<oper>up|down))", re.IGNORECASE
    ),
    # AOS-CX "show interface brief": enabled, status.
    re.compile(r"^(?P<name>\S+)\s+.*?\s(?P<admin>yes|no)\s+(?P<oper>up|down)\b"),
    # AOS-Switch "show interfaces brief": alert, enabled, status.
    re.compile(r"^\s+(?P<name>[\w/-]+)\*?\s.*\|\s+(?:Yes|No)\s+(?P<admin>Yes|No)\s+(?P<oper>Up|Down)\b"),
    # Netgear "show port all": admin mode ... link status.
    re.compile(
        r"^(?P<name>\d+/\d+(?:/\d+)?|(?:lag|vlan) \d+)\s+.*?(?P<admin>Enable|Disable)\b.*?\s(?P<oper>Up|Down)\b"
    ),
)
_FORTIOS_NAME = re.compile(r"^\s*==\s*\[(\S+)\]")
_FORTIOS_STATUS = re.compile(r"^\s*status:\s*(up|down)", re.IGNORECASE)
# Made and removed with each dial-in session.
_SESSION_INTERFACE = re.compile(r"^(virtual-access|vi)\d", re.IGNORECASE)


def _interface_state(admin: str, oper: str) -> str:
    if admin.lower().startswith("admin") or admin.lower() in ("no", "disable", "disabled", "deleted"):
        return "disabled"
    return "up" if oper.lower() in ("up", "connected") else "down"


def _interfaces(reads: dict[str, tuple[str, ...]], outputs: dict[str, tuple[str, str]]) -> dict[str, Any]:
    if not reads.get("interfaces"):
        return _area("absent")
    items: dict[str, str] = {}
    for command in reads["interfaces"]:
        text, error = outputs.get(command, ("", "NotRead"))
        if error:
            return _unread(error)
        block = ""
        for line in text.splitlines():
            named = _FORTIOS_NAME.match(line)
            if named:
                block = named.group(1)
                continue
            status = _FORTIOS_STATUS.match(line) if block else None
            if status:
                items[block], block = status.group(1).lower(), ""
                continue
            found = next((m for m in (p.match(line) for p in _INTERFACE_LINES) if m), None)
            if found and not _SESSION_INTERFACE.match(found["name"]):
                items[found["name"]] = _interface_state(found["admin"], found["oper"])
    return _area("ok", items=items) if items else _area("failed", error="No interface list in the device's answer")


_MAC = re.compile(
    r"(?<![0-9A-Fa-f])(?:(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}|(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}"
    r"|[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6})(?![0-9A-Fa-f])"
)


def _entries(read: str, reads: dict[str, tuple[str, ...]], outputs: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """The size of the MAC or ARP table: its lines with a MAC address (an
    unresolved ARP entry has none), without the switch's own."""
    if not reads.get(read):
        return _area("absent")
    count = 0
    for command in reads[read]:
        text, error = outputs.get(command, ("", "NotRead"))
        if error:
            return _unread(error)
        if command_rejected(text):  # a router without a switch module
            return _area("absent")
        count += sum(1 for line in text.splitlines() if _MAC.search(line) and not re.search(r"\bCPU\b", line))
    return _area("ok", count=count)


def _tables(read: str, reads: dict[str, tuple[str, ...]], outputs: dict[str, tuple[str, str]], parse) -> dict[str, Any]:
    """An area read from tables the commands print: ``parse`` turns one
    answer into items. A command the device refuses is skipped; every one
    refused: the platform has no such table."""
    if not reads.get(read):
        return _area("absent")
    items: dict[str, str] = {}
    answered = 0
    for command in reads[read]:
        text, error = outputs.get(command, ("", "NotRead"))
        if error:
            return _unread(error)
        if not command_rejected(text):
            answered += 1
            items.update(parse(text))
    if not answered:
        return _area("absent")
    # A table too large to store item by item is compared by its size only.
    return _area("ok", count=len(items)) if len(items) > MAX_ROUTES else _area("ok", items=items)


_STP_ROOT = re.compile(
    r"^(?P<vlan>(?:VLAN|MST)\d+)\s+(?P<prio>\d+)\s+(?P<mac>[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})"
    r"(?:\s+\d+){4}(?:\s+(?P<port>\S+))?\s*$",
    re.IGNORECASE,
)
_STP_HEADING = re.compile(r"^(?P<vlan>(?:VLAN|MST)\d+)\s*$", re.IGNORECASE)
_STP_PORT = re.compile(
    r"^(?P<name>\S+)\s+(?P<role>Root|Desg|Altn|Back|Mstr|Boun)\s+(?P<state>FWD|BLK|BKN|LRN|LIS|DIS)\*?\s",
    re.IGNORECASE,
)


def _stp(text: str) -> dict[str, str]:
    """The root of each VLAN (``show spanning-tree root``) and the role and
    state of each port (``show spanning-tree``). Costs, priorities, timers
    and the port type are left out."""
    items: dict[str, str] = {}
    vlan = ""
    for line in text.splitlines():
        root = _STP_ROOT.match(line.strip())
        if root:
            items[f"{root['vlan'].upper()} root"] = f"{root['prio']} {root['mac'].lower()} via {root['port'] or '-'}"
            continue
        heading = _STP_HEADING.match(line.strip())
        if heading:
            vlan = heading["vlan"].upper()
            continue
        port = _STP_PORT.match(line)
        if port and vlan:
            items[f"{vlan} {port['name']}"] = f"{port['role'].capitalize()} {port['state'].upper()}"
    return items


def _vlan_ranges(text: str) -> str:
    """A VLAN list as ranges in order (``1,3,2`` is ``1-3``); ``none`` when
    it holds nothing."""
    ids: set[int] = set()
    for part in text.replace(" ", "").split(","):
        low, _, high = part.partition("-")
        if low.isdigit() and (not high or high.isdigit()):
            ids.update(range(int(low), int(high or low) + 1))
    spans: list[list[int]] = []
    for vlan in sorted(ids):
        if spans and vlan == spans[-1][1] + 1:
            spans[-1][1] = vlan
        else:
            spans.append([vlan, vlan])
    return ",".join(str(low) if low == high else f"{low}-{high}" for low, high in spans) or "none"


_TRUNK_HEADS = {
    "Mode": "modes",
    "Vlans allowed on trunk": "allowed",
    "Vlans allowed and active": "active",
    "Vlans in spanning tree forwarding": "fwd",
}


def _trunks(text: str) -> dict[str, str]:
    """The trunks of ``show interfaces trunk``: its four tables joined per
    port. The encapsulation column is left out. A long VLAN list continues
    on the next line."""
    tables: dict[str, dict[str, str]] = {"modes": {}, "allowed": {}, "active": {}, "fwd": {}}
    table, port = "", ""
    for line in text.splitlines():
        words = line.split()
        if not words:
            port = ""
            continue
        if words[0] == "Port":
            heading = " ".join(words[1:])
            table = next((name for head, name in _TRUNK_HEADS.items() if heading.startswith(head)), "")
            port = ""
        elif not table:
            continue
        elif line[0].isspace() and port and table != "modes":
            tables[table][port] += "," + "".join(words)
        elif table == "modes" and len(words) >= 5:
            port = words[0]
            tables["modes"][port] = f"{words[1]} {words[3]} native {words[4]}"
        elif table != "modes" and len(words) >= 2:
            port = words[0]
            tables[table][port] = "".join(words[1:])
    return {
        name: f"{mode} allowed {_vlan_ranges(tables['allowed'].get(name, ''))}"
        f" active {_vlan_ranges(tables['active'].get(name, ''))} fwd {_vlan_ranges(tables['fwd'].get(name, ''))}"
        for name, mode in tables["modes"].items()
    }


_CHANNEL = re.compile(r"^\s*\d+\s+(?P<name>Po\d+)\((?P<flags>\w+)\)\s*(?P<rest>.*)$", re.IGNORECASE)
_MEMBER = re.compile(r"(\S+)\((\w+)\)")


def _port_channels(text: str) -> dict[str, str]:
    """The port-channels of ``show etherchannel summary``: bundle flags,
    protocol and each member with its flags. The group number is left out;
    a long member list continues on the next line."""
    items: dict[str, tuple[str, str, list[str]]] = {}
    current = ""
    for line in text.splitlines():
        found = _CHANNEL.match(line)
        if found:
            current = found["name"].capitalize()
            rest = found["rest"].split(None, 1)
            protocol = rest[0] if rest and "(" not in rest[0] else "-"
            members = rest[1] if protocol != "-" and len(rest) > 1 else (found["rest"] if protocol == "-" else "")
            items[current] = (found["flags"], protocol, [f"{n}({f})" for n, f in _MEMBER.findall(members)])
        elif current and line[:1].isspace() and _MEMBER.search(line) and not line.strip().startswith("-"):
            items[current][2].extend(f"{n}({f})" for n, f in _MEMBER.findall(line))
    return {name: " ".join((flags, protocol, *sorted(members))) for name, (flags, protocol, members) in items.items()}


def _modules(text: str) -> dict[str, str]:
    """The modules of ``show module``, read by the IOS-XE driver's own
    parser: model and status per slot (``switch 2 slot 3`` in a StackWise
    Virtual pair). Uptimes, MAC ranges and software versions are left out."""
    items: dict[str, str] = {}
    for module in get_driver("cisco_xe").parse_module_state(text).get("modules", []):
        name = f"slot {module['slot']}"
        if module["chassis"] is not None:
            name = f"switch {module['chassis']} {name}"
        value = f"{module['model'] or '-'} {module['status'] or '-'}"
        # An in-chassis standby supervisor idles as Provisioned; the role
        # rides along so the loss check can tell that from a fault.
        if str(module.get("role") or "").startswith("inchassis"):
            value += f" {module['role']}"
        items[name] = value
    return items


def _stack(text: str) -> dict[str, str]:
    """The stack members of ``show switch`` (their state; which one is
    Active moves on a reload) and the operating mode and peer state of
    ``show redundancy``."""
    items = {f"switch {number}": state for number, state in parse_stack_members(text).items()}
    redundancy = get_driver("cisco_xe").parse_redundancy_state(text)
    if redundancy["operating_mode"] or redundancy["peer_state"]:
        items["redundancy"] = f"{redundancy['operating_mode'] or '-'} {(redundancy['peer_state'] or '-').upper()}"
    return items


_PS_NAME = re.compile(r"^PS\d+$", re.IGNORECASE)
_FAN_LINE = re.compile(r"^(?P<name>(?:Switch\s+\d+\s+)?FAN\b.*?)\s+is\s+(?P<status>.+?)\s*$", re.IGNORECASE)
_FAN_TRAY = re.compile(r"^(FM\d+)\s+(\S.*?)\s*$", re.IGNORECASE)


def _environment(text: str) -> dict[str, str]:
    """Power supplies and fans from ``show environment`` (classic IOS),
    ``show environment status`` (a modular chassis) and ``show environment
    all`` (a stackable): a status word each. Temperatures, watts, RPM and
    voltages are left out."""
    items: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        columns = re.split(r"\s{2,}", line)
        fan = _FAN_LINE.match(" ".join(line.split()))
        tray = _FAN_TRAY.match(line)
        if fan:
            items[fan["name"].lower()] = fan["status"].lower()
        elif tray:
            items[f"fan {tray[1].upper()}"] = tray[2].lower()
        elif _PS_NAME.match(columns[0]) and len(columns) >= 5:  # PS1  model  ac  3200 W  active  good  good
            if columns[4].lower() != "n.a.":
                items[columns[0].upper()] = columns[4].lower()
        elif re.match(r"^\d+[A-Z]$", columns[0]) and len(columns) >= 4:  # 1A  PWR-C1-715WAC  serial  OK  Good ...
            items[f"PS {columns[0]}"] = columns[3].lower()
    return items


_SHORT_NAME = re.compile(r"^([A-Za-z]{2})[A-Za-z-]*\s?(\d[\d/.:]*)$")
_CAPABILITIES = re.compile(r"^(?:[A-Z](?:,[A-Z])*|-)$")


def _short_name(name: str) -> str:
    """An interface as ``show interfaces trunk`` spells it: ``Gig 1/0/48``
    and ``GigabitEthernet1/0/48`` are ``Gi1/0/48``."""
    found = _SHORT_NAME.match(name)
    return f"{found[1].capitalize()}{found[2]}" if found else name


def _layer2_neighbors(text: str) -> dict[str, str]:
    """The neighbors of ``show cdp neighbors`` and ``show lldp neighbors``:
    the neighbor's device ID (without its domain) and port for each local
    port. Holdtimes, capabilities and the neighbor's platform are left out;
    a device ID too long for its column is printed alone on the line before."""
    protocol = "cdp" if "Local Intrfce" in text else "lldp" if "Local Intf" in text else ""
    found: dict[str, list[str]] = {}
    device = ""
    for raw in text.splitlines():
        tokens = re.sub(r"\b([A-Za-z]{2,})\s(\d+(?:/\d+)+)", r"\1\2", raw).split()
        at = next(
            (
                i
                for i in range(1, len(tokens))
                if tokens[i].isdigit() and re.match(r"[A-Za-z]+\d+[\d/.:]*$", tokens[i - 1])
            ),
            0,
        )
        if not protocol or not tokens or raw.startswith(("Device ID", "Capability", "Total", "(")):
            continue
        if not at:
            device = tokens[0] if len(tokens) == 1 else ""
            continue
        name = tokens[0] if at >= 2 else device
        tail = [t for t in tokens[at + 1 :] if not _CAPABILITIES.match(t)]
        if name and tail:
            found.setdefault(f"{protocol} {_short_name(tokens[at - 1])}", []).append(
                f"{name.split('.')[0].lower()} {_short_name(tail[-1])}"
            )
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_HSRP_STATES = ("Active", "Standby", "Init", "Listen", "Speak", "Learn", "Disabled", "Master", "Backup")
_FHRP_WORDS = frozenset(state.lower() for state in _HSRP_STATES)


def _fhrp(text: str) -> dict[str, str]:
    """The groups of ``show standby brief`` (HSRP) and ``show vrrp brief``:
    state and virtual IP. Priorities, the preempt flag, timers and the
    active and standby router addresses are left out."""
    protocol = "hsrp" if "Virtual IP" in text else "vrrp" if "Group addr" in text or "Master addr" in text else ""
    items: dict[str, str] = {}
    for line in text.splitlines():
        tokens = line.split()
        if not protocol or len(tokens) < 5 or not tokens[1].isdigit() or tokens[0] == "Interface":
            continue
        state = next((t for t in tokens[2:] if t.lower() in _FHRP_WORDS), "")
        if state:
            items[f"{protocol} {tokens[0]} {tokens[1]}"] = f"{state.capitalize()} {tokens[-1].lower()}"
    return items


_VLAN_ROW = re.compile(
    r"^(?P<id>\d+)\s+(?P<name>\S.*?)\s+(?P<status>active|act/lshut|act/unsup|suspended|sus/lshut|sus/unsup)(?:\s|$)"
)


def _vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlan brief``: name and status. The ports column
    is left out (the trunks and interfaces areas cover ports)."""
    return {m["id"]: f"{m['name']} {m['status']}" for line in text.splitlines() if (m := _VLAN_ROW.match(line))}


_POE_ROW = re.compile(r"^(?P<port>\S+)\s+(?:auto|static|never)\s+(?P<oper>\S+)\s")


def _poe(text: str) -> dict[str, str]:
    """The ports of ``show power inline``: operating state and class. Watts,
    the device text and the budget lines are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _POE_ROW.match(line)
        tokens = line.split()
        if found and len(tokens) >= 6:
            items[found["port"]] = f"{found['oper'].lower()} {tokens[-2].lower()}"
    return items


_ERR_DISABLED = re.compile(r"^(?P<port>\S+)\s+(?:.*?\s+)?err-disabled\s+(?P<reason>\S+)")


def _err_disabled(text: str) -> dict[str, str]:
    """The ports of ``show interfaces status err-disabled`` and why."""
    return {m["port"]: m["reason"].lower() for line in text.splitlines() if (m := _ERR_DISABLED.match(line))}


# ── Junos tables ─────────────────────────────────────────────────────────────
#
# Junos prints every table above in its own layout, so none of the readers above
# reads it. Where a value is compared by the same loss rule it keeps the same
# shape (spanning tree, trunks, neighbors, VRRP, PoE).

_JUNOS_BRIDGE = re.compile(r"^STP bridge parameters(?:\s+for\s+(?P<instance>.+?))?\s*$", re.IGNORECASE)
_JUNOS_PORTS = re.compile(r"^Spanning tree interface parameters\s+for\s+(?P<instance>.+?)\s*$", re.IGNORECASE)
_JUNOS_FIELD = re.compile(r"^\s*(?P<key>[A-Za-z][A-Za-z ]*?)\s*:\s*(?P<value>\S+)")
_JUNOS_BRIDGE_ID = re.compile(r"^(?P<prio>\d+)\.(?P<mac>[0-9a-f]{2}(?::[0-9a-f]{2}){5})$", re.IGNORECASE)
_JUNOS_STP_PORT = re.compile(
    r"^(?P<name>[a-z]+-?\d\S*)\s+\d+:\d+\s.*\s(?P<state>FWD|BLK|LRN|LIS|DIS)\s+(?P<role>ROOT|DESG|ALT|BKUP|MSTR|DIS)\b"
)


def _junos_instance(name: str | None) -> str:
    """One name for a spanning-tree instance in both commands: ``instance 0``
    and an RSTP bridge (which names none) are ``CIST``."""
    words = (name or "CIST").split()
    if words[0].lower() == "instance":
        return "CIST" if words[-1] == "0" else f"MSTI {words[-1]}"
    return " ".join((words[0].upper(), *words[1:]))


def _junos_stp(text: str) -> dict[str, str]:
    """The root of each instance (``show spanning-tree bridge``) and the role
    and state of each port (``show spanning-tree interface``). Costs, port
    IDs and timers are left out."""
    items: dict[str, str] = {}
    roots: dict[str, list[str]] = {}  # instance -> [root ID, root port]
    bridge = ports = routing = ""
    for line in text.splitlines():
        heading = _JUNOS_BRIDGE.match(line.strip())
        if heading:
            bridge = routing + _junos_instance(heading["instance"])
            continue
        heading = _JUNOS_PORTS.match(line.strip())
        if heading:
            ports, bridge = _junos_instance(heading["instance"]), ""
            continue
        field = _JUNOS_FIELD.match(line)
        if field:
            key, value = field["key"].lower(), field["value"]
            if key == "routing instance name":
                routing = "" if value.upper() == "GLOBAL" else f"{value} "
                bridge = routing + "CIST" if bridge else ""
            elif bridge and key in ("root id", "msti regional root") and (found := _JUNOS_BRIDGE_ID.match(value)):
                roots.setdefault(bridge, ["", "-"])[0] = f"{found['prio']} {found['mac'].lower()}"
            elif bridge and key == "root port":
                roots.setdefault(bridge, ["", "-"])[1] = value
            continue
        port = _JUNOS_STP_PORT.match(line)
        if port and ports:
            items[f"{ports} {port['name']}"] = f"{port['role'].capitalize()} {port['state']}"
    items.update({f"{name} root": f"{root} via {via}" for name, (root, via) in roots.items() if root})
    return items


# A member VLAN on its own line or after the port: name, tag, then on the newer
# layout the MAC limit and STP state, on the older one the tagging and blocking.
# Both are read from the start of the row: a name may end in digits or be all
# digits, and the tag is the whole column after it.
_JUNOS_ELS_MEMBER = re.compile(
    r"^\s*(?:[a-z]+-?[\d/:]*\d\.\d+\s+)?\S+\s+(?P<tag>\d+)\s+\d+\s+(?:\d+\s+)?"
    r"(?P<state>Forwarding|Discarding|Learning|Blocking)\b"
)
_JUNOS_MEMBER = re.compile(
    r"^\s*(?:[a-z]+-?[\d/:]*\d\.\d+\s+(?:up|down)\s+)?\S+\s+(?P<tag>\d+)\s+(?P<tagging>tagged|untagged)\s+"
    r"(?P<state>\S.*?)\s*$"
)
_JUNOS_LOGICAL = re.compile(r"^(?P<name>[a-z]+-?[\d/:]*\d\.\d+)\b")


def _junos_trunks(text: str) -> dict[str, str]:
    """The tagged ports of ``show ethernet-switching interfaces``: their VLANs
    and the ones forwarding, spelled as the IOS trunk value is so that one
    loss rule reads both. An untagged VLAN of such a port is its native one."""
    ports: dict[str, dict[str, Any]] = {}
    port = ""
    for line in text.splitlines():
        named = _JUNOS_LOGICAL.match(line)
        if named:
            port = named["name"]
            ports.setdefault(port, {"tagged": False, "native": "none", "all": [], "fwd": []})
        elif not line[:1].isspace():
            port = ""
        if not port:
            continue
        entry = ports[port]
        words = line.split()
        if words and words[-1] == "tagged":
            entry["tagged"] = True
        newer = _JUNOS_ELS_MEMBER.match(line)
        older = None if newer else _JUNOS_MEMBER.match(line)
        if newer:
            tag, forwarding = newer["tag"], newer["state"] == "Forwarding"
            untagged = words[-1] == "untagged"
        elif older:
            tag, forwarding = older["tag"], older["state"] == "unblocked"
            untagged = older["tagging"] == "untagged"
            entry["tagged"] = entry["tagged"] or not untagged
        else:
            continue
        entry["all"].append(tag)
        if forwarding:
            entry["fwd"].append(tag)
        if untagged:
            entry["native"] = tag
    items: dict[str, str] = {}
    for name, entry in ports.items():
        if entry["tagged"]:
            vlans = _vlan_ranges(",".join(entry["all"]))
            items[name] = (
                f"trunk trunking native {entry['native']} allowed {vlans} active {vlans}"
                f" fwd {_vlan_ranges(','.join(entry['fwd']))}"
            )
    return items


_JUNOS_AE = re.compile(r"^\s*Aggregated interface:\s*(?P<name>ae\d+)", re.IGNORECASE)
_JUNOS_MUX = re.compile(
    r"^\s+(?P<member>[a-z]+-\d+/\d+/\d+(?::\d+)?)\s.*?\s"
    r"(?P<mux>Collecting distributing|Collecting|Distributing|Attached|Waiting|Detached)\s*$"
)
_BUNDLED = "Collecting distributing"
_JOINING = ("Waiting", "Attached", "Collecting")  # mux states on the way to bundled


def _junos_port_channels(text: str) -> dict[str, str]:
    """Each member of each ``ae`` interface of ``show lacp interfaces`` and its
    LACP mux state. The flag table and the protocol timers are left out."""
    items: dict[str, str] = {}
    bundle = ""
    for line in text.splitlines():
        named = _JUNOS_AE.match(line)
        if named:
            bundle = named["name"]
            continue
        member = _JUNOS_MUX.match(line)
        if member and bundle:
            items[f"{bundle} {member['member']}"] = member["mux"]
    return items


_JUNOS_FPC = re.compile(r"^\s*(?P<slot>\d+)\s+(?P<state>Online|Offline|Onlining|Offlining|Present|Fault|Check)\b")


def _junos_modules(text: str) -> dict[str, str]:
    """The state of each filled slot of ``show chassis fpc``; temperatures and
    utilisation are left out."""
    return {f"fpc {m['slot']}": m["state"] for line in text.splitlines() if (m := _JUNOS_FPC.match(line))}


_JUNOS_VC_MEMBER = re.compile(r"^\s*(?P<member>\d+)\s+\(FPC\s+\d+\)\s+(?P<status>\S+)(?P<rest>.*)$")
_JUNOS_VC_ROLE = re.compile(r"\b(Primary|Master|Backup|Linecard)\b")
_PRESENT = "Prsnt"


def _junos_stack(text: str) -> dict[str, str]:
    """The members of ``show virtual-chassis``: status and role."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _JUNOS_VC_MEMBER.match(line)
        if found:
            role = _JUNOS_VC_ROLE.search(found["rest"])
            items[f"member {found['member']}"] = f"{found['status']} {role[1] if role else '-'}"
    return items


def _junos_environment(text: str) -> dict[str, str]:
    """The power supplies and fans of ``show chassis environment``: a status
    each. The class is printed on the first line of its group only."""
    items: dict[str, str] = {}
    kind = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            kind, _, line = line.partition(" ")
        columns = re.split(r"\s{2,}", line.strip())
        if kind in ("Power", "Fans") and len(columns) >= 2:
            items[columns[0]] = columns[1].lower()
    return items


def _junos_lldp(text: str) -> dict[str, str]:
    """The neighbor's system name (its chassis ID when it sends none) and port
    for each local port of ``show lldp neighbors``."""
    found: dict[str, list[str]] = {}
    before_chassis = 0  # columns before the chassis ID; 0 until the header
    for line in text.splitlines():
        columns = re.split(r"\s{2,}", line.strip())
        if columns[0] == "Local Interface":
            before_chassis = 2 if "Parent Interface" in columns else 1
            continue
        if not before_chassis or len(columns) < before_chassis + 2:
            continue
        chassis, port, *name = columns[before_chassis:]
        device = name[0].split(".")[0] if name else chassis
        found.setdefault(f"lldp {columns[0]}", []).append(f"{device.lower()} {port}")
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_JUNOS_VRRP = re.compile(r"^(?P<iface>\S+)\s+(?:up|down)\s+(?P<group>\d+)\s+(?P<state>[a-z]+)\b", re.IGNORECASE)
_JUNOS_VIP = re.compile(r"(?:^|\s)vip\s+(?P<ip>\S+)\s*$")


def _junos_vrrp(text: str) -> dict[str, str]:
    """The groups of ``show vrrp summary``: state and virtual addresses (each
    on a ``vip`` line of its own). The local address is left out."""
    groups: dict[str, tuple[str, list[str]]] = {}
    current = ""
    for line in text.splitlines():
        found = _JUNOS_VRRP.match(line)
        if found:
            current = f"vrrp {found['iface']} {found['group']}"
            groups[current] = (found["state"].capitalize(), [])
        vip = _JUNOS_VIP.search(line)
        if vip and current and _address(vip["ip"]):
            groups[current][1].append(_address(vip["ip"]))
    return {name: f"{state} {','.join(sorted(vips)) or '-'}" for name, (state, vips) in groups.items()}


def _junos_vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlans``: tag (the name when it has none) -> name.
    The newer layout starts a line with the routing instance. The member
    interfaces, on indented lines, are left out."""
    items: dict[str, str] = {}
    layout = ""
    for line in text.splitlines():
        words = line.split()
        if not words or line[0].isspace():
            continue
        if line.startswith("Routing instance"):
            layout = "instance"
        elif words[:2] == ["Name", "Tag"]:
            layout = "name"
        elif layout:
            instance = words.pop(0) if layout == "instance" else "default-switch"
            if not words:
                continue
            name = words[0]
            tag = words[1] if len(words) > 1 and words[1].isdigit() else name
            items[tag if instance == "default-switch" else f"{tag} ({instance})"] = name
    return items


_JUNOS_POE_ROW = re.compile(
    r"^(?P<port>[a-z]+-\d+/\d+/\d+)\s+(?:Enabled|Disabled)\s+(?P<oper>\S+)\s+.*\s(?P<class>\S+)\s*$"
)


def _junos_poe(text: str) -> dict[str, str]:
    """The ports of ``show poe interface``: operating status and class."""
    rows = (_JUNOS_POE_ROW.match(line) for line in text.splitlines())
    return {m["port"]: f"{m['oper'].lower()} {m['class'].lower()}" for m in rows if m}


# The switching areas and the reader of each: IOS, then Junos.
_TABLE_READERS = {
    "stp": _stp,
    "trunks": _trunks,
    "port_channels": _port_channels,
    "modules": _modules,
    "stack": _stack,
    "environment": _environment,
    "cdp_lldp": _layer2_neighbors,
    "fhrp": _fhrp,
    "vlans": _vlans,
    "poe": _poe,
    "err_disabled": _err_disabled,
}
_JUNOS_TABLE_READERS = {
    "stp": _junos_stp,
    "trunks": _junos_trunks,
    "port_channels": _junos_port_channels,
    "modules": _junos_modules,
    "stack": _junos_stack,
    "environment": _junos_environment,
    "cdp_lldp": _junos_lldp,
    "fhrp": _junos_vrrp,
    "vlans": _junos_vlans,
    "poe": _junos_poe,
}


def parse_state(
    device_type: str | None, outputs: dict[str, tuple[str, str]], areas: Iterable[str] = ALL_AREAS
) -> dict[str, dict[str, Any]]:
    """The state of a device from ``{command: (output, error type)}``: the
    ``areas`` asked for only (the others are left out, not ``absent``)."""
    show = get_driver(device_type).show_commands
    reads = show.state
    readers = _JUNOS_TABLE_READERS if show is JUNIPER_JUNOS else _TABLE_READERS
    plain = {command: (text.replace("\r", "").replace("\x00", ""), error) for command, (text, error) in outputs.items()}
    state = {
        "routes": _routes(str(device_type or ""), plain),
        "neighbors": _neighbors(reads, plain),
        "interfaces": _interfaces(reads, plain),
        "mac": _entries("mac", reads, plain),
        "arp": _entries("arp", reads, plain),
        # A platform without a reader for an area reads no command for it.
        **{area: _tables(area, reads, plain, readers.get(area)) for area in _TABLE_READERS},
    }
    wanted = set(areas)
    return {area: read for area, read in state.items() if area in wanted}


def summarise(state: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A state without its items."""
    return {area: {key: value for key, value in read.items() if key != "items"} for area, read in state.items()}


# ── What differs ─────────────────────────────────────────────────────────────

_GOOD = {"neighbors": ("Established", "Full", "2-Way", "Up"), "interfaces": ("up",)}


def _stp_worse(before: str, after: str | None) -> bool:
    if " via " in before:  # the root bridge or root port of a VLAN
        return after != before
    if not before.endswith("FWD"):
        return False
    return after is None or after.split()[-1] not in ("FWD", "LRN", "LIS")  # learning and listening are settling


def _vlan_set(text: str) -> set[int]:
    ids: set[int] = set()
    for part in text.split(","):
        low, _, high = part.partition("-")
        if low.isdigit():
            ids.update(range(int(low), int(high or low) + 1))
    return ids


def _trunk_worse(before: str, after: str | None) -> bool:
    """A trunk that is gone or no longer trunking, a VLAN that left the
    forwarding list, or another native VLAN."""
    if after is None:
        return True
    old, new = before.split(), after.split()
    if len(old) < 10 or len(new) < 10:
        return False
    return (
        (old[1] == "trunking" and new[1] != "trunking")
        or old[3] != new[3]
        or bool(_vlan_set(old[-1]) - _vlan_set(new[-1]))
    )


def _channel_worse(before: str, after: str | None) -> bool:
    """A channel that was up and is not, or a member that was bundled
    (``P``) and is now neither bundled nor still joining (``w``). A Junos
    value is one member's state, judged the same way (``_JOINING``)."""
    if before in (_BUNDLED, "Collecting", "Distributing", "Attached", "Waiting", "Detached"):
        return before == _BUNDLED and after not in (_BUNDLED, *_JOINING)
    if after is None:
        return True
    old, new = before.split(), after.split()
    if "U" in old[0] and "U" not in new[0]:
        return True
    now = {name: flag for name, flag in _MEMBER.findall(" ".join(new[2:]))}
    return any(flag == "P" and now.get(name) not in ("P", "w") for name, flag in _MEMBER.findall(" ".join(old[2:])))


def _module_healthy(value: str) -> bool:
    """The upgrade route's rule on a ``model status [role]`` value: ``ok``,
    or ``Provisioned`` on an in-chassis standby supervisor. A Junos slot is
    ``Online``."""
    if value == "Online":
        return True
    from netcontrol.routes.upgrades import _module_status_ok

    parts = value.split()
    role = parts.pop() if len(parts) > 2 and parts[-1].startswith("inchassis") else None
    return _module_status_ok({"status": " ".join(parts[1:]), "role": role})


def _module_worse(before: str, after: str | None) -> bool:
    """A module that was healthy (``ok``, or an in-chassis standby idling as
    ``Provisioned``) and is gone or not; one still ``booting`` (Junos
    ``Onlining``) is settling. Junos ``Present`` is a loss: it also says the
    release does not support the card."""
    if not _module_healthy(before):
        return False
    return after is None or not (_module_healthy(after) or after == "Onlining" or "booting" in after.split())


def _stack_worse(before: str, after: str | None) -> bool:
    """A member that was ``Ready`` and is gone or not (``Progressing`` and
    ``Syncing`` are settling); the redundancy mode that fell from SSO or a
    peer that is no longer ``STANDBY HOT`` (``STANDBY COLD`` is still
    syncing). A Junos member was present and is not; a change of role is no
    loss."""
    if before.split()[0] == _PRESENT:
        return after is None or after.split()[0] != _PRESENT
    if " " in before and before.split()[0].islower():  # "sso STANDBY HOT"
        mode, _, peer = before.partition(" ")
        if after is None:
            return True
        now_mode, _, now_peer = after.partition(" ")
        return (mode == "sso" and now_mode != "sso") or (
            peer == "STANDBY HOT" and now_peer != "STANDBY HOT" and not now_peer.startswith("STANDBY COLD")
        )
    return before == "Ready" and (after is None or after not in ("Ready", "Progressing", "Syncing"))


_GOOD_POWER = ("good", "ok", "active")


def _environment_worse(before: str, after: str | None) -> bool:
    """A power supply or fan that was good and is gone or not."""
    return before.split()[-1] in _GOOD_POWER and (after is None or after.split()[-1] not in _GOOD_POWER)


def _neighbor_worse(before: str, after: str | None) -> bool:
    """A neighbor that is gone from its local port (another one on the port
    does not make up for it)."""
    return after is None or bool(set(before.split(", ")) - set(after.split(", ")))


def _fhrp_worse(before: str, after: str | None) -> bool:
    """A group that is gone, has fallen to ``Init``, ``Listen`` or ``Speak``,
    or has another virtual IP. Active to Standby is a change, not a loss."""
    if before.split()[0] not in ("Active", "Standby", "Master", "Backup"):
        return False
    if after is None:
        return True
    down = ("Init", "Listen", "Speak", "Disabled", "Idle", "Transition", "Bringup")
    return after.split()[0] in down or after.split()[-1] != before.split()[-1]


def _vlan_lost(before: str, after: str | None) -> bool:
    """A VLAN that was active and is not; a Junos value is the name alone, so
    one that is gone."""
    if " " not in before:
        return after is None
    return before.endswith(" active") and (after is None or not after.endswith(" active"))


def _poe_worse(before: str, after: str | None) -> bool:
    """A port that was ``on`` is not (``searching`` is settling)."""
    return before.startswith("on ") and (after is None or after.split()[0] not in ("on", "searching"))


_AREA_WORSE = {
    "stp": _stp_worse,
    "trunks": _trunk_worse,
    "port_channels": _channel_worse,
    "modules": _module_worse,
    "stack": _stack_worse,
    "environment": _environment_worse,
    "cdp_lldp": _neighbor_worse,
    "fhrp": _fhrp_worse,
    "vlans": _vlan_lost,
    "poe": _poe_worse,
}


def _worse(area: str, before: str | None, after: str | None) -> bool:
    """Whether a difference is a loss: a route that is gone, a neighbor or
    an interface that was up and no longer is, and what the three
    switching areas call one."""
    if area == "routes":
        return after is None
    if area == "err_disabled":  # a port that is err-disabled now and was not before
        return before is None and after is not None
    if area in _AREA_WORSE:
        return before is not None and _AREA_WORSE[area](before, after)
    good = _GOOD[area]
    return before in good and after not in good


def compare_states(before: dict[str, dict] | None, after: dict[str, dict] | None) -> list[dict[str, Any]]:
    """What differs, a row per area: ``result`` (``same``, ``changed``,
    ``not_compared``: not read before, or the platform has none; ``unread``:
    read before and not after), the counts, the ``error`` of the read that is
    missing, how many items changed (``total``) and were lost (``lost``), and
    the first ``MAX_LISTED`` of them, losses first."""
    rows: list[dict[str, Any]] = []
    for area, label in AREAS.items():
        if area not in _JUDGED and (before or after) and area not in (before or {}) and area not in (after or {}):
            continue  # states stored before the area existed
        old = (before or {}).get(area) or _area("failed", error="Not read")
        new = (after or {}).get(area) or _area("failed", error="Not read")
        row: dict[str, Any] = {
            "area": area,
            "label": label,
            "result": "same",
            "before": old["count"] if old["status"] == "ok" else None,
            "after": new["count"] if new["status"] == "ok" else None,
            "error": "",
            "total": 0,
            "lost": 0,
            "default_route_lost": False,
            "items": [],
        }
        rows.append(row)
        if old["status"] != "ok" or new["status"] != "ok":
            row["result"] = "unread" if old["status"] == "ok" else "not_compared"
            row["error"] = (
                old["error"] or ("" if old["status"] != "absent" else "This device has no such table")
                if old["status"] != "ok"
                else new["error"] or "Not read"
            )
            continue
        if old["items"] is None or new["items"] is None:
            row["result"] = "same" if old["count"] == new["count"] else "changed"
            row["lost"] = max(0, old["count"] - new["count"])
            continue
        changes = [
            {"item": name, "before": was, "after": now, "worse": _worse(area, was, now)}
            for name in old["items"].keys() | new["items"].keys()
            if (was := old["items"].get(name)) != (now := new["items"].get(name))
        ]
        changes.sort(key=lambda c: (not c["worse"], c["item"]))
        row["total"] = len(changes)
        row["lost"] = sum(1 for c in changes if c["worse"])
        row["items"] = changes[:MAX_LISTED]
        row["default_route_lost"] = area == "routes" and any(
            c["worse"] and c["item"].split(" ")[0] in DEFAULT_ROUTES for c in changes
        )
        if changes:
            row["result"] = "changed"
    return rows


def _named(row: dict[str, Any], most: int = 3) -> str:
    """The first few losses of a row: ``: Gi0/1, Gi0/2 and 4 more``."""
    names = [c["item"] for c in row["items"] if c["worse"]][:most]
    more = row["lost"] - len(names)
    return ": " + ", ".join(names) + (f" and {more} more" if more else "")


def judge(rows: list[dict[str, Any]], rule: StateRule) -> list[str]:
    """Why the differences of one device break ``rule``; empty when they do
    not. An area that was read before the change and not after it breaks the
    rule; one that was not read before is not judged."""
    limits = {
        "routes": rule.routes_lost_pct,
        "neighbors": rule.neighbors_lost,
        "interfaces": rule.interfaces_down,
        "mac": rule.mac_drop_pct,
        "arp": rule.arp_drop_pct,
        "stp": rule.stp_changes,
        "trunks": rule.trunk_losses,
        "port_channels": rule.port_channel_losses,
        "modules": rule.modules_lost,
        "stack": rule.stack_losses,
        "environment": rule.environment_losses,
        "cdp_lldp": rule.cdp_lldp_lost,
        "fhrp": rule.fhrp_losses,
        "vlans": rule.vlans_lost,
        "poe": rule.poe_lost,
        "err_disabled": rule.err_disabled_new,
    }
    reasons: list[str] = []
    for row in rows:
        area, limit = row["area"], limits.get(row["area"])
        if limit is None or row["result"] in ("same", "not_compared"):
            continue
        if row["result"] == "unread":
            reasons.append(f"{row['label']} could not be read after the change ({row['error']})")
        elif area == "neighbors" and row["lost"] > limit:
            reasons.append(f"Routing neighbors lost ({row['lost']}, limit {limit}){_named(row)}")
        elif area == "interfaces" and row["lost"] > limit:
            reasons.append(f"Interfaces down ({row['lost']}, limit {limit}){_named(row)}")
        elif area == "routes" and row["default_route_lost"]:
            reasons.append("The default route is lost")
        elif area in _AREA_WORSE or area == "err_disabled":
            if row["lost"] > limit:
                reasons.append(f"{row['label']}: {row['lost']} lost (limit {limit}){_named(row)}")
        elif area in ("routes", "mac", "arp"):
            small = area != "routes" and row["before"] < MIN_JUDGED_COUNT
            if not small and row["lost"] * 100 > limit * row["before"]:
                reasons.append(
                    f"{row['label']} lost ({row['lost']} of {row['before']}, limit {limit}%)"
                    + (_named(row) if row["items"] else "")
                )
    return reasons
