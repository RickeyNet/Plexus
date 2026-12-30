"""What a takeover inside a site is read from: the parts of the failure
simulation (``pathtrace.failure``) that need no tracer.

* ``switching``: the switch ports of an IOS-style configuration: the VLANs
  each carries, the port channel it is a member of, a port channel's minimum
  number of links, the peer link of a multi-chassis pair.
* ``carries``: whether a port carries a VLAN (``None``: not readable).
* ``stack_member``: the stack member a port name belongs to.
* ``vlan_of``: the VLAN of a VLAN interface name.
* ``group_of`` / ``channel_of`` / ``stp_port``: one entry of a routing state
  capture (``netcontrol.routing_state``): a gateway group by its virtual
  address, a port channel by a member, a port of a spanning tree instance.

Nothing is assumed in place of what was not read: a port whose VLANs the
configuration does not say answers ``None``, never "all" or "none".

Pure (no I/O). Not part of the HTML export.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from netcontrol.integrations.pathtrace.model import interface_key

__all__ = [
    "ACTIVE_STATES",
    "HEALTHY_STATES",
    "PortConfig",
    "Switching",
    "carries",
    "channel_of",
    "filters_bpdus",
    "group_of",
    "stack_member",
    "stp_port",
    "stp_stuck",
    "switching",
    "unit_of",
    "vlan_of",
]

# The states of a gateway group member that holds the address (``ACTIVE``)
# or takes it over when the holder goes (``HEALTHY``). Any other state
# (Init, Speak, Learn, Disabled...) is a member that is no backup now.
ACTIVE_STATES = frozenset({"active", "master"})
HEALTHY_STATES = ACTIVE_STATES | {"standby", "backup", "listen"}

_STACK_PORT = re.compile(r"^[A-Za-z]+-?(\d+)/\d+/\d+(?:[.:]\d+)?$")
_VLAN_NAME = re.compile(r"^vlan(\d+)$")


@dataclass
class PortConfig:
    """One interface of a configuration, as a switch port."""

    name: str
    mode: str = ""  # "access", "trunk" or "" (not said)
    access_vlan: int | None = None
    # A trunk's allowed VLANs; ``None``: every VLAN.
    allowed: set[int] | None = None
    # The allowed list holds a form that is not read (``except``).
    unread: bool = False
    routed: bool = False
    channel: str = ""  # the key of the port channel it is a member of
    bpdu_filter: bool = False
    switchport: bool = False  # a switchport line was read


@dataclass
class Switching:
    """The switch ports of a configuration, by ``interface_key``."""

    ports: dict[str, PortConfig] = field(default_factory=dict)
    min_links: dict[str, int] = field(default_factory=dict)
    peer_links: set[str] = field(default_factory=set)


def _vlans(text: str) -> set[int] | None:
    """The VLANs of a list such as ``10,20-30``; ``None`` when it is not one."""
    found: set[int] = set()
    for part in text.split(","):
        low, _dash, high = part.strip().partition("-")
        if not low.isdigit() or (high and not high.isdigit()):
            return None
        first, last = int(low), int(high or low)
        if not 1 <= first <= last <= 4094:
            return None
        found.update(range(first, last + 1))
    return found


def switching(text: str) -> Switching:
    """The switch ports of an IOS-style configuration (IOS, IOS-XE, NX-OS,
    EOS): ``switchport`` mode, access VLAN and allowed VLANs, ``channel-group``,
    ``port-channel min-links`` / ``lacp min-links``, the peer link of a vPC or
    MLAG pair and a BPDU filter."""
    found = Switching()
    port: PortConfig | None = None
    block = ""
    for line in str(text or "").replace("\r", "").splitlines():
        if not line.strip() or line.lstrip().startswith("!"):
            continue
        words = line.split()
        low = [word.lower() for word in words]
        if not line[0].isspace():
            port, block = None, low[0] if len(low) > 1 else " ".join(low)
            if low[0] == "interface" and len(words) > 1:
                port = PortConfig(name="".join(words[1:]))
                found.ports[interface_key(port.name)] = port
            elif low[:2] == ["mlag", "configuration"]:
                block = "mlag"
            continue
        if block == "mlag" and low[0] == "peer-link" and len(words) > 1:
            found.peer_links.add(interface_key(words[1]))
        if port is None:
            continue
        key = interface_key(port.name)
        if low[:2] == ["no", "switchport"]:
            port.routed = True
        elif low[0] == "switchport":
            port.switchport = True
            rest = low[1:]
            if rest[:1] == ["mode"] and len(rest) > 1:
                port.mode = rest[1] if rest[1] in ("access", "trunk") else ""
            elif rest[:2] == ["access", "vlan"] and len(rest) > 2 and rest[2].isdigit():
                port.access_vlan = int(rest[2])
            elif rest[:3] == ["trunk", "allowed", "vlan"] and len(rest) > 3:
                if rest[3] == "all":
                    port.allowed = None
                elif rest[3] == "none":
                    port.allowed = set()
                elif rest[3] == "add" and len(rest) > 4 and (more := _vlans(rest[4])) is not None:
                    port.allowed = (port.allowed or set()) | more
                elif (listed := _vlans(rest[3])) is not None:
                    port.allowed = listed
                else:
                    port.unread = True
        elif low[0] == "channel-group" and len(low) > 1 and low[1].isdigit():
            port.channel = interface_key(f"Port-channel{low[1]}")
        elif low[:2] in (["port-channel", "min-links"], ["lacp", "min-links"]) and len(low) > 2 and low[2].isdigit():
            found.min_links[key] = int(low[2])
        elif low[:2] == ["vpc", "peer-link"]:
            found.peer_links.add(key)
        elif low[:2] == ["spanning-tree", "bpdufilter"] and low[2:3] != ["disable"]:
            port.bpdu_filter = True
    return found


def _port(ports: Switching, key: str) -> PortConfig | None:
    """The settings a port forwards by: its port channel's when it is a member."""
    port = ports.ports.get(key)
    if port is not None and port.channel and port.channel in ports.ports:
        return ports.ports[port.channel]
    return port


def carries(ports: Switching, name: str, vlan: int) -> bool | None:
    """Whether the port carries ``vlan``; ``None`` when the configuration
    does not say (no such interface, no mode, an allowed list not read)."""
    port = _port(ports, interface_key(name))
    if port is None:
        return None
    if port.routed:
        return False
    if port.mode == "trunk":
        if port.unread:
            return None
        return port.allowed is None or vlan in port.allowed
    if port.mode == "access" or (not port.mode and port.access_vlan is not None):
        return (port.access_vlan or 1) == vlan
    return None


def filters_bpdus(ports: Switching, name: str) -> bool:
    port = _port(ports, interface_key(name))
    own = ports.ports.get(interface_key(name))
    return bool((port and port.bpdu_filter) or (own and own.bpdu_filter))


def stack_member(name: Any) -> str:
    """The stack member of a port name (``2`` of ``Gi2/0/14``, ``ge-2/0/14``);
    ``""`` for a name that is not a member's port."""
    found = _STACK_PORT.match(str(name or "").strip())
    return found.group(1) if found else ""


def vlan_of(name: Any) -> int | None:
    """The VLAN of a VLAN interface name (``Vlan20``, ``vl20``)."""
    found = _VLAN_NAME.match(interface_key(str(name or "")))
    return int(found.group(1)) if found else None


def group_of(data: dict | None, address: str) -> dict | None:
    """The gateway group of a ``gateway`` capture that holds ``address``."""
    for group in (data or {}).get("groups") or []:
        if isinstance(group, dict) and str(group.get("virtual_ip") or "") == address:
            return group
    return None


def channel_of(data: dict | None, port: str) -> tuple[dict, dict] | None:
    """``(port channel, member)`` of a ``port_channel`` capture for a member port."""
    key = interface_key(port)
    for channel in (data or {}).get("channels") or []:
        for member in channel.get("members") or []:
            if interface_key(str(member.get("port") or "")) == key:
                return channel, member
    return None


def stp_port(data: dict, vlan: int, port: str) -> tuple[str, dict | None]:
    """A port of the spanning tree instance of ``vlan`` in a
    ``spanning_tree`` capture: ``("", entry)``, ``("", None)`` when the
    instance does not list it (it is not up in the VLAN now), or ``(why,
    None)`` when the capture does not decide it."""
    if not data.get("running"):
        return "spanning tree does not run on it", None
    instances = [each for each in data.get("instances") or [] if isinstance(each, dict)]
    mine = [each for each in instances if re.fullmatch(rf"vlan0*{vlan}", str(each.get("name") or "").lower())]
    if not mine:
        if any(str(each.get("name") or "").lower().startswith("mst") for each in instances):
            return "it runs multiple spanning tree, whose VLAN mapping is not read", None
        return f"spanning tree does not run for VLAN {vlan} on it", None
    key = interface_key(port)
    for entry in mine[0].get("ports") or []:
        if interface_key(str(entry.get("port") or "")) == key:
            return "", entry
    return "", None


def stp_stuck(data: dict, vlan: int, port: str, entry: dict) -> str:
    """Why spanning tree does not bring ``port`` into use by itself
    (``""``: it does): an inconsistent or err-disabled port."""
    if entry.get("inconsistent"):
        return str(entry["inconsistent"])
    if str(entry.get("state") or "") in ("broken", "disabled"):
        return str(entry.get("state"))
    key = interface_key(port)
    for row in data.get("inconsistent") or []:
        if interface_key(str(row.get("port") or "")) == key:
            return str(row.get("reason") or "inconsistent")
    for name in data.get("err_disabled") or {}:
        if interface_key(str(name).split()[0]) == key:
            return "err-disabled"
    return ""


def unit_of(data: dict, label: str) -> dict | None:
    """The unit of a ``pair`` capture a map device is, by its host name."""
    wanted = str(label or "").strip().split(".", 1)[0].lower()
    for unit in data.get("units") or []:
        if wanted and str(unit.get("name") or "").strip().split(".", 1)[0].lower() == wanted:
            return unit
    return None
