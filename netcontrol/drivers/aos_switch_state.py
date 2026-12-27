"""The switching areas of a state capture for ArubaOS-Switch (HP ProCurve),
chosen through ``ArubaOSSwitchDriver.state_parsers``.

Each parser turns one command's answer into ``{name: text}``, keeping only
what can be compared between two reads: no timers, counters, watts, RPM or
temperatures. Where ``netcontrol/device_state.py`` already has a loss rule for
an area, the text has the shape that rule reads (``ok``/``Ready`` for a
healthy module or member, ``on``/``searching`` for PoE). An area with several
commands gets one parser, which takes each answer by what its lines look like.

None was captured from a switch here. The layouts of ``show lacp``,
``trunks``, ``modules``, ``spanning-tree``, ``vsf``, ``vrrp``, ``vlans``,
``lldp``, ``cdp``, PoE, fans, power supplies and temperature follow published
samples; ``show stacking``, ``show redundancy`` and ``show interfaces status``
have no published sample that was read.

Pure (no I/O).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable

# A neighbor's chassis ID that is only a MAC address.
MAC_DEVICE_ID = re.compile(r"^(?:[0-9a-f]{2}[ :-]?){5}[0-9a-f]{2}$|^[0-9a-f]{6}-[0-9a-f]{6}$", re.IGNORECASE)
_RULER = re.compile(r"^[\s|+]*-{2,}[-\s|+]*$")


def _rows(text: str) -> list[list[str]]:
    """The rows of the tables under a dashed ruler, cut at its columns (a
    cell may be empty or hold spaces)."""
    rows: list[list[str]] = []
    starts: list[int] = []
    for line in text.splitlines():
        if _RULER.match(line):
            starts = [m.start() for m in re.finditer(r"-+", line)]
        elif not line.strip():
            starts = []
        elif starts:
            ends = [*starts[1:], len(line)]
            rows.append([line[a:b].strip(" |+") for a, b in zip([0, *starts[1:]], ends, strict=True)])
    return rows


_STP_FIELD = re.compile(r"^\s*(?:CST\s+)?Root\s+(?P<field>MAC Address|Priority|Port)\s*:\s*(?P<value>.*?)\s*$")
_STP_STATES = {"forwarding": "FWD", "blocking": "BLK", "learning": "LRN", "listening": "LIS", "disabled": "DIS"}
_STP_PORT = re.compile(
    r"^\s*(?P<port>(?:Trk|Dt|Dyn)\d+|[A-Z]?\d+(?:/[A-Z]?\d+)?)\s.*?[\s|](?P<state>Forwarding|Blocking|Learning|Listening|Disabled)\b"
)
_STP_ROLE = re.compile(r"\b(Root|Designated|Alternate|Backup|Master)\b")


def _stp(text: str) -> dict[str, str]:
    """The CST root with the root port, and each port's role (``-`` when the
    table prints none) and state."""
    items: dict[str, str] = {}
    root: dict[str, str] = {}
    for line in text.splitlines():
        field = _STP_FIELD.match(line)
        if field:
            root[field["field"]] = field["value"]
            continue
        port = _STP_PORT.match(line)
        if port:
            role = _STP_ROLE.search(line)
            items[f"CST {port['port']}"] = f"{role[1] if role else '-'} {_STP_STATES[port['state'].lower()]}"
    if root.get("MAC Address"):
        via = root.get("Port", "")
        via = "-" if not via or " " in via else via  # "This switch is root"
        items["CST root"] = f"{root.get('Priority', '-')} {root['MAC Address'].lower()} via {via}"
    return items


_VLAN_REF = re.compile(r"^(?:no|multi|\d+)$", re.IGNORECASE)


def _tagged_ports(text: str) -> dict[str, str]:
    """The ports of ``show interfaces status`` that carry a tagged VLAN.
    ``multi`` stands for several, which the switch does not name."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        words = line.split()
        if len(words) < 4 or not {"up", "down"} & {w.lower() for w in words[1:-2]}:
            continue
        tagged, untagged = words[-2].lower(), words[-1].lower()
        if _VLAN_REF.match(tagged) and _VLAN_REF.match(untagged) and tagged != "no":
            items[words[0]] = f"untagged {untagged} tagged {tagged}"
    return items


_TRUNK_MEMBER = re.compile(r"^\s*(?P<port>[^\s|]+).*\|\s*(?P<group>(?:Trk|Dt|Dyn)\d+)\s+(?P<type>\S+)")
# The LACP status is the column after Partner; newer releases print the admin
# and operational keys after it.
_LACP_MEMBER = re.compile(
    r"^\s*(?P<port>\S+)\s+(?:Active|Passive)\s+(?P<group>(?:Trk|Dt|Dyn)\d+)\s+"
    r"(?P<status>\S+)\s+(?:Yes|No)\s+(?P<lacp>\S+)"
)


def _trunk_groups(text: str) -> dict[str, str]:
    """Each member port of a trunk (``show trunks``: the group and its type;
    ``show lacp``, read after it: the group, port status and LACP status)."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        lacp = _LACP_MEMBER.match(line)
        if lacp:
            items[lacp["port"]] = f"{lacp['group']} {lacp['status'].lower()} {lacp['lacp'].lower()}"
            continue
        member = _TRUNK_MEMBER.match(line)
        if member:
            items[member["port"]] = f"{member['group']} {member['type'].lower()}"
    return items


_MEMBER_HEADING = re.compile(r"^\s*(?:(?:Stack|VSF)[ -])?Member\s*:?\s*(\d+)\s*$", re.IGNORECASE)
_MODULE = re.compile(
    r"^\s*\**(?P<slot>(?:\d+/)?(?:MM\d|[A-Z]|\d{1,2}))\**\s+(?P<text>\S.*?)\s+(?P<serial>\S+)\s+"
    r"(?P<status>Up|Down|Failed|Booting|Disabled|Offline|Active|Standby Booting|Standby)"
    r"(?:\s+(?:YES|NO))?(?:\s+\d+)?\s*$",
    re.IGNORECASE,
)
_PART = re.compile(r"\bJ[A-Z]?\d{3,4}[A-Z]\b")


def _modules(text: str) -> dict[str, str]:
    """Each slot's module (its part number) and status. ``Up``, ``Active`` and
    ``Standby`` are ``ok``: which management module is active may change."""
    items: dict[str, str] = {}
    member = ""
    for line in text.splitlines():
        heading = _MEMBER_HEADING.match(line)
        if heading:
            member = f"member {heading[1]} "
            continue
        found = _MODULE.match(line)
        if found:
            part = _PART.search(found["text"])
            model = part[0] if part else "-".join(found["text"].split())
            status = found["status"].lower()
            items[f"{member}slot {found['slot']}"] = (
                f"{model} {'ok' if status in ('up', 'active', 'standby') else status}"
            )
    return items


_STACK_MEMBER = re.compile(
    r"^\s*\*?\s*(?P<id>\d+)\s+[0-9a-f]{6}-[0-9a-f]{6}\s.*?"
    r"(?P<status>Commander|Standby Booting|Standby|Member|Booting|Missing|Not Joined|Failed|Communication Failure|Provisioned)\s*$",
    re.IGNORECASE,
)
_MANAGEMENT = re.compile(
    r"^\s*(?P<name>MM\s?\d)\b.*?\b(?P<status>Active|Standby Booting|Standby|Offline|Failed|Booting|Not Present|Down)\b"
)
_HEALTHY_ROLES = ("commander", "standby", "member", "active")


def _stack(text: str) -> dict[str, str]:
    """The stack or VSF members (``show stacking``, ``show vsf``) and the
    management modules (``show redundancy``). Every healthy role is ``Ready``:
    which unit commands may change on a reboot."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        if member := _STACK_MEMBER.match(line):
            name, status = f"member {member['id']}", member["status"]
        elif module := _MANAGEMENT.match(line):
            name, status = f"management {module['name']}", module["status"]
        else:
            continue
        items[name] = "Ready" if status.lower() in _HEALTHY_ROLES else status.title()
    return items


# A VSF table has a member column before the supply number.
_SUPPLY = re.compile(
    r"^\s*(?P<number>\d+)\s+(?:(?P<second>\d+)\s+)?(?:.*?\s)?"
    r"(?P<state>Not Present|Not Powered|Permanent Failure|Powered|Unpowered|Faulted|Failed)\b"
)
_FAN = re.compile(r"^\s*(?P<name>[\w-]+)\s*\|\s*Fan\s+(?P<state>[^|]+?)\s*(?:\||$)", re.IGNORECASE)
_TEMPERATURE = re.compile(r"^\s*(?P<name>\S.*?)\s+-?\d+C\b.*\s(?P<over>YES|NO)\s*$", re.IGNORECASE)


def _environment(text: str) -> dict[str, str]:
    """Power supplies, fans and temperature sensors: a status each, never a
    reading. A stack or VSF fabric lists them under a heading per member."""
    items: dict[str, str] = {}
    member = ""
    for line in text.splitlines():
        if heading := _MEMBER_HEADING.match(line):
            member = f"member {heading[1]} "
        elif fan := _FAN.match(line):
            items[f"{member}fan {fan['name']}"] = fan["state"].lower()
        elif sensor := _TEMPERATURE.match(line):
            items[f"{member}temperature {sensor['name']}"] = "ok" if sensor["over"].upper() == "NO" else "over"
        elif supply := _SUPPLY.match(line):
            state = supply["state"].lower()
            name = f"PS {supply['number']}"
            if supply["second"]:
                name = f"member {supply['number']} PS {supply['second']}"
            items[f"{member}{name}"] = "ok" if state == "powered" else state
    return items


def _neighbors(text: str) -> dict[str, str]:
    """``show lldp info remote-device`` (system name, else chassis ID, and
    port ID) and ``show cdp neighbors`` (device ID) by local port. The CDP
    table also lists LLDP neighbors by MAC address: those are left out."""
    lldp = "LLDP" in text and "ChassisId" in text
    cdp = not lldp and "CDP" in text
    found: dict[str, list[str]] = {}
    for cells in _rows(text):
        if lldp and len(cells) >= 5:
            port, chassis, port_id, name = cells[0], cells[1], cells[2], cells[-1]
            name = name.split(".")[0] or chassis.replace(" ", "")
            if port and name:
                found.setdefault(f"lldp {port}", []).append(f"{name.lower()} {port_id}".strip())
        elif cdp and len(cells) >= 2:
            port, device = cells[0], cells[1]
            if port and device and not MAC_DEVICE_ID.match(device):
                found.setdefault(f"cdp {port}", []).append(device.split(".")[0].lower())
    return {key: ", ".join(sorted(values)) for key, values in found.items()}


_VRRP_FIELD = re.compile(
    r"^\s*(?P<field>VLAN ID|VRID|Virtual Router ID|State|Virtual IP Address)\s*:\s*(?P<value>\S+)", re.IGNORECASE
)


def _vrrp(text: str) -> dict[str, str]:
    """Each VRRP group of ``show vrrp``: its state and, where the answer
    prints it, the virtual address (else ``-``)."""
    groups: dict[str, list[str]] = {}
    vlan = group = ""
    addresses = False  # inside the "IP Address  Subnet Mask" table
    for line in text.splitlines():
        field = _VRRP_FIELD.match(line)
        if field:
            name, value = field["field"].lower(), field["value"]
            if name == "vlan id":
                vlan, group = value, ""
            elif name in ("vrid", "virtual router id"):
                group = f"vrrp vlan {vlan} vrid {value}"
            elif name == "state" and group:
                state = "Init" if value.lower().startswith("init") else value.capitalize()
                groups[group] = [state, "-"]
            elif group in groups:
                groups[group][1] = value
        elif "IP Address" in line and "Subnet Mask" in line:
            addresses = True
        elif addresses and group in groups and line.split():
            try:
                groups[group][1], addresses = str(ipaddress.ip_address(line.split()[0])), False
            except ValueError:
                pass  # the ruler under the heading
    return {name: " ".join(value) for name, value in groups.items()}


# Older releases print no "|" before the Status column.
_VLAN = re.compile(r"^\s*(?P<id>\d+)\s+(?P<name>[^|]*?)(?:\s*\||\s+(?=(?:Port-based|Protocol|Dynamic)\b))")


def _vlans(text: str) -> dict[str, str]:
    """The VLANs of ``show vlans``: ID and name. Every VLAN listed is active."""
    return {m["id"]: f"{m['name']} active" for line in text.splitlines() if (m := _VLAN.match(line))}


_POE = re.compile(
    r"^\s*(?P<port>[A-Z]?\d+(?:/[A-Z]?\d+)?)\s+(?:\|\s*)?(?:Yes|No)\s.*\s"
    r"(?P<status>Delivering|Searching|Disabled|Fault|Denied|Test|Other[ -]Fault|Off)\b",
    re.IGNORECASE,
)


def _poe(text: str) -> dict[str, str]:
    """The ports of ``show power-over-ethernet brief``: delivering or not."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _POE.match(line)
        if found:
            status = found["status"].lower()
            word = {"delivering": "on", "searching": "searching"}.get(status, "off")
            items[found["port"]] = f"{word} {status}"
    return items


# Area of a state capture -> its parser.
PARSERS: dict[str, Callable[[str], dict[str, str]]] = {
    "stp": _stp,
    "trunks": _tagged_ports,
    "port_channels": _trunk_groups,
    "modules": _modules,
    "stack": _stack,
    "environment": _environment,
    "cdp_lldp": _neighbors,
    "fhrp": _vrrp,
    "vlans": _vlans,
    "poe": _poe,
}
