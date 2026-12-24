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
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from netcontrol.drivers import DriverCapabilityError, RouteTableCommands, get_driver
from netcontrol.drivers.base import vlan_csv
from netcontrol.drivers.cisco_xe import parse_stack_members
from netcontrol.drivers.juniper_junos import (
    MEMBER_PRESENT,
    chassis_environment,
    fpc_states,
    virtual_chassis_members,
)
from netcontrol.drivers.nxos_tables import nxos_environment, nxos_modules, nxos_stack
from netcontrol.drivers.show_commands import command_rejected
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


def follow_up_commands(
    device_type: str | None, outputs: dict[str, tuple[str, str]], areas: Iterable[str] = ALL_AREAS
) -> tuple[str, ...]:
    """Every command of a capture of ``areas`` that depends on what the first
    ones answered: the route table (``route_commands``) and a Netgear
    switch's per-VLAN spanning tree."""
    wanted = set(areas)
    commands = route_commands(device_type, outputs) if "routes" in wanted else ()
    if device_type == "netgear_prosafe" and "stp" in wanted:
        stp, vlans = (
            "\n".join(outputs.get(c, ("", ""))[0] for c in get_driver(device_type).show_commands.state[read])
            for read in ("stp", "vlans")
        )
        commands = (*commands, *_ng_vlan_stp_commands(stp.replace("\r", ""), vlans.replace("\r", "")))
    return commands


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
    answer into items (``None``: not an answer it can read, so the area
    failed). A command the device refuses is skipped; every one refused: the
    platform has no such table."""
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
            found = parse(text)
            if found is None:
                return _area("failed", error=f"The answer to '{command}' was not recognised")
            items.update(found)
    if not answered:
        return _area("absent")
    # A table too large to store item by item is compared by its size only.
    return _area("ok", count=len(items)) if len(items) > MAX_ROUTES else _area("ok", items=items)


_STP_ROOT = re.compile(
    r"^(?P<vlan>(?:VLAN|MST)\d+)\s+(?P<prio>\d+)\s+(?P<mac>[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})"
    r"(?:\s+\d+){4}(?:\s+(?:This bridge is root|(?P<port>\S+)))?\s*$",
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
    # NX-OS
    "Native": "native",
    "Vlans Allowed on Trunk": "allowed",
    "STP Forwarding": "fwd",
    "Vlans allowed": "allowed",  # EOS; last, so the longer headings win
}


def _trunks(text: str) -> dict[str, str]:
    """The trunks of ``show interfaces trunk`` (NX-OS: ``show interface
    trunk``): its tables joined per port. The encapsulation (IOS; EOS has
    none) and port-channel columns are left out; of an NX-OS trunk, the
    status, native VLAN and forwarding VLANs are kept. A long VLAN list
    continues on the next line."""
    tables: dict[str, dict[str, str]] = {"modes": {}, "allowed": {}, "active": {}, "fwd": {}}
    native: dict[str, str] = {}  # NX-OS: port -> its status and native VLAN
    table, port = "", ""
    status = 3  # the column of the status, after the encapsulation
    for line in text.splitlines():
        words = line.split()
        if not words:
            port = ""
            continue
        if words[0] == "Port":
            heading = " ".join(words[1:])
            table = next((name for head, name in _TRUNK_HEADS.items() if heading.startswith(head)), "")
            port = ""
            if table == "modes":
                status = 3 if "Encapsulation" in heading else 2
        elif not table:
            continue
        elif table == "native":
            if len(words) >= 3 and words[1].isdigit():
                native[words[0]] = f"{words[2]} native {words[1]}"
        elif line[0].isspace() and port and table != "modes":
            tables[table][port] += "," + "".join(words)
        elif table == "modes" and len(words) >= status + 2:
            port = words[0]
            tables["modes"][port] = f"{words[1]} {words[status]} native {words[status + 1]}"
        elif table != "modes" and len(words) >= 2:
            port = words[0]
            tables[table][port] = "".join(words[1:])
    return {
        name: f"{mode} allowed {_vlan_ranges(tables['allowed'].get(name, ''))}"
        f" active {_vlan_ranges(tables['active'].get(name, ''))} fwd {_vlan_ranges(tables['fwd'].get(name, ''))}"
        for name, mode in tables["modes"].items()
    } | {name: f"{mode} fwd {_vlan_ranges(tables['fwd'].get(name, ''))}" for name, mode in native.items()}


_CHANNEL = re.compile(r"^\s*\d+\s+(?P<name>Po\d+)\((?P<flags>\w+)\)\s*(?:Eth\s+)?(?P<rest>.*)$", re.IGNORECASE)
_MEMBER = re.compile(r"(\S+)\((\w+)\)")


def _port_channels(text: str) -> dict[str, str]:
    """The port-channels of ``show etherchannel summary`` (NX-OS: ``show
    port-channel summary``): bundle flags,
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
# "FAN 1 is OK", and a fixed classic switch's "POWER is OK" and "RPS is NOT PRESENT".
_FAN_LINE = re.compile(
    r"^(?P<name>(?:Switch\s+\d+\s+)?(?:FAN\b.*?|POWER|RPS))\s+is\s+(?P<status>.+?)\s*$", re.IGNORECASE
)
# An ISR G2 or older router: "Fan 1 OK, Low speed setting", "Fan 2 Low RPM".
_ROUTER_FAN = re.compile(r"^(?P<name>FAN \d+) (?P<status>(?!is\b)[A-Z][A-Z ]*?) ?(?:,.*)?$", re.IGNORECASE)
# "Internal Power Supply 1 12V Output Status: Normal"; a router with one bay
# has no number, and a PoE supply adds "POE -48V Voltage Status".
_ROUTER_SUPPLY = re.compile(
    r"^Internal Power Supply(?: (?P<number>\d+))? (?:(?P<poe>POE) -48V Voltage|12V Output) Status: (?P<status>.+)$",
    re.IGNORECASE,
)
_FAN_TRAY = re.compile(r"^(FM\d+)\s+(\S.*?)\s*$", re.IGNORECASE)


def _environment(text: str) -> dict[str, str]:
    """Power supplies and fans from ``show environment`` (classic IOS routers),
    ``show environment status`` (a modular chassis) and ``show environment
    all`` (a stackable): a status word each. A supply built into a fixed
    switch is the ``1  Built-in ... Good`` row of its table.
    Temperatures, watts, RPM and voltages are left out. A line repeated for
    another stack member is kept as ``fan #2``, so a healthy one never hides a
    failed one."""
    items: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        columns = re.split(r"\s{2,}", line)
        words = " ".join(line.split())
        fan = _FAN_LINE.match(words) or _ROUTER_FAN.match(words)
        supply = _ROUTER_SUPPLY.match(words)
        tray = _FAN_TRAY.match(line)
        if fan:
            name = fan["name"].lower()
            key, number = name, 1
            while key in items:
                number += 1
                key = f"{name} #{number}"
            items[key] = fan["status"].lower()
        elif supply:
            name = " ".join(filter(None, ("PS", supply["number"], "PoE" if supply["poe"] else "")))
            items[name] = supply["status"].lower()
        elif tray:
            items[f"fan {tray[1].upper()}"] = tray[2].lower()
        elif _PS_NAME.match(columns[0]) and len(columns) >= 5:  # PS1  model  ac  3200 W  active  good  good
            if columns[4].lower() != "n.a.":
                items[columns[0].upper()] = columns[4].lower()
        elif re.match(r"^\d+[A-Z]$", columns[0]) and len(columns) >= 4:  # 1A  PWR-C1-715WAC  serial  OK  Good ...
            items[f"PS {columns[0]}"] = columns[3].lower()
        elif columns[0].isdigit() and len(columns) >= 3 and columns[1] == "Built-in":  # 1  Built-in  Good
            items[f"PS {columns[0]}"] = columns[-1].lower()
    return items


# IOS-XR names a management port by its node: ``MgmtEth0/RP0/CPU0/0``.
_SHORT_NAME = re.compile(r"^([A-Za-z]{2})[A-Za-z-]*\s?(\d(?:[\d/.:]|RS?P(?=\d)|CPU(?=\d))*)$")
_CAPABILITIES = re.compile(r"^(?:[A-Z](?:,[A-Z])*|-)$")


def _short_name(name: str) -> str:
    """An interface as ``show interfaces trunk`` spells it: ``Gig 1/0/48``
    and ``GigabitEthernet1/0/48`` are ``Gi1/0/48``."""
    found = _SHORT_NAME.match(name)
    return f"{found[1].capitalize()}{found[2]}" if found else name


def _layer2_neighbors(text: str) -> dict[str, str]:
    """The neighbors of ``show cdp neighbors`` and ``show lldp neighbors``:
    the neighbor's device ID (without its domain or serial number) and port for each local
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
                if tokens[i].isdigit() and re.match(r"[A-Za-z]+\d+(?:/RS?P\d+/CPU\d+)?[\d/.:]*$", tokens[i - 1])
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
                f"{name.split('(')[0].split('.')[0].lower()} {_short_name(tail[-1])}"
            )
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_HSRP_STATES = ("Active", "Standby", "Init", "Initial", "Listen", "Speak", "Learn", "Disabled", "Master", "Backup")
_FHRP_WORDS = frozenset(state.lower() for state in _HSRP_STATES)


# Indented far past the legend, under an address column.
_FHRP_WRAPPED = re.compile(r"^\s{40}")


def _fhrp(text: str) -> dict[str, str]:
    """The groups of ``show standby brief`` or ``show hsrp brief`` (HSRP) and
    ``show vrrp brief`` or NX-OS ``show vrrp``: state and virtual IP.
    Priorities, the preempt flag, timers and the active and standby router
    addresses are left out. IOS-XR lists IPv6 groups, which reuse the
    numbers, under their own heading, and wraps a long row: the addresses
    that did not fit follow, one per line. AOS-CX names the family in the
    row, and a VRRP group address printed alone under it is the virtual IP."""
    protocol = ""
    if "Virtual IP" in text or "Standby addr" in text:
        protocol = "hsrp"
    elif re.search(r"(group|master|VR IP)[ -]addr", text, re.IGNORECASE):
        protocol = "vrrp"
    items: dict[str, str] = {}
    family = ""
    rows: list[list[str]] = []
    below_row = False  # the line right under a row
    for line in text.splitlines():
        tokens = [token for token in line.split() if token not in ("(conf)", "(cfg)")]  # how NX-OS got the IP
        alone = len(tokens) == 1 and bool(rows)
        if alone and (_FHRP_WRAPPED.match(line) or (below_row and protocol == "vrrp" and _address(tokens[0]))):
            rows[-1] += tokens
            below_row = False
        else:
            rows.append(tokens)
            below_row = True
    for tokens in rows:
        if tokens and tokens[0] in ("IPv4", "IPv6"):
            family = " ipv6" if tokens[0] == "IPv6" else ""
        if not protocol or len(tokens) < 5 or not tokens[1].isdigit() or tokens[0] == "Interface":
            continue
        state = next((t for t in tokens[2:] if t.lower() in _FHRP_WORDS), "")
        if state:
            own = family or (" ipv6" if "ipv6" in (t.lower() for t in tokens) else "")  # AOS-CX: one VRID per family
            items[f"{protocol} {tokens[0]} {tokens[1]}{own}"] = f"{state.capitalize()} {tokens[-1].lower()}"
    return items


_VLAN_ROW = re.compile(
    r"^(?P<id>\d+)\*?\s+(?P<name>\S.*?)\s+(?P<status>active|act/lshut|act/unsup|suspended|sus/lshut|sus/unsup)(?:\s|$)"
)


def _vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlan brief``: name and status. The ports column
    is left out (the trunks and interfaces areas cover ports). EOS marks a
    dynamic VLAN ``10*``; it is kept as ``10``."""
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


_ERR_DISABLED = re.compile(r"^(?P<port>\S+)\s+(?:.*?\s+)?err-?disabled\s+(?P<reason>\S+)")


def _err_disabled(text: str) -> dict[str, str]:
    """The ports of ``show interfaces status err-disabled`` (EOS:
    ``errdisabled``) and why."""
    return {m["port"]: m["reason"].lower() for line in text.splitlines() if (m := _ERR_DISABLED.match(line))}


def _supply_or_fan_read(device_type: str | None, area: dict[str, Any]) -> dict[str, Any]:
    """Classic IOS output differs per model: an answer with no supply or fan in
    it was not read, so that it never passes for all healthy."""
    if device_type == "cisco_ios" and area["status"] == "ok" and not area["count"]:
        return _area("failed", error="No power supply or fan status in the device's answer")
    return area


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
_JUNOS_BUNDLED = "Collecting distributing"
_JUNOS_JOINING = ("Waiting", "Attached", "Collecting")  # mux states on the way to bundled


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


_JUNOS_READERS: dict[str, Callable[[str], dict[str, str] | None]] = {
    "stp": _junos_stp,
    "trunks": _junos_trunks,
    "port_channels": _junos_port_channels,
    "modules": fpc_states,
    "stack": virtual_chassis_members,
    "environment": chassis_environment,
    "cdp_lldp": _junos_lldp,
    "fhrp": _junos_vrrp,
    "vlans": _junos_vlans,
    "poe": _junos_poe,
}


# ── Arista EOS ───────────────────────────────────────────────────────────────
# The EOS layouts that differ from IOS. Each reader writes the value shape of
# the IOS one, so the comparison treats both alike.


def _laid_out(heading: str, parse):
    """``parse`` for an answer that holds ``heading``. ``None`` for other text:
    a layout nobody can read must not pass as an empty table."""
    found = re.compile(heading, re.IGNORECASE | re.MULTILINE)
    return lambda text: parse(text) if not text.strip() or found.search(text) else None


_EOS_STP_HEADING = re.compile(r"^(?P<name>(?:MST|VLAN|VL)\d+)\s*$", re.IGNORECASE)
_EOS_STP_PORT = re.compile(
    r"^(?P<name>\S+)\s+(?P<role>root|designated|alternate|backup|master)\s+"
    r"(?P<state>forwarding|discarding|blocking|learning|listening|disabled)\b",
    re.IGNORECASE,
)
_EOS_STP_ROLES = {"root": "Root", "designated": "Desg", "alternate": "Altn", "backup": "Back", "master": "Mstr"}
_EOS_STP_STATES = {
    "forwarding": "FWD",
    "discarding": "BLK",
    "blocking": "BLK",
    "learning": "LRN",
    "listening": "LIS",
    "disabled": "DIS",
}


def _eos_stp(text: str) -> dict[str, str]:
    """The root and the ports of each instance of ``show spanning-tree``. The
    root port is the one with that role, ``-`` on the root bridge."""
    items: dict[str, str] = {}
    roots: dict[str, list[str]] = {}  # instance -> priority, address, port
    instance, in_root = "", False
    for line in text.splitlines():
        words = line.split()
        heading = _EOS_STP_HEADING.match(line.strip())
        if heading:
            instance, in_root = heading["name"].upper(), False
        elif not instance or not words:
            continue
        elif words[:2] == ["Root", "ID"] and len(words) >= 4:
            roots[instance], in_root = [words[-1], "", "-"], True
        elif words[:2] == ["Bridge", "ID"]:
            in_root = False
        elif in_root and words[0] == "Address":
            roots[instance][1] = words[-1].lower()
        elif port := _EOS_STP_PORT.match(line.strip()):
            role = _EOS_STP_ROLES[port["role"].lower()]
            items[f"{instance} {port['name']}"] = f"{role} {_EOS_STP_STATES[port['state'].lower()]}"
            if role == "Root" and instance in roots:
                roots[instance][2] = port["name"]
    for name, (priority, address, port_name) in roots.items():
        items[f"{name} root"] = f"{priority} {address or '-'} via {port_name}"
    return items


_EOS_CHANNEL = re.compile(
    r"^\s*(?:\d+\s+)?(?P<name>Po\d+)\((?P<flags>[^)]*)\)\s+(?P<protocol>[A-Za-z]+)(?:\(\S*\))?(?P<members>.*)$"
)
_EOS_MEMBER = re.compile(r"([A-Z][A-Za-z]*\d[\d/.]*)\(([^)]*)\)")


def _eos_member(name: str, flags: str) -> str:
    """A bundled member is ``P`` whatever else is said of it (``PG+``)."""
    flag = "P" if "P" in flags else "w" if "w" in flags else re.sub(r"\W", "", flags) or "D"
    return f"{name}({flag})"


def _eos_port_channels(text: str) -> dict[str, str]:
    """The port-channels of ``show port-channel dense``, as ``_port_channels``
    writes them; a long member list continues on the next line."""
    items: dict[str, tuple[str, str, list[str]]] = {}
    current = ""
    for line in text.splitlines():
        found = _EOS_CHANNEL.match(line)
        if found:
            current = found["name"]
            flags = re.sub(r"\W", "", found["flags"]) or "-"
            items[current] = (flags, found["protocol"], [])
        if current and (found or line[:1].isspace()):
            members = found["members"] if found else line
            items[current][2].extend(_eos_member(*member) for member in _EOS_MEMBER.findall(members))
    return {name: " ".join((flags, protocol, *sorted(members))) for name, (flags, protocol, members) in items.items()}


_EOS_MODULE_OK = ("ok", "active", "standby")


def _eos_modules(text: str) -> dict[str, str]:
    """The modules of ``show module``: model and status per module, an active
    or standby supervisor being ``ok`` (which one is which moves on a
    reload). A switch that prints no status table has no items."""
    models: dict[str, str] = {}
    states: dict[str, str] = {}
    table = ""
    for line in text.splitlines():
        words = line.split()
        if not words:
            table = ""
        elif words[0] == "Module":
            if "Model" in words:
                table = "model"
            elif "Status" in words:
                table = "status" if "Uptime" in words else "last"
            else:
                table = ""
        elif not table or line.lstrip().startswith("-") or len(words) < 2:
            continue
        elif table == "model" and len(words) >= 4 and words[1].isdigit():
            models[words[0]] = words[-2]
        elif table != "model":
            # A long module name is one space from its status.
            status = words[-1] if table == "last" else re.split(r"\s{2,}", line.split(None, 1)[1].strip())[0]
            status = "-".join(status.lower().split())
            states[words[0]] = "ok" if status in _EOS_MODULE_OK else status
    return {f"module {name}": f"{models.get(name, '-')} {status}" for name, status in states.items()}


_EOS_MLAG_STATE = {
    "state": ("mlag state", "active"),
    "negotiation status": ("mlag negotiation", "connected"),
    "peer-link status": ("mlag peer-link", "up"),
    "local-int status": ("mlag local-int", "up"),
}
_EOS_MLAG_PORT = re.compile(
    r"^\s*(?P<id>\d+)\s+(?:.*?\s)?(?P<state>active-full|active-partial|inactive|disabled|configured)(?:\s|$)",
    re.IGNORECASE,
)


def _eos_mlag(text: str) -> dict[str, str]:
    """MLAG from ``show mlag`` (nothing when no domain is configured) and
    ``show mlag interfaces`` (each MLAG port): ``Ready`` when healthy, else
    the word shown."""
    said: dict[str, str] = {}
    items: dict[str, str] = {}
    for line in text.splitlines():
        port = _EOS_MLAG_PORT.match(line)
        if port:
            state = port["state"].lower()
            items[f"mlag port {port['id']}"] = "Ready" if state == "active-full" else state
            continue
        key, _, value = line.partition(":")
        if value.strip():
            said.setdefault(key.strip().lower(), "-".join(value.split()))
    if "domain-id" in said:
        for key, (name, healthy) in _EOS_MLAG_STATE.items():
            if key in said:
                items[name] = "Ready" if said[key].lower() == healthy else said[key]
    return items


_EOS_POWER_ROW = re.compile(r"^\s*(?P<name>\d+)\s+\S.*\d(?:\.\d+)?W\s+(?P<status>[A-Za-z].*?)(?:\s{2,}.*)?$")
_EOS_FAN_ROW = re.compile(r"^\s*(?P<name>\S*\d\S*)\s+(?P<status>[A-Za-z]+(?: [A-Za-z]+)*?)(?=\s{2,}|\s+\d|\s*$)")


def _eos_environment(text: str) -> dict[str, str]:
    """The power supplies and fans of ``show system environment all``: a
    status word each. Models, watts, amps and speeds are left out."""
    items: dict[str, str] = {}
    table = ""
    for line in text.splitlines():
        words = line.split()
        if not words or line.rstrip().endswith(":"):
            table = ""
        elif "Supply" in words and "Capacity" in words:
            table = "power"
        elif "Status" in words and ("Fan" in words or "Tray" in words):
            table = "fan"
        elif table:
            row = (_EOS_POWER_ROW if table == "power" else _EOS_FAN_ROW).match(line)
            if row:
                name = f"{'PS' if table == 'power' else 'fan'} {row['name']}"
                items[name] = "-".join(row["status"].lower().split())
    return items


def _eos_lldp(text: str) -> dict[str, str]:
    """The neighbors of ``show lldp neighbors``, as ``_layer2_neighbors``
    writes them: port, device ID (without its domain), neighbor port, TTL."""
    found: dict[str, list[str]] = {}
    listing = False
    for line in text.splitlines():
        words = line.split()
        if "Neighbor Device ID" in line:
            listing = True
        elif listing and len(words) >= 4 and words[-1].isdigit():
            device = words[1] if _MAC.fullmatch(words[1]) else words[1].split(".")[0]
            found.setdefault(f"lldp {words[0]}", []).append(f"{device.lower()} {_short_name(' '.join(words[2:-1]))}")
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


def _eos_vrrp(text: str) -> dict[str, str]:
    """The groups of ``show vrrp brief``: state and virtual address (the last
    address of the line)."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        words = line.split()
        group = next((w for w in words[1:3] if w.isdigit()), "")
        state = next((w for w in words[2:] if w.lower() in (*_FHRP_WORDS, "stopped")), "")
        addresses = [a for a in (_address(w.split("/")[0]) for w in words) if a]
        if group and state and addresses:
            items[f"vrrp {words[0]} {group}"] = f"{state.capitalize()} {addresses[-1].lower()}"
    return items


_EOS_POE_ROW = re.compile(
    r"^(?P<port>[A-Za-z]+\d[\d/]*)\s.*?\s(?P<state>[A-Za-z]+(?:-[A-Za-z]+)?)\s+(?P<class>class\d|n/a|-+)(?:\s|$)",
    re.IGNORECASE,
)


def _eos_poe(text: str) -> dict[str, str]:
    """The ports of ``show poe``: state (``on`` when powered) and class.
    Watts, volts and temperatures are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        row = _EOS_POE_ROW.match(line)
        if row:
            state = row["state"].lower()
            items[row["port"]] = f"{'on' if state == 'powered' else state} {row['class'].lower()}"
    return items


def _eos_trunks(text: str) -> dict[str, str]:
    """``_trunks`` for EOS, which names a whole list ``All`` or ``None``."""
    return _trunks(re.sub(r"(?m)^(\S+[ \t]+)All[ \t]*$", r"\g<1>1-4094", text))


# ── IOS-XR tables that no other platform's reader matches ────────────────────

_XR_BUNDLE = re.compile(r"^(?P<name>Bundle-\S+)\s*$")
_XR_BUNDLE_STATUS = re.compile(r"^\s+Status:\s+(?P<status>\S.*?)\s*$")
_XR_BUNDLE_LACP = re.compile(r"^\s+LACP:\s+Operational\b")
# A member on this router; an mLACP peer's ports are the peer's to report.
_XR_BUNDLE_MEMBER = re.compile(r"^\s+(?P<name>\S+)\s+Local\s+(?P<state>\S+(?: \S+)*?)\s{2,}0x")


def _xr_bundles(text: str) -> dict[str, str]:
    """The bundles of ``show bundle``, spelled as ``_port_channels`` spells a
    port-channel: state, protocol and each member with its state."""
    found: dict[str, dict[str, Any]] = {}
    bundle: dict[str, Any] | None = None
    for line in text.splitlines():
        named = _XR_BUNDLE.match(line)
        if named:
            bundle = found[named["name"]] = {"status": "-", "protocol": "-", "members": []}
        elif bundle is None:
            continue
        elif status := _XR_BUNDLE_STATUS.match(line):
            bundle["status"] = status["status"].replace(" ", "-")
        elif _XR_BUNDLE_LACP.match(line):
            bundle["protocol"] = "LACP"
        elif member := _XR_BUNDLE_MEMBER.match(line):
            bundle["members"].append(f"{member['name']}({member['state'].replace(' ', '_')})")
    return {name: " ".join((b["status"], b["protocol"], *sorted(b["members"]))) for name, b in found.items()}


_XR_NODE = re.compile(r"^\d+/[A-Z0-9]+(?:/[A-Z0-9]+)*$")
_XR_ROLE = re.compile(r"\s*\((?:Active|Standby)\)")
# The states of a node that is running (``show platform``).
_XR_RUNNING = ("IOS XR RUN", "OPERATIONAL")


def _xr_modules(text: str) -> dict[str, str]:
    """The nodes of ``show platform``: type and state. Which route processor
    is active and the config state column are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        columns = re.split(r"\s{2,}", line.strip())
        if len(columns) >= 3 and _XR_NODE.match(columns[0]):
            items[columns[0]] = f"{_XR_ROLE.sub('', columns[1])} {columns[2]}"
    return items


_XR_PAIR = re.compile(
    r"^\s*(?P<one>\d+/\w+/CPU\d+)(?:\([A-Z]\))?\s+(?P<two>\d+/\w+/CPU\d+)(?:\([A-Z]\))?\s*"
    r"\(\s*(?:Node )?(?P<state>Ready|Not Ready)\b"
)


def _xr_redundancy(text: str) -> dict[str, str]:
    """The node pairs of ``show redundancy summary``: standby ready or not.
    Which of the two is active (it may move on a reload) and the NSR state
    are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _XR_PAIR.match(line)
        if found:
            pair = " and ".join(sorted((found["one"], found["two"])))
            items[pair] = found["state"].replace(" ", "")
    return items


_XR_SUPPLY = re.compile(
    r"^\s*(?P<name>\d+/P[MST]\d+(?:-PM\d+)?(?:/[A-Z0-9]+)*?)(?:/SP)?\s+\S+"
    # A fixed supply may print no volts or amps at all, only its status.
    r"(?:(?:\s+(?:\d+(?:[./]\d+)*|N/A))+\s+(?P<status>[A-Za-z].*?)|\s+(?P<bare>OK|OFFLINE|FAILED.*?))\s*$"
)
_XR_FAN = re.compile(r"^\s*(?P<name>\d+/FT\d+)(?:/SP)?\s+.*?\S(?P<speeds>(?:\s+(?:\d+|-))+)\s*$")


def _xr_environment(text: str) -> dict[str, str]:
    """Power supplies and fan trays from ``show environment``: a supply's
    status word, and whether every fan of a tray turns (``-`` is a fan with
    no reading). Volts, amps, speeds and temperatures are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        supply = _XR_SUPPLY.match(line)
        fan = _XR_FAN.match(line)
        if supply:
            items[f"PS {supply['name']}"] = " ".join((supply["status"] or supply["bare"]).split()).lower()
        elif fan:
            items[f"fan {fan['name']}"] = "ok" if all(s != "-" and int(s) for s in fan["speeds"].split()) else "stopped"
    return items


# ── Netgear managed switches ─────────────────────────────────────────────────
#
# Their tables as the M4250 / M4350 and M4300 CLI manuals print them. A layout
# the manuals do not print (the LAG summary) is read by its ruler of dashes.

_PORT = r"(?:lag \d+|\d+(?:/\d+){1,2})"
_PORT_NAMES = re.compile(_PORT, re.IGNORECASE)


def _ruled(text: str, columns: int) -> list[list[str]]:
    """The rows under a ruler of ``columns`` groups of dashes, cut at its
    columns, up to the first empty line."""
    rows: list[list[str]] = []
    starts: list[int] = []
    for line in text.splitlines():
        dashes = [m.start() for m in re.finditer(r"-+", line)]
        if len(dashes) == columns and not line.replace("-", "").strip():
            starts = dashes
        elif not line.strip():
            starts = []
        elif starts:
            ends = [*starts[1:], None]
            rows.append([line[start:end].strip() for start, end in zip([0, *starts[1:]], ends)])
    return rows


_NG_STP_HEADING = re.compile(r"^(?:VLAN\s+(\d+)(?:\s+Priority\s+(\d+))?|#+\s*MST\s+(\d+)\b.*)$", re.IGNORECASE)
_NG_STP_ROLE = r"(Root|Designated|Desg|Alternate|Altn|Backup|Back|Master|Mstr|Disabled)"
_NG_STP_STATE = r"(Forwarding|Discarding|Blocking|Learning|Listening|Disabled)"
# "show spanning-tree active": admin state, priority, cost, then state and role.
_NG_STP_ACTIVE = re.compile(
    rf"^(?P<name>{_PORT})\s+(?:Enabled|Disabled)\s+\d+\.\d+\s+\d+\s+(?P<state>{_NG_STP_STATE})\s+"
    rf"(?P<role>{_NG_STP_ROLE})\b",
    re.IGNORECASE,
)
# "show spanning-tree vlan": role and state, then cost and priority.
_NG_STP_VLAN = re.compile(
    rf"^(?P<name>{_PORT})\s+(?P<role>{_NG_STP_ROLE})\s+(?P<state>{_NG_STP_STATE})\s+\d+\s+\d+\.\d+",
    re.IGNORECASE,
)
# The device's words as the IOS table abbreviates them, so one rule judges both.
_NG_STP_WORDS = {
    "designated": "Desg",
    "alternate": "Altn",
    "backup": "Back",
    "master": "Mstr",
    "disabled": "Dis",
    "forwarding": "FWD",
    "discarding": "BLK",
    "blocking": "BLK",
    "learning": "LRN",
    "listening": "LIS",
}
_NG_STP_STATES = {**_NG_STP_WORDS, "disabled": "DIS"}
_NG_PER_VLAN = re.compile(r"(?:enabled protocol|Mode:)\s*r?pvst", re.IGNORECASE)


def _ng_stp(text: str) -> dict[str, str]:
    """The root (priority, address, root port) of each VLAN or MST instance
    and the role and state of each port, as ``_stp`` spells them. Costs,
    timers and the switch's own bridge ID are left out."""
    items: dict[str, str] = {}
    name = header_priority = ""
    root: dict[str, str] = {}
    in_root = False

    def close() -> None:
        if name and root.get("mac"):
            items[f"{name} root"] = (
                f"{root.get('prio') or header_priority or '-'} {root['mac']} via {root.get('port', '-')}"
            )

    for raw in text.splitlines():
        line = raw.strip()
        heading = _NG_STP_HEADING.match(line)
        if heading:
            close()
            name = f"VLAN{int(heading[1]):04d}" if heading[1] else f"MST{heading[3]}"
            header_priority, root, in_root = heading[2] or "", {}, False
            continue
        started = re.match(r"^Root\s?ID\b\s*(.*)$", line, re.IGNORECASE)
        if started:
            in_root, line = True, started[1]
        elif re.match(r"^(?:Bridge\s?ID|Interface|Name)\b", line, re.IGNORECASE):
            in_root = False
        if in_root:
            if found := re.match(r"^Priority\s+(\d+)", line, re.IGNORECASE):
                root["prio"] = found[1]
            elif found := re.match(r"^Address\s+([0-9A-Fa-f:.]+)$", line, re.IGNORECASE):
                root["mac"] = found[1].lower()
            elif found := re.match(r"^Port\s+(.+)$", line, re.IGNORECASE):
                port = _PORT_NAMES.search(found[1])
                root["port"] = port[0] if port else "-"
            continue
        row = _NG_STP_ACTIVE.match(line) or _NG_STP_VLAN.match(line)
        if row and name:
            role = row["role"].lower()
            state = row["state"].lower()
            items[f"{name} {row['name']}"] = (
                f"{_NG_STP_WORDS.get(role, role.capitalize())} {_NG_STP_STATES.get(state, state.upper())}"
            )
    close()
    return items


def _ng_vlan_stp_commands(stp: str, vlans: str) -> tuple[str, ...]:
    """The per-VLAN spanning tree reads, when the switch says it runs one:
    every VLAN of the VLAN read, as few commands as their length allows."""
    if not _NG_PER_VLAN.search(stp):
        return ()
    ids = _vlan_ranges(",".join(_ng_vlans(vlans)))
    if ids == "none":
        return ()
    lists = [""]
    for part in ids.split(","):
        if lists[-1] and len(lists[-1]) + len(part) > 160:
            lists.append("")
        lists[-1] += f",{part}" if lists[-1] else part
    return tuple(f"{_NG_VLAN_STP} {vlan_list}" for vlan_list in lists)


_NG_VLAN_STP = "show spanning-tree vlan"
_NG_TRUNK = re.compile(rf"^(?P<name>{_PORT})\s+(?P<pvid>\d+)\s+(?P<allowed>All|None|\d[\d,-]*)(?:\s+(?:Yes|No))?$")


def _ng_trunks(text: str) -> dict[str, str]:
    """The ports of ``show interfaces switchport trunk``: native VLAN and
    allowed list. A long list continues on the next line."""
    ports: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        found = _NG_TRUNK.match(line.strip())
        if found:
            current = found["name"]
            allowed = "1-4093" if found["allowed"] == "All" else found["allowed"]
            ports[current] = [found["pvid"], allowed]
        elif current and line[:1].isspace() and re.fullmatch(r"[\d,-]+", line.strip()):
            ports[current][1] += "," + line.strip()
        else:
            current = ""
    return {name: f"trunking native {pvid} allowed {_vlan_ranges(allowed)}" for name, (pvid, allowed) in ports.items()}


def _ng_port_channels(text: str) -> dict[str, str]:
    """The LAGs of ``show port-channel brief``, spelled as ``_port_channels``
    spells them: up (``SU``) or down, the type, and each member bundled
    (``P``) when it is among the active ports."""
    lags: dict[str, tuple[str, str, list[str], set[str]]] = {}
    current = ""
    for cells in _ruled(text, 7):
        name, _, link, _, kind, members, active = cells
        if _PORT_NAMES.fullmatch(name):
            current = name
            lags[current] = ("SU" if link.lower() == "up" else "SD", kind or "-", [], set())
        if current:
            lags[current][2].extend(_PORT_NAMES.findall(members))
            lags[current][3].update(_PORT_NAMES.findall(active))
    return {
        name: " ".join((flags, kind, *sorted(f"{port}({'P' if port in active else 'D'})" for port in members)))
        for name, (flags, kind, members, active) in lags.items()
    }


_NG_SWITCH = re.compile(
    r"^\s*(?P<unit>\d+)\s+.*?\b(?P<status>OK|Unsupported|Code Mismatch|Config Mismatch|SDM Mismatch|STM Mismatch"
    r"|Not Present|Updating Code)\b"
)


def _ng_stack(text: str) -> dict[str, str]:
    """The status of each unit of ``show switch``. Which unit manages the
    stack moves on a reload and is left out."""
    return {f"switch {m['unit']}": m["status"] for line in text.splitlines() if (m := _NG_SWITCH.match(line))}


_NG_UNIT_ROW = re.compile(
    r"^(?P<unit>\d+)\s+\d+\s+(?P<name>.+?)\s+(?:Fixed|Removable)\s+(?:(?:\d+%?|N/A|--)\s+){0,2}(?P<state>[A-Za-z].*)$"
)


def _ng_environment(text: str) -> dict[str, str]:
    """The fans and power modules of ``show environment``, per unit.
    Temperatures, speeds and duty levels are left out."""
    items: dict[str, str] = {}
    kind = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.endswith(":"):
            heading = line.lower()
            kind = "fan" if heading.startswith("fans") else "power" if heading.startswith("power ") else ""
        elif kind and (row := _NG_UNIT_ROW.match(line)):
            items[f"unit {row['unit']} {kind} {row['name']}"] = row["state"].capitalize()
    return items


_NG_ISDP = re.compile(rf"^(?P<device>\S+)?\s*\b(?P<local>{_PORT})\s+\d+\s+.*\s(?P<port>\S+)$")


def _ng_layer2_neighbors(text: str) -> dict[str, str]:
    """The neighbors of ``show isdp neighbors`` (stored as CDP) and ``show
    lldp remote-device all``: name (without its domain) and port for each
    local port. An LLDP neighbor that sends no name keeps its chassis ID."""
    found: dict[str, list[str]] = {}

    def add(protocol: str, local: str, name: str, port: str) -> None:
        found.setdefault(f"{protocol} {local}", []).append(f"{name.split('.')[0].lower()} {_short_name(port)}")

    if "Holdtime" in text:
        alone = ""
        for raw in text.splitlines():
            line = raw.strip()
            row = _NG_ISDP.match(line)
            if row and (row["device"] or alone):
                add("cdp", row["local"], row["device"] or alone, row["port"])
            alone = line if len(line.split()) == 1 and line.strip("-") else ""
    elif "RemID" in text:
        for local, remote, chassis, port, name in _ruled(text, 5):
            if _PORT_NAMES.fullmatch(local) and remote and (name or chassis):
                add("lldp", local, name or chassis, port or "-")
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_NG_VRRP = re.compile(
    r"^(?P<iface>(?:vlan\s*)?\d+(?:/\d+)*)\s+(?P<vrid>\d+)\s+(?P<ip>[\d.]+)\s+(?P<mode>Enabled?|Disabled?)\s+"
    r"(?P<state>[A-Za-z]+)$",
    re.IGNORECASE,
)
_NG_VRRP3 = re.compile(
    r"^(?P<iface>(?:vlan\s*)?\d+(?:/\d+)*)\s+(?P<vrid>\d+)\s+(?P<family>IPv[46])\s+\d+\s+\S+\s+[YN]\s+[YN]\s+"
    r"(?P<state>[A-Za-z]+)\s+(?P<ip>[0-9A-Fa-f:.]+)$",
    re.IGNORECASE,
)
# The M4350 manual's words for the states the M4300 one calls master and backup,
# and the long forms of Init the M4300 one prints.
_NG_VRRP_STATES = {"primary": "Master", "secondary": "Backup", "initialize": "Init", "initialized": "Init"}


def _ng_fhrp(text: str) -> dict[str, str]:
    """The groups of ``show ip vrrp interface brief`` (``vrrp``) and ``show
    vrrp brief`` (``vrrp3``): state, ``Disabled`` for a group turned off, and
    virtual address."""
    items: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if row := _NG_VRRP.match(line):
            key = f"vrrp {row['iface']} {row['vrid']}"
            state = "Disabled" if row["mode"].lower().startswith("disable") else row["state"]
        elif row := _NG_VRRP3.match(line):
            key = f"vrrp3 {row['iface']} {row['vrid']} {row['family'].lower()}"
            state = row["state"]
        else:
            continue
        items[key] = f"{_NG_VRRP_STATES.get(state.lower(), state.capitalize())} {row['ip'].lower()}"
    return items


_NG_VLAN = re.compile(r"^(?P<id>\d+)\s+(?:(?P<name>\S.*?)\s+)?(?:Default|Static|Dynamic\b.*)$")


def _ng_vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlan brief``: name. A VLAN listed exists, so each
    is ``active``; the column after the name is how it was made."""
    rows = (_NG_VLAN.match(line.strip()) for line in text.splitlines())
    return {m["id"]: f"{m['name'] or '-'} active" for m in rows if m}


_NG_POE = re.compile(
    rf"^(?P<port>{_PORT})\s+(?:Yes|No)\s+\d+\s+(?P<class>\d+|Unknown)\s+(?:\d+\s+){{3}}"
    r"(?P<status>Delivering Power|Searching|Disabled|Other Fault|Fault|Test)\b"
)


def _ng_poe(text: str) -> dict[str, str]:
    """The ports of ``show poe port info all``: status and class. Watts,
    current, voltage and the error column are left out."""
    rows = (_NG_POE.match(line.strip()) for line in text.splitlines())
    return {m["port"]: f"{m['status']} {m['class']}" for m in rows if m}


_NG_ERR_DISABLED = re.compile(rf"^(?P<port>{_PORT})\s+(?P<reason>[A-Za-z]\S*(?: [A-Za-z]\S*)*?)(?:\s+\d+)?$")


def _ng_err_disabled(text: str) -> dict[str, str]:
    """The ports of ``show interfaces status err-disabled`` and why, without
    the seconds left until recovery."""
    rows = (_NG_ERR_DISABLED.match(line.strip()) for line in text.splitlines())
    return {m["port"]: m["reason"].lower() for m in rows if m}


# ── Cisco NX-OS tables that are laid out unlike IOS ─────────────────────────


_NXOS_PORT_ROW = re.compile(r"^(?P<port>(?:Eth|Po|port-channel|mgmt)\d[\d/.]*)\s+(?P<rest>\S.*?)\s*$", re.IGNORECASE)
# Everything up to the status word, for a row where one space sets it off from the reason.
_NXOS_THROUGH_STATUS = re.compile(r"^.*(?<!\S)(?:down|err-?disabled|\w+err)\s+(?=\S)", re.IGNORECASE)


def _nxos_err_disabled(text: str) -> dict[str, str]:
    """The ports of ``show interface status err-disabled`` and why: the last
    column. Every port row counts, whatever its status word, which may name
    the cause (``linkFlapErr``)."""
    rows = (_NXOS_PORT_ROW.match(line) for line in text.splitlines())
    return {m["port"]: _NXOS_THROUGH_STATUS.sub("", re.split(r"\s{2,}", m["rest"])[-1]).lower() for m in rows if m}


# Reads one answer into items; ``None``: a layout it cannot read.
_Reader = Callable[[str], dict[str, str] | None]

# Area -> the common reader of its answers.
_READERS: dict[str, _Reader] = {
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
_EOS_READERS: dict[str, _Reader] = {
    "stp": _laid_out(r"spanning[ -]tree|^(?:MST|VL|VLAN)\d+\s*$", _eos_stp),
    "trunks": _laid_out(r"^Port\s+(?:Mode|Vlans)\b", _eos_trunks),
    "port_channels": _laid_out(r"Port-Channel\s+Protocol", _eos_port_channels),
    "modules": _laid_out(r"^Module\s.*\b(?:Model|Status)\b", _eos_modules),
    "stack": _laid_out(r"\bmlag\b", _eos_mlag),
    "environment": _laid_out(r"Supply\s.*Capacity|(?:Fan|Tray)\s+Status", _eos_environment),
    "cdp_lldp": _laid_out(r"Neighbor Device ID", _eos_lldp),
    "fhrp": _laid_out(r"^Interface\s.*\bState\b", _eos_vrrp),
    "vlans": _laid_out(r"^VLAN\s+Name\s+Status", _vlans),
    "poe": _laid_out(r"\bPSE\b|\bState\b.*\bClass\b", _eos_poe),
    "err_disabled": _laid_out(r"^Port\s.*\bStatus\b", _err_disabled),
}
_NXOS_READERS: dict[str, _Reader] = {
    "modules": nxos_modules,
    "stack": nxos_stack,
    "environment": nxos_environment,
    "err_disabled": _nxos_err_disabled,
}


# ── HPE Aruba AOS-CX ─────────────────────────────────────────────────────────
# Its layouts differ from the ones above. A line a reader does not know is
# left out. ``show vrrp brief`` is read by ``_fhrp``.

_CX_STP_HEADING = re.compile(r"^(MST\d+|VLAN\d+)\s*$", re.IGNORECASE)
_CX_STP_PORT = re.compile(
    r"^(?P<name>\S+)\s+(?P<role>Root|Designated|Alternate|Backup|Master|Disabled)\s+"
    r"(?P<state>Forwarding|Blocking|Learning|Listening|Disabled|Down)\b",
    re.IGNORECASE,
)
_CX_STP_ROLES = {"designated": "Desg", "alternate": "Altn", "backup": "Back", "master": "Mstr", "disabled": "Disa"}
_CX_STP_STATES = {"forwarding": "FWD", "blocking": "BLK", "learning": "LRN", "listening": "LIS"}


def _cx_stp(text: str) -> dict[str, str]:
    """The root of each instance or VLAN of ``show spanning-tree`` and the
    role and state of each port. The bridge's own ID, costs and BPDU counts
    are left out."""
    items: dict[str, str] = {}
    roots: dict[str, dict[str, str]] = {}
    instance, in_root = "", False
    for line in text.splitlines():
        heading = _CX_STP_HEADING.match(line.strip())
        if heading:
            instance, in_root = heading[1].upper(), False
            continue
        if not instance:
            continue
        label = line.strip().lower()
        if label.startswith(("root id", "regional root")):
            in_root = True
            roots[instance] = {"priority": "-", "mac": "-", "port": "-"}
        elif label.startswith("bridge id"):
            in_root = False
        if in_root:
            priority = re.search(r"Priority\s*:\s*(\d+)", line, re.IGNORECASE)
            mac = _MAC.search(line)
            if priority:
                roots[instance]["priority"] = priority[1]
            if mac:
                roots[instance]["mac"] = mac[0].lower()
        port = _CX_STP_PORT.match(line)
        if port:
            in_root = False
            role = port["role"].lower()
            state = _CX_STP_STATES.get(port["state"].lower(), "DIS")
            items[f"{instance} {port['name']}"] = f"{_CX_STP_ROLES.get(role, 'Root')} {state}"
            if role == "root" and instance in roots:
                roots[instance]["port"] = port["name"]
    for name, root in roots.items():
        items[f"{name} root"] = f"{root['priority']} {root['mac']} via {root['port']}"
    return items


_CX_INTERFACE = re.compile(r"^\s*(?:Interface|Aggregate)\s+(?P<name>\S+)\s+is\s+\S+")
_CX_VLAN_FIELD = re.compile(r"^\s*(?P<key>VLAN Mode|Native VLAN|Allowed VLAN List)\s*:\s*(?P<value>.*?)\s*$")


def _cx_trunks(text: str) -> dict[str, str]:
    """The trunk ports of ``show interface``: mode, native VLAN and allowed
    VLANs. The switch does not say which VLANs are forwarding."""
    ports: dict[str, dict[str, str]] = {}
    name = last = ""
    for line in text.splitlines():
        block = _CX_INTERFACE.match(line)
        if block:
            name, last = block["name"], ""
            continue
        field = _CX_VLAN_FIELD.match(line)
        if field and name:
            last = field["key"]
            ports.setdefault(name, {})[last] = field["value"]
        elif last == "Allowed VLAN List" and re.fullmatch(r"\s*[\d,\- ]+", line):  # a wrapped list
            ports[name][last] += "," + line.strip()
        else:
            last = ""
    items: dict[str, str] = {}
    for port, fields in ports.items():
        mode = fields.get("VLAN Mode", "").lower()
        if mode.startswith("native") or "trunk" in mode:
            allowed = _vlan_ranges(vlan_csv(fields.get("Allowed VLAN List", "")))
            items[port] = f"{mode} trunking native {fields.get('Native VLAN') or '-'} allowed {allowed}"
    return items


_CX_LAG_PORT = re.compile(r"^(?P<port>\d+/\d+/\d+)\s+(?P<lag>lag\d+)\b(?P<rest>.*)$")


def _cx_port_channels(text: str) -> dict[str, str]:
    """The LACP LAGs of ``show lacp interfaces``: each local member, bundled
    (``P``) or down (``D``). The partner table, port IDs and keys are left
    out."""
    lags: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        if line.lstrip().lower().startswith("partner"):
            break
        found = _CX_LAG_PORT.match(line)
        if not found:
            continue
        words = found["rest"].split()
        flags = next((w for w in words if re.fullmatch(r"[APFISLNOCDXE]{3,}", w)), "")
        if words and not words[-1].isdigit():  # the forwarding state column
            bundled = words[-1].lower() == "up"
        else:
            bundled = "C" in flags and "D" in flags
        lags.setdefault(found["lag"], {})[found["port"]] = "P" if bundled else "D"
    return {
        lag: " ".join(
            ("U" if "P" in members.values() else "D", "LACP", *sorted(f"{p}({f})" for p, f in members.items()))
        )
        for lag, members in lags.items()
    }


_CX_MODULE = re.compile(
    r"^\s*(?P<slot>\d+/\d+)\s+(?P<model>\S+)\s+.*?\S\s+"
    r"(?P<status>Ready|Active|Standby|Booting|Initializing|Present|Down|Failed|Faulty|Offline|Unsupported"
    r"|Diagnostic[ -]?\w*|Deinitializing|Empty)\b[^\n]*$",
    re.IGNORECASE,
)


def _cx_modules(text: str) -> dict[str, str]:
    """The modules of ``show module``: model and status per slot. A ready
    line module and an active or standby management module are all ``ok``:
    which one is active moves on a reload."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _CX_MODULE.match(line)
        if not found or found["status"].lower() == "empty":
            continue
        status = found["status"].lower()
        if status in ("ready", "active", "standby"):
            status = "ok"
        elif status in ("booting", "initializing"):
            status = "booting"
        items[f"slot {found['slot']}"] = f"{found['model']} {status}"
    return items


# A member that is not there has no MAC address.
_CX_VSF_MEMBER = re.compile(r"^(?P<id>\d+)\s+(?:(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\s+)?(?P<rest>[A-Za-z].*?)\s*$")
_CX_VSX = (
    ("vsx isl", re.compile(r"^\s*ISL (?:channel|State)\s*:\s*(\S+)", re.IGNORECASE)),
    ("vsx keepalive", re.compile(r"^\s*Keepalive State\s*:\s*(\S+)", re.IGNORECASE)),
)


def _cx_stack(text: str) -> dict[str, str]:
    """The members of ``show vsf`` (``Ready`` whatever their role: which one
    is conductor moves on a reload) and the ISL and keepalive state of
    ``show vsx status`` and ``show vsx brief``."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        member = _CX_VSF_MEMBER.match(line)
        if member:
            status = re.split(r"\s{2,}", member["rest"])[-1]
            role = status.split()[-1].lower()
            if role in ("conductor", "commander", "master", "standby", "member"):
                status = "Ready"
            elif role == "booting":
                status = "Progressing"
            items[f"member {member['id']}"] = status
        for name, pattern in _CX_VSX:
            found = pattern.match(line)
            if found:
                items[name] = found[1]
    return items


# A supply or fan is ``1/1`` or ``1/1/1``, and on some models a fan is
# ``System-1/1/1`` or ``LC1-1L``.
_CX_POWER_ROW = re.compile(r"^\s*(?P<unit>(?:[A-Za-z]+-?)?\d+(?:[/-]\d+[LR]?)+)\s+(?P<rest>.+)$")
_CX_POWER_STATUS = re.compile(
    r"(?<![\w-])(ok|ready|absent|empty|not present|input fault|output fault|fault(?:y|ed)?|fail(?:ed|ure)?"
    r"|warning|unsupported|uninitialized|unknown)(?![\w-])",
    re.IGNORECASE,
)


def _cx_environment(text: str) -> dict[str, str]:
    """The power supplies of ``show environment power-supply`` and the fans
    of ``show environment fan``: a status each. Speeds, RPM, watts and serial
    numbers are left out."""
    kind = "PS" if "PSU" in text else "fan"
    items: dict[str, str] = {}
    for line in text.splitlines():
        row = _CX_POWER_ROW.match(line)
        status = _CX_POWER_STATUS.search(row["rest"]) if row else None
        if row and status:
            word = status[1].lower()
            items[f"{kind} {row['unit']}"] = "ok" if word == "ready" else word
    return items


_CX_PORT_ROW = re.compile(r"^(?P<port>\d+/\d+/\d+)\s+(?P<rest>.+)$")
_CX_LLDP_ROW = re.compile(r"^(?P<port>\d+/\d+/\d+|mgmt)\s+(?P<chassis>\S+)\s+(?P<remote>\S+)")


def _cx_device(name: str) -> str:
    """A neighbor's name without its domain; an address stays whole."""
    return name.lower() if _address(name) or _MAC.fullmatch(name) else name.split(".")[0].lower()


def _cx_neighbors(text: str) -> dict[str, str]:
    """The neighbors of ``show lldp neighbor-info`` and ``show cdp
    neighbor-info``: name (else chassis ID) and port for each local port.
    TTLs, descriptions, platforms and capabilities are left out. The LLDP
    system name and the CDP columns are found by their headings."""
    found: dict[str, list[str]] = {}
    lldp = "CHASSIS-ID" in text.upper()
    name_at = device_at = port_at = -1
    for line in text.splitlines():
        if lldp:
            if "SYS-NAME" in line.upper():
                name_at = line.upper().index("SYS-NAME")
                continue
            row = _CX_LLDP_ROW.match(line)
            if row:
                # The system name may hold anything, so it is what is in its
                # column, after the TTL. A row whose columns do not line up is
                # kept under its chassis ID.
                aligned = name_at > 0 and re.search(r"\s\d+\s+$", line[:name_at])
                name = _cx_device((aligned and line[name_at:].strip()) or row["chassis"])
                found.setdefault(f"lldp {row['port']}", []).append(f"{name} {row['remote']}")
            continue
        heading = re.search(r"Device[ -]?ID", line, re.IGNORECASE)
        if heading and "port" in line.lower():
            device_at = heading.start()
            remote = re.search(r"(?:Port[ -]?ID|Remote[ -]Port)", line, re.IGNORECASE)
            port_at = remote.start() if remote else -1
            continue
        row = _CX_PORT_ROW.match(line)
        if row and device_at >= 0 and line[device_at:].split():
            value = _cx_device(line[device_at:].split()[0])
            if port_at >= 0 and line[port_at:].split():
                value += f" {line[port_at:].split()[0]}"
            found.setdefault(f"cdp {row['port']}", []).append(value)
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_CX_VLAN_ROW = re.compile(r"^(?P<id>\d+)\s+(?P<name>\S.*?)\s+(?:up|down)\s+(?P<reason>\S+)(?:\s|$)")


def _cx_vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlan``: name, and ``suspended`` when shut down by
    the configuration, else ``active`` (the status column only says whether a
    port is up; ``ArubaAOSCXDriver.parse_vlans`` reads it so too)."""
    return {
        m["id"]: f"{m['name']} {'suspended' if m['reason'].lower() == 'admin_down' else 'active'}"
        for line in text.splitlines()
        if (m := _CX_VLAN_ROW.match(line))
    }


_CX_POE_STATUS = re.compile(r"\b(delivering|searching|disabled|denied|fault\w*|test|other)\b", re.IGNORECASE)


def _cx_poe(text: str) -> dict[str, str]:
    """The ports of ``show power-over-ethernet brief``: ``on`` when power is
    delivered, else the status, and the class. Watts and priorities are left
    out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        row = _CX_PORT_ROW.match(line)
        status = _CX_POE_STATUS.search(row["rest"]) if row else None
        if row and status:
            word = status[1].lower()
            after = row["rest"][status.end() :].split()
            power_class = after[0] if after and re.fullmatch(r"[0-8]", after[0]) else "n/a"
            items[row["port"]] = f"{'on' if word == 'delivering' else word} {power_class}"
    return items


# Device type -> area -> the reader that replaces the common one.
_PLATFORM_READERS: dict[str, dict[str, _Reader]] = {
    "arista_eos": _EOS_READERS,
    "aruba_aoscx": {
        "stp": _cx_stp,
        "trunks": _cx_trunks,
        "port_channels": _cx_port_channels,
        "modules": _cx_modules,
        "stack": _cx_stack,
        "environment": _cx_environment,
        "cdp_lldp": _cx_neighbors,
        "vlans": _cx_vlans,
        "poe": _cx_poe,
    },
    "netgear_prosafe": {
        "stp": _ng_stp,
        "trunks": _ng_trunks,
        "port_channels": _ng_port_channels,
        "stack": _ng_stack,
        "environment": _ng_environment,
        "cdp_lldp": _ng_layer2_neighbors,
        "fhrp": _ng_fhrp,
        "vlans": _ng_vlans,
        "poe": _ng_poe,
        "err_disabled": _ng_err_disabled,
    },
    "cisco_xr": {
        "port_channels": _xr_bundles,
        "modules": _xr_modules,
        "stack": _xr_redundancy,
        "environment": _xr_environment,
    },
    "juniper_junos": _JUNOS_READERS,
    "cisco_nxos": _NXOS_READERS,
    "cisco_nxos_ssh": _NXOS_READERS,
}


def parse_state(
    device_type: str | None, outputs: dict[str, tuple[str, str]], areas: Iterable[str] = ALL_AREAS
) -> dict[str, dict[str, Any]]:
    """The state of a device from ``{command: (output, error type)}``: the
    ``areas`` asked for only (the others are left out, not ``absent``)."""
    reads = get_driver(device_type).show_commands.state
    plain = {command: (text.replace("\r", "").replace("\x00", ""), error) for command, (text, error) in outputs.items()}
    own = _PLATFORM_READERS.get(str(device_type or "").lower(), {})
    if "stp" in own:  # the per-VLAN reads follow_up_commands added
        more = tuple(sorted(c for c in plain if c.startswith(f"{_NG_VLAN_STP} ")))
        reads = {**reads, "stp": (*reads["stp"], *more)}
    readers = {**_READERS, **own}
    state = {
        "routes": _routes(str(device_type or ""), plain),
        "neighbors": _neighbors(reads, plain),
        "interfaces": _interfaces(reads, plain),
        "mac": _entries("mac", reads, plain),
        "arp": _entries("arp", reads, plain),
        **{area: _tables(area, reads, plain, parse) for area, parse in readers.items()},
    }
    state["environment"] = _supply_or_fan_read(device_type, state["environment"])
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
    if "native" not in old or "native" not in new:
        return False
    was, now = old.index("native"), new.index("native")
    trunking = ("trunking", "trnk-bndl")  # NX-OS: a port-channel's member
    return (
        (old[was - 1] in trunking and new[now - 1] not in trunking)
        or old[was + 1] != new[now + 1]
        or bool(_vlan_set(old[-1]) - _vlan_set(new[-1]))
    )


_BUNDLED = ("P", "Active")


def _channel_worse(before: str, after: str | None) -> bool:
    """A channel that was up and is not, or a member that was bundled
    (``P``; ``Active`` on IOS-XR) and is now neither bundled nor still
    joining (``w``). A Junos value is one member's state, judged the same
    way (``_JUNOS_JOINING``)."""
    if before in (_JUNOS_BUNDLED, "Collecting", "Distributing", "Attached", "Waiting", "Detached"):
        return before == _JUNOS_BUNDLED and after not in (_JUNOS_BUNDLED, *_JUNOS_JOINING)
    if after is None:
        return True
    old, new = before.split(), after.split()
    if "U" in old[0] and "U" not in new[0]:
        return True
    now = {name: flag for name, flag in _MEMBER.findall(" ".join(new[2:]))}
    return any(
        flag in _BUNDLED and now.get(name) not in (*_BUNDLED, "w") for name, flag in _MEMBER.findall(" ".join(old[2:]))
    )


def _module_healthy(value: str) -> bool:
    """The upgrade route's rule on a ``model status [role]`` value: ``ok``,
    or ``Provisioned`` on an in-chassis standby supervisor; on NX-OS also
    ``active``, ``standby`` and ``ha-standby``, which the supervisors and
    system controllers trade on a reload. An IOS-XR node is healthy when it
    runs, a Junos slot when it is ``Online``."""
    if value == "Online":
        return True
    from netcontrol.routes.upgrades import _module_status_ok

    if value.endswith(_XR_RUNNING):
        return True
    parts = value.split()
    role = parts.pop() if len(parts) > 2 and parts[-1].startswith("inchassis") else None
    status = " ".join(parts[1:])
    return status in ("active", "standby", "ha-standby") or _module_status_ok({"status": status, "role": role})


def _module_worse(before: str, after: str | None) -> bool:
    """A module that was healthy (``ok``, or an in-chassis standby idling as
    ``Provisioned``) and is gone or not; one still ``booting`` (NX-OS:
    ``initializing`` or ``testing``; Junos: ``Onlining``) is settling. Junos
    ``Present`` is a loss: it also says the release does not support the card."""
    if not _module_healthy(before):
        return False
    if after is None:
        return True
    settling = after == "Onlining" or "booting" in after.lower() or {"initializing", "testing"} & set(after.split())
    return not (_module_healthy(after) or settling)


# A healthy stack member, and a healthy VSX ISL and keepalive.
_STACK_GOOD = ("Ready", "In-Sync", "Keepalive-Established")


def _stack_worse(before: str, after: str | None) -> bool:
    """A member that was ``Ready`` (or a VSX link that was up) and is gone or
    not (``Progressing`` and ``Syncing`` are settling); the redundancy mode
    that fell from SSO or a peer that is no longer ``STANDBY HOT`` (``STANDBY
    COLD`` is still syncing). On NX-OS: an HA standby supervisor, the vPC
    peer or a vPC that was up and no longer is. A Netgear unit that was
    ``OK`` and is gone or not (``Updating Code`` is settling). A Junos
    member was present and is not; a change of role is no loss."""
    if before.split()[0] == MEMBER_PRESENT:
        return after is None or after.split()[0] != MEMBER_PRESENT
    if before == "OK":
        return after not in ("OK", "Updating Code")
    if before.startswith("mode "):
        if after is None:
            return True
        settling = any(word in after.lower() for word in ("sync", "initializ"))
        return before.endswith("standby HA standby") and after != before and not settling
    if before.startswith(("peer ", "vpc ")):
        return before in ("peer adjacency formed ok, peer is alive", "vpc up") and after != before
    if " " in before and before.split()[0].islower():  # "sso STANDBY HOT"
        mode, _, peer = before.partition(" ")
        if after is None:
            return True
        now_mode, _, now_peer = after.partition(" ")
        return (mode == "sso" and now_mode != "sso") or (
            peer == "STANDBY HOT" and now_peer != "STANDBY HOT" and not now_peer.startswith("STANDBY COLD")
        )
    return before in _STACK_GOOD and (after is None or after not in (*_STACK_GOOD, "Progressing", "Syncing"))


_GOOD_POWER = ("good", "ok", "active", "normal")


def _environment_worse(before: str, after: str | None) -> bool:
    """A power supply or fan that was good and is gone or not."""
    if before == "Operational":  # Netgear; "Not operational" ends in the same word
        return after != before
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
    down = ("Init", "Initial", "Listen", "Speak", "Disabled", "Stopped", "Idle", "Transition", "Bringup")
    return after.split()[0] in down or after.split()[-1] != before.split()[-1]


def _vlan_lost(before: str, after: str | None) -> bool:
    """A VLAN that was active and is not; a Junos value is the name alone, so
    one that is gone."""
    if " " not in before:
        return after is None
    return before.endswith(" active") and (after is None or not after.endswith(" active"))


def _poe_worse(before: str, after: str | None) -> bool:
    """A port that was ``on`` (Netgear: ``Delivering Power``) is not
    (``searching`` is settling)."""
    if before.startswith("Delivering Power "):
        return after is None or not after.startswith(("Delivering Power ", "Searching "))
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


def without_peer(state: dict[str, dict] | None) -> dict[str, dict]:
    """The part of a state that does not depend on the device's vPC peer:
    modules, supervisor redundancy, power supplies and fans."""
    own = {area: read for area, read in (state or {}).items() if area in ("modules", "stack", "environment")}
    stack = own.get("stack")
    if stack and stack["items"]:
        items = {name: text for name, text in stack["items"].items() if not name.startswith("vpc ")}
        own["stack"] = {**stack, "items": items, "count": len(items)}
    return own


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
