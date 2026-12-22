"""
compliance_checks.py -- the checks of ``config_check`` compliance rules.

Such a rule names a check instead of a pattern (``{"type": "config_check",
"check": "bgp_neighbor_password"}``). It is for a question a pattern cannot
answer: one about every neighbor, interface or community of a device, where
settings are inherited (peer groups, templates, areas) and which items there
are takes reading.

A check gets the sections of a running config (``config_blocks``) and returns
its items. ``netcontrol.routes.compliance`` turns them into a finding. In
doubt an item fails: a check never passes what it cannot read. The dialects
are Cisco IOS / IOS-XE, NX-OS, IOS-XR and ASA, and Arista EOS.

Pure (no I/O).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from netcontrol.integrations.pathtrace.device_config import RunningConfig
from netcontrol.integrations.pathtrace.ios_config import Block, blocks, network, read_interface, wildcard

RULE_TYPE = "config_check"

# What a check found: the config line that names the item ("" where that would
# show a secret) and whether it passes; None: the check leaves it out.
Item = tuple[str, bool | None]
Evaluator = Callable[[list[Block]], list[Item]]


@dataclass(frozen=True)
class Check:
    item: str  # what it checks every one of
    description: str  # what each of them must have
    evaluate: Evaluator


CHECKS: dict[str, Check] = {}


def _check(check_id: str, item: str, description: str) -> Callable[[Evaluator], Evaluator]:
    def register(evaluate: Evaluator) -> Evaluator:
        CHECKS[check_id] = Check(item, description, evaluate)
        return evaluate

    return register


# ── Reading a config ────────────────────────────────────────────────────────

# The line by which an interface takes settings from a template (IOS-XE) or a
# port profile (NX-OS), and the header of the section that holds them.
_TAKES = re.compile(r"(?:source template|inherit port-profile) (\S+)", re.IGNORECASE)
_TEMPLATE = re.compile(r"(?:template|port-profile(?: type \S+)?) (\S+)$", re.IGNORECASE)


def config_blocks(text: str) -> list[Block]:
    """The sections of a config, the lines an interface takes from a template
    among its own."""
    found = blocks(text)
    templates = {m[1]: list(block.children) for block in found if (m := _TEMPLATE.match(block.header))}
    for block in found if templates else []:
        taken = [m[1] for _indent, line in block.children if (m := _TAKES.match(line))]
        block.children.extend(child for name in taken for child in templates.get(name, []))
    return found


def _steps(block: Block) -> Iterator[tuple[str, ...]]:
    """Each line of a section with the lines it is nested under before it."""
    above: list[tuple[int, str]] = []
    for indent, line in block.children:
        while above and above[-1][0] >= indent:
            above.pop()
        above.append((indent, line))
        yield tuple(step for _indent, step in above)


def _word(lines: list[str], setting: str, *levels: str) -> str | None:
    """The word after a setting in ``lines`` ("" when it stands alone,
    "null" in its ``no`` form), None when they lack it. ``levels`` are what a
    line may start with before the setting: the first of them to have it decides."""
    for level in levels or ("",):
        given, negated = f"{level}{setting} ", f"{level}no {setting} "
        for line in lines:
            if f"{line} ".startswith(given):
                return next(iter(line[len(given) :].split()), "")
            if f"{line} ".startswith(negated):
                return "null"
    return None


def _on(word: str | None) -> bool:
    """Whether a setting whose word (``_word``) is this is turned on."""
    return word not in (None, "null", "disable", "inheritance-disable")


@dataclass
class _Interface:
    name: str
    nameif: str  # what the routing sections of an ASA call it; "" on another device
    lines: list[str]
    vrf: str
    addresses: list[str]
    idle: bool  # a loopback, or shut down: it meets no neighbor


def _interfaces(config: list[Block]) -> list[_Interface]:
    found: dict[str, _Interface] = {}
    for block in config:
        words = block.header.split()
        if words[0] != "interface" or len(words) < 2:
            continue
        name, lines = words[1], [line for _indent, line in block.children]
        read = read_interface(name, block.children, RunningConfig())
        idle = read.shutdown or name.lower().startswith("loopback")
        addresses = [address for address, _network in read.addresses]
        if _word(lines, "ip address") in ("dhcp", "negotiated", "pppoe"):
            # Placeholder for network-statement matching, never used to bind a socket.
            addresses.append("0.0.0.0")  # nosec B104
        found[name] = _Interface(name, _word(lines, "nameif") or "", lines, read.vrf, addresses, idle)
    for interface in found.values():
        lender = found.get(_word(interface.lines, "ip unnumbered") or "")
        if lender is not None:
            interface.addresses = interface.addresses or lender.addresses
    return list(found.values())


def _covers(interface: _Interface, address: str, mask: str | None) -> bool:
    """Whether a ``network`` statement covers an interface; one that cannot
    be read covers every interface. ``mask``: the wildcard (an ASA writes the
    subnet mask), None for a prefix or a classful network."""
    try:
        if mask:
            cidr = (network if interface.nameif else wildcard)(address, mask)
        elif "/" in address:
            cidr = address
        else:
            first = ipaddress.IPv4Address(address).packed[0]
            cidr = f"{address}/{0 if first == 0 else 8 if first < 128 else 16 if first < 192 else 24}"
        wanted = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return True
    return any(ipaddress.ip_address(own) in wanted for own in interface.addresses)


def _passive(process: list[str], interface: _Interface, command: str) -> bool:
    """Whether a routing process is passive on an interface: by the NX-OS
    ``command`` on it, a line of the process that names it, or by default."""
    names = (interface.name, interface.nameif)
    if command in interface.lines or any(f"passive-interface {name}" in process for name in names):
        return True
    if f"no {command}" in interface.lines or any(f"no passive-interface {name}" in process for name in names):
        return False
    return "passive-interface default" in process


# ── BGP ─────────────────────────────────────────────────────────────────────

# What has settings of its own: a neighbor (or the IOS or EOS peer group that
# looks like one), a range of them, a template, an IOS-XR group.
_BGP_OWNER = re.compile(
    r"(?:template )?(neighbor|bgp listen range|peer|peer-session|peer-policy|neighbor-group|session-group|af-group)"
    r" (interface \S+|(?!default )\S+)(?: (peer[- ]group \S+))?(?: (.+))?"
)
_BGP_TAKES = re.compile(r"(?:(?:inherit|use) (\S+)|peer[- ]group) (\S+)")
_BGP_VRF = re.compile(r"(?:address-family \S.* )?vrf (\S+)")

# A VRF ("" for none, and for a template or group) and an owner in it, such as
# "neighbor 192.0.2.1".
Owner = tuple[str, str]


def _with_inherited(owner: Owner, settings: dict[Owner, list[str]], seen: frozenset[Owner]) -> list[str]:
    """The settings of a neighbor, its own before those it inherits."""
    lines = list(settings.get(owner, []))
    for line in settings.get(owner, []):
        if taken := _BGP_TAKES.match(line):
            name = f"{taken[1] or 'neighbor'} {taken[2]}"
            group = (owner[0], name) if (owner[0], name) in settings else ("", name)
            if group not in seen:
                lines += _with_inherited(group, settings, seen | {group})
    return lines


def _bgp_neighbors(block: Block, local_as: str) -> Iterator[tuple[str, list[str], str]]:
    """Each neighbor of a ``router bgp`` section: the line that names it, its
    settings and the local AS."""
    settings: dict[Owner, list[str]] = {}
    vrf_as: dict[str, str] = {}
    for steps in _steps(block):
        vrf = next((m[1] for step in steps if (m := _BGP_VRF.match(step))), "")
        owners = [m for step in steps if (m := _BGP_OWNER.match(step))]
        if owners:
            kind, name, *own = owners[0].groups()
            nested = owners[0].string != steps[-1]
            lines = settings.setdefault((vrf, f"{kind} {name}"), [])
            lines.extend([steps[-1]] if nested else [line for line in own if line])
        elif steps[-1].startswith("local-as "):
            vrf_as[vrf] = steps[-1].split()[1]
    for (vrf, name), lines in settings.items():
        if name.startswith(("neighbor ", "bgp ")) and "peer-group" not in lines and "peer group" not in lines:
            everything = _with_inherited((vrf, name), settings, frozenset({(vrf, name)}))
            yield name + (f" vrf {vrf}" if vrf else ""), everything, vrf_as.get(vrf, local_as)


def _bgp_items(config: list[Block], wanted: tuple[str, ...], *, ebgp_only: bool = False) -> list[Item]:
    """The neighbors, each passing with one of the ``wanted`` settings."""
    items: list[Item] = []
    for block in config:
        if header := re.match(r"router bgp (\S+)", block.header):
            for name, lines, local_as in _bgp_neighbors(block, header[1]):
                exempt = _on(_word(lines, "shutdown")) or (ebgp_only and _word(lines, "remote-as") == local_as)
                items.append((name, None if exempt else any(_on(_word(lines, setting)) for setting in wanted)))
    return items


@_check(
    "bgp_neighbor_password",
    "BGP neighbor",
    "every BGP neighbor that is not shut down has a password or TCP-AO, its own or inherited",
)
def _bgp_neighbor_password(config: list[Block]) -> list[Item]:
    return _bgp_items(config, ("password", "keychain", "ao"))


@_check(
    "bgp_neighbor_policy",
    "BGP neighbor",
    "every BGP neighbor that is not shut down or in the local AS has a prefix list, route map or route policy",
)
def _bgp_neighbor_policy(config: list[Block]) -> list[Item]:
    return _bgp_items(config, ("prefix-list", "route-map", "route-policy"), ebgp_only=True)


# ── OSPF ────────────────────────────────────────────────────────────────────

_AREA = re.compile(r"\barea (\S+)")
_OSPF_INTERFACE = re.compile(r"ip (?:router )?ospf (?:(\S+) )?area (\S+)")
_OSPF_NETWORK = re.compile(r"network (\S+)(?: (\S+))? area (\S+)")


def _dotted_area(match: re.Match[str]) -> str:
    """``area 0`` and ``area 0.0.0.0`` as one."""
    try:
        return f"area {ipaddress.IPv4Address(int(match[1]) if match[1].isdecimal() else match[1])}"
    except ValueError:
        return match[0]


# The lines of each OSPF process, by its id and VRF ("" for none). A nested
# line comes with those it is under: "area 0.0.0.0 interface X cost 10".
OspfProcesses = dict[tuple[str, str], list[str]]


def _ospf_processes(config: list[Block]) -> OspfProcesses:
    found: OspfProcesses = {}
    for block in config:
        header = re.match(r"router ospf (\S+)(?: vrf (\S+))?", block.header)
        if not header:
            continue
        found.setdefault((header[1], header[2] or ""), [])
        for steps in _steps(block):
            vrf = header[2] or ""
            if steps[0].startswith("vrf "):
                vrf, steps = steps[0].split()[1], steps[1:]
            found.setdefault((header[1], vrf), []).append(_AREA.sub(_dotted_area, " ".join(steps)))
    return found


def _ospf_area(interface: _Interface, processes: OspfProcesses) -> tuple[list[str], str] | None:
    """The lines of the OSPF process an interface is in, and its area."""
    in_vrf = {process: lines for (process, vrf), lines in processes.items() if vrf == interface.vrf}
    for line in interface.lines:
        if own := _OSPF_INTERFACE.match(_AREA.sub(_dotted_area, line)):
            # EOS names no process.
            return in_vrf.get(own[1], []) if own[1] else next(iter(in_vrf.values()), []), own[2]
    for lines in in_vrf.values():
        for line in lines:
            statement = _OSPF_NETWORK.match(line)
            if statement and _covers(interface, statement[1], statement[2]):
                return lines, statement[3]
    return None


@_check(
    "ospf_authentication",
    "OSPF interface or virtual link",
    "every interface with OSPF neighbors, and every virtual link, has OSPF authentication on",
)
def _ospf_authentication(config: list[Block]) -> list[Item]:
    interfaces, processes = _interfaces(config), _ospf_processes(config)
    items: list[Item] = []
    for interface in interfaces:
        if found := _ospf_area(interface, processes):
            lines, area = found
            word = _word(interface.lines, "authentication", "ip ospf ", "ospf ")
            if word is None:
                word = _word(lines, "authentication", f"area {area} ")
            exempt = interface.idle or _passive(lines, interface, "ip ospf passive-interface")
            items.append((f"interface {interface.name}", None if exempt else _on(word)))
    idle = {interface.name for interface in interfaces if interface.idle}
    for lines in processes.values():
        links = dict.fromkeys(m[0] for line in lines if (m := re.match(r"area \S+ virtual-link \S+", line)))
        for link in links:
            word = _word(lines, "authentication", f"{link} ", "area 0.0.0.0 ", "")
            items.append((link, _on(word)))
        # IOS-XR: the interfaces of an area, settings by interface, area and process.
        shared: list[str] = []
        nested: dict[tuple[str, str], list[str]] = {}
        for line in lines:
            own = re.match(r"(area \S+ )interface (\S+)", line)
            (nested.setdefault((own[1], own[2]), []) if own else shared).append(line)
        for (area, name), own_lines in nested.items():
            levels = (f"{area}interface {name} ", area, "")
            exempt = name in idle or _on(_word([*own_lines, *shared], "passive", *levels))
            word = _word([*own_lines, *shared], "authentication", *levels)
            items.append((f"interface {name}", None if exempt else _on(word)))
    return items


# ── EIGRP ───────────────────────────────────────────────────────────────────

_EIGRP_NETWORK = re.compile(r"network (\S+)(?: (\S+))?")
_EIGRP_FAMILY = ("address-family ", "vrf ")

# The lines of each EIGRP process by "ip" or "ipv6", VRF ("" for none) and the
# process: an AS, a name or an NX-OS tag. A line of an ``af-interface`` section
# comes with its header: "af-interface default passive-interface".
EigrpProcesses = dict[tuple[str, str, str], list[str]]


def _eigrp_processes(config: list[Block], interfaces: list[_Interface]) -> EigrpProcesses:
    found: EigrpProcesses = {}
    for block in config:
        header = re.match(r"(ipv6 )?router eigrp (\S+)", block.header)
        if not header:
            continue
        for steps in _steps(block):
            family = " ".join(step for step in steps if step.startswith(_EIGRP_FAMILY))
            line = " ".join(step for step in steps if not step.startswith(_EIGRP_FAMILY))
            vrf = re.search(r"\bvrf (\S+)", family)
            protocol = "ipv6" if header[1] or family.startswith("address-family ipv6") else "ip"
            lines = found.setdefault((protocol, vrf[1] if vrf else "", header[2]), [])
            number = re.search(r"\bautonomous-system \d+", family)
            # NX-OS has one too, but its interface commands name the tag.
            if family.startswith("address-family ") or not line.startswith("autonomous-system "):
                lines.append(line or (number[0] if number else ""))
    for interface in interfaces:
        for line in interface.lines:
            if own := re.fullmatch(r"(ip|ipv6) (?:router )?eigrp (\S+)", line):
                found.setdefault((own[1], interface.vrf, own[2]), [])
    return found


def _in_eigrp(interface: _Interface, protocol: str, process: str, lines: list[str], named: bool) -> bool:
    """Whether an interface is in an EIGRP process of its VRF."""
    if protocol == "ipv6" and named:
        return any(line.startswith(("ipv6 address ", "ipv6 enable")) for line in interface.lines)
    if any(f"{protocol} {command} {process}" in interface.lines for command in ("router eigrp", "eigrp")):
        return True
    statements = [m for line in lines if (m := _EIGRP_NETWORK.fullmatch(line))]
    return any(_covers(interface, m[1], m[2]) for m in statements)


@_check(
    "eigrp_authentication",
    "EIGRP interface",
    "every interface with EIGRP neighbors has EIGRP authentication on (a mode and a key chain, or HMAC-SHA-256)",
)
def _eigrp_authentication(config: list[Block]) -> list[Item]:
    interfaces = _interfaces(config)
    processes = _eigrp_processes(config, interfaces)
    items: list[Item] = []
    for interface in interfaces:
        for (protocol, vrf, process), lines in processes.items():
            number = _word(lines, "autonomous-system") or process
            named = number != process and not process.isdecimal()
            if vrf != interface.vrf or not _in_eigrp(interface, protocol, process, lines, named):
                continue
            # Named mode, then (the process itself) NX-OS.
            levels = (f"af-interface {interface.name} ", "af-interface default ", "")
            mode, key = _word(lines, "authentication mode", *levels), _word(lines, "authentication key-chain", *levels)
            if not named:
                own = interface.lines
                mode = _word(own, f"authentication mode eigrp {number}", f"{protocol} ", "") or mode
                key = _word(own, f"authentication key-chain eigrp {number}", f"{protocol} ") or key
                key = key or _word(own, f"authentication key eigrp {number}")  # ASA
            exempt = (
                interface.idle
                or _passive(lines, interface, f"{protocol} passive-interface eigrp {process}")
                or any(_on(_word(lines, setting, *levels[:2])) for setting in ("passive-interface", "shutdown"))
            )
            secured = mode == "hmac-sha-256" or (mode == "md5" and _on(key))
            items.append((f"interface {interface.name}", None if exempt else secured))
    return items


# ── VTY lines ───────────────────────────────────────────────────────────────

_VTY_CLASS = re.compile(r"(ipv6 )?access-class (\S+) in\b", re.IGNORECASE)
_ACL_V4 = re.compile(r"(?:ip access-list (?:(?:standard|extended) )?|access-list )(\S+)", re.IGNORECASE)
_ACL_V6 = re.compile(r"ipv6 access-list (\S+)", re.IGNORECASE)


@_check(
    "vty_access_class",
    "VTY line",
    "every VTY line restricts inbound logins with an access-class naming an access list defined in the config",
)
def _vty_access_class(config: list[Block]) -> list[Item]:
    defined = {"": set[str](), "ipv6 ": set[str]()}
    for block in config:
        for family, pattern in (("", _ACL_V4), ("ipv6 ", _ACL_V6)):
            if found := pattern.match(block.header):
                defined[family].add(found[1].lower())
    items: list[Item] = []
    for block in config:
        if not re.match(r"line vty\b", block.header, re.IGNORECASE):
            continue
        applied = [m for _indent, line in block.children if (m := _VTY_CLASS.match(line))]
        missing = [m[2] for m in applied if m[2].lower() not in defined[(m[1] or "").lower()]]
        if not applied:
            items.append((block.header, False))
        elif missing:
            items.append((f"{block.header} (access list {', '.join(dict.fromkeys(missing))} is not defined)", False))
        else:
            items.append((block.header, True))
    return items


# ── SNMP ────────────────────────────────────────────────────────────────────

# IOS-XR says ``clear`` or ``encrypted`` before the name.
_COMMUNITY = re.compile(r"snmp-server community (?:(?:clear|encrypted) (?!r[ow]\b|view ))?(\S+)(.*)", re.IGNORECASE)
# What follows the name of one with an access list: "RO 10", or on NX-OS "use-acl MGMT".
_COMMUNITY_ACL = re.compile(
    r"(?: view \S+)? r[ow](?: (?:system|sdr|lr)owner)? (?!(?:system|sdr|lr)owner\b)\S| (?:.* )?use-(?:ipv[46])?acl \S",
    re.IGNORECASE,
)


@_check("snmp_community_acl", "SNMP community", "every SNMP community has an access list")
def _snmp_community_acl(config: list[Block]) -> list[Item]:
    found: dict[str, bool] = {}
    for block in config:
        if community := _COMMUNITY.match(block.header):
            limited = _COMMUNITY_ACL.match(community[2]) is not None
            found[community[1]] = limited or found.get(community[1], False)
    # A community name is a secret.
    return [("", limited) for limited in found.values()]
