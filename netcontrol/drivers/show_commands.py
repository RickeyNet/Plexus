"""The read-only show commands the command runner may send, per platform.

Each driver names one ``ShowCommands`` (``Driver.show_commands``): the
commands allowed on its platform, and named sets of them (``SET_LABELS``),
so one set such as "Interfaces" runs each platform's own commands on a mixed
group.

The list is an allow list. A command passes only when its first words are
exactly those of an allowed command, spelled out, and every further word is a
plain argument (an interface, an address, a VRF name). No pipe, redirection,
second line or help character fits in, and no command that prints a whole
configuration, opens configuration mode or collects a support bundle is
listed. Add a command only when it cannot change the device whatever argument
follows it.

Pure data and text: no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_COMMAND_LENGTH = 200

# The named sets, in the order they are offered.
SET_LABELS: dict[str, str] = {
    "system": "System",
    "interfaces": "Interfaces",
    "neighbors": "Neighbors",
    "routing": "Routing",
    "switching": "Switching",
    "environment": "Environment",
    "redundancy": "Redundancy",
}

# One word of a command. Letters, digits and what names, addresses, prefixes
# and interfaces are written with; never ``| > < ; & ? ! " ' ` $ \``, a
# control character or a leading dash.
_WORD = re.compile(r"[A-Za-z0-9*][A-Za-z0-9._:/,@+*-]*")


@dataclass(frozen=True)
class ShowCommands:
    """``allowed``: the commands a platform accepts (arguments may follow
    each); ``sets``: set key -> the commands it runs, each one allowed."""

    allowed: tuple[str, ...] = ()
    sets: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def allows(self, command: str) -> bool:
        """Whether ``command`` is on this platform's allow list."""
        words = command_words(command)
        if words is None:
            return False
        lowered = [word.lower() for word in words]
        return any(lowered[: len(entry)] == entry for entry in (item.lower().split() for item in self.allowed))


def command_words(command: str) -> list[str] | None:
    """The words of a command typed by a user, or ``None`` when it is empty,
    too long or holds anything but plain words and spaces."""
    if not command or len(command) > MAX_COMMAND_LENGTH:
        return None
    words = command.strip(" ").split(" ")
    words = [word for word in words if word]
    if not words or not all(_WORD.fullmatch(word) for word in words):
        return None
    return words


def normalise_command(command: str) -> str | None:
    """``command`` with one space between its words, or ``None`` when it is
    not made of plain words (``command_words``)."""
    words = command_words(command)
    return " ".join(words) if words else None


# What a command line prints when it does not know a command it was sent.
_REJECTIONS = (
    "invalid input",
    "invalid command",
    "incomplete command",
    "ambiguous command",
    "unknown command",
    "syntax error",
    "command fail",
    "command parse error",
)


def command_rejected(output: str) -> bool:
    """Whether ``output`` is a device refusing the command (a feature or a
    keyword its software lacks) rather than its answer."""
    head = " ".join(str(output or "").strip().splitlines()[:3]).lower()
    return len(head) < 400 and any(text in head for text in _REJECTIONS)


# No command line, or no driver: nothing is allowed.
NONE = ShowCommands()

_IOS_ALLOWED = (
    "show version",
    "show inventory",
    "show clock",
    "show processes cpu",
    "show processes memory",
    "show memory statistics",
    "show interfaces",
    "show ip interface",
    "show ipv6 interface",
    "show cdp neighbors",
    "show lldp neighbors",
    "show ip route",
    "show ipv6 route",
    "show ip arp",
    "show ipv6 neighbors",
    "show ip ospf neighbor",
    "show ip ospf interface",
    "show ip eigrp neighbors",
    "show ip bgp",
    "show bgp",
    "show ip vrf",
    "show vrf",
    "show ip cef",
    "show ip nat translations",
    "show ip nat statistics",
    "show ip dhcp binding",
    "show ip access-lists",
    "show access-lists",
    "show standby",
    "show vrrp",
    "show mac address-table",
    "show vlan",
    "show spanning-tree",
    "show etherchannel",
    "show lacp",
    "show power inline",
    "show environment",
    "show ntp status",
    "show ntp associations",
    "show crypto isakmp sa",
    "show crypto ikev2 sa",
    "show crypto ipsec sa",
    "show policy-map interface",
    "show switch",
    "show redundancy",
    "show logging",
)
_IOS_SETS = {
    "system": ("show version", "show inventory", "show processes cpu sorted", "show ntp status"),
    "interfaces": ("show ip interface brief", "show interfaces status", "show interfaces"),
    "neighbors": ("show cdp neighbors detail", "show lldp neighbors detail", "show ip arp"),
    "routing": ("show ip route", "show ip ospf neighbor", "show ip bgp summary"),
    "switching": ("show vlan brief", "show mac address-table", "show spanning-tree", "show etherchannel summary"),
    "redundancy": ("show standby brief", "show vrrp brief"),
}

CISCO_IOS = ShowCommands(_IOS_ALLOWED, {**_IOS_SETS, "environment": ("show environment",)})

CISCO_XE = ShowCommands(
    (*_IOS_ALLOWED, "show platform", "show module", "show install summary", "show stackwise-virtual"),
    {
        **_IOS_SETS,
        "environment": ("show environment all",),
        "redundancy": ("show standby brief", "show vrrp brief", "show redundancy", "show switch"),
    },
)

CISCO_NXOS = ShowCommands(
    (
        "show version",
        "show inventory",
        "show clock",
        "show module",
        "show system resources",
        "show system uptime",
        "show processes cpu",
        "show interface",
        "show ip interface",
        "show ipv6 interface",
        "show cdp neighbors",
        "show lldp neighbors",
        "show ip route",
        "show ipv6 route",
        "show ip arp",
        "show ip ospf neighbors",
        "show ip ospf interface",
        "show ip eigrp neighbors",
        "show ip bgp",
        "show bgp",
        "show vrf",
        "show ip access-lists",
        "show access-lists",
        "show hsrp",
        "show vrrp",
        "show mac address-table",
        "show vlan",
        "show spanning-tree",
        "show port-channel summary",
        "show lacp",
        "show vpc",
        "show nve peers",
        "show nve vni",
        "show environment",
        "show ntp peer-status",
        "show logging",
    ),
    {
        "system": ("show version", "show inventory", "show module", "show system resources"),
        "interfaces": ("show ip interface brief vrf all", "show interface status", "show interface"),
        "neighbors": ("show cdp neighbors detail", "show lldp neighbors detail", "show ip arp vrf all"),
        "routing": ("show ip route vrf all", "show ip ospf neighbors vrf all", "show ip bgp summary vrf all"),
        "switching": (
            "show vlan brief",
            "show mac address-table",
            "show spanning-tree",
            "show port-channel summary",
        ),
        "environment": ("show environment",),
        "redundancy": ("show hsrp brief", "show vpc brief"),
    },
)

CISCO_XR = ShowCommands(
    (
        "show version",
        "show inventory",
        "show clock",
        "show platform",
        "show processes cpu",
        "show memory summary",
        "show interfaces",
        "show ipv4 interface",
        "show ipv6 interface",
        "show cdp neighbors",
        "show lldp neighbors",
        "show route",
        "show arp",
        "show ospf neighbor",
        "show ospf interface",
        "show isis neighbors",
        "show isis adjacency",
        "show bgp",
        "show mpls ldp neighbor",
        "show mpls forwarding",
        "show vrf",
        "show cef",
        "show access-lists",
        "show hsrp",
        "show vrrp",
        "show bundle",
        "show l2vpn bridge-domain",
        "show environment",
        "show ntp status",
        "show ntp associations",
        "show redundancy",
        "show logging",
    ),
    {
        "system": ("show version", "show inventory", "show platform", "show ntp status"),
        "interfaces": ("show ipv4 interface brief", "show interfaces description", "show interfaces"),
        "neighbors": ("show cdp neighbors detail", "show lldp neighbors detail", "show arp"),
        "routing": ("show route", "show ospf neighbor", "show isis neighbors", "show bgp summary"),
        "switching": ("show bundle", "show l2vpn bridge-domain"),
        "environment": ("show environment",),
        "redundancy": ("show redundancy", "show hsrp brief", "show vrrp brief"),
    },
)

CISCO_ASA = ShowCommands(
    (
        "show version",
        "show inventory",
        "show clock",
        "show cpu usage",
        "show memory",
        "show interface",
        "show nameif",
        "show route",
        "show arp",
        "show ospf neighbor",
        "show eigrp neighbors",
        "show bgp",
        "show conn count",
        "show xlate count",
        "show access-list",
        "show failover",
        "show crypto isakmp sa",
        "show crypto ikev2 sa",
        "show crypto ipsec sa",
        "show vpn-sessiondb summary",
        "show threat-detection rate",
        "show service-policy",
        "show environment",
        "show ntp status",
        "show ntp associations",
        "show logging",
    ),
    {
        "system": ("show version", "show inventory", "show cpu usage", "show memory"),
        "interfaces": ("show interface ip brief", "show nameif", "show interface"),
        "neighbors": ("show arp",),
        "routing": ("show route", "show ospf neighbor", "show bgp summary"),
        "environment": ("show environment",),
        "redundancy": ("show failover",),
    },
)

ARISTA_EOS = ShowCommands(
    (
        "show version",
        "show inventory",
        "show clock",
        "show module",
        "show processes top once",
        "show interfaces",
        "show ip interface",
        "show ipv6 interface",
        "show lldp neighbors",
        "show ip route",
        "show ipv6 route",
        "show ip arp",
        "show ip ospf neighbor",
        "show ip ospf interface",
        "show isis neighbors",
        "show ip bgp",
        "show bgp",
        "show vrf",
        "show ip access-lists",
        "show vrrp",
        "show ip virtual-router",
        "show mac address-table",
        "show vlan",
        "show spanning-tree",
        "show port-channel",
        "show lacp",
        "show mlag",
        "show vxlan vtep",
        "show vxlan vni",
        "show environment",
        "show system environment",
        "show ntp status",
        "show ntp associations",
        "show logging",
    ),
    {
        "system": ("show version", "show inventory", "show processes top once", "show ntp status"),
        "interfaces": ("show ip interface brief", "show interfaces status", "show interfaces"),
        "neighbors": ("show lldp neighbors detail", "show ip arp"),
        "routing": ("show ip route", "show ip ospf neighbor", "show ip bgp summary"),
        "switching": ("show vlan brief", "show mac address-table", "show spanning-tree", "show port-channel summary"),
        "environment": ("show system environment all",),
        "redundancy": ("show mlag", "show vrrp brief"),
    },
)

JUNIPER_JUNOS = ShowCommands(
    (
        "show version",
        "show chassis hardware",
        "show chassis alarms",
        "show chassis environment",
        "show chassis routing-engine",
        "show chassis cluster status",
        "show chassis cluster interfaces",
        "show virtual-chassis",
        "show system uptime",
        "show system alarms",
        "show system processes",
        "show system storage",
        "show interfaces",
        "show lldp neighbors",
        "show route",
        "show arp",
        "show ipv6 neighbors",
        "show ospf neighbor",
        "show ospf interface",
        "show isis adjacency",
        "show bgp summary",
        "show bgp neighbor",
        "show bfd session",
        "show ldp neighbor",
        "show mpls lsp",
        "show vrrp",
        "show lacp interfaces",
        "show vlans",
        "show ethernet-switching table",
        "show spanning-tree bridge",
        "show spanning-tree interface",
        "show security ike security-associations",
        "show security ipsec security-associations",
        "show security flow session summary",
        "show security zones",
        "show ntp status",
        "show ntp associations",
        "show log messages",
    ),
    {
        "system": ("show version", "show chassis hardware", "show system uptime", "show chassis routing-engine"),
        "interfaces": ("show interfaces terse", "show interfaces descriptions", "show interfaces"),
        "neighbors": ("show lldp neighbors", "show arp no-resolve"),
        "routing": ("show route", "show ospf neighbor", "show bgp summary"),
        "switching": ("show vlans", "show ethernet-switching table", "show spanning-tree interface"),
        "environment": ("show chassis environment", "show chassis alarms", "show system alarms"),
        "redundancy": ("show chassis cluster status", "show virtual-chassis", "show vrrp summary"),
    },
)

FORTINET_FORTIOS = ShowCommands(
    (
        "get system status",
        "get system performance status",
        "get system interface physical",
        "get system arp",
        "get system ha status",
        "get system session status",
        "get hardware status",
        "get hardware cpu",
        "get hardware memory",
        "get hardware nic",
        "get router info routing-table",
        "get router info ospf neighbor",
        "get router info bgp summary",
        "get router info bgp neighbors",
        "get router info6 routing-table",
        "get vpn ipsec tunnel summary",
        "get vpn ssl monitor",
    ),
    {
        "system": ("get system status", "get system performance status", "get hardware status"),
        "interfaces": ("get system interface physical",),
        "neighbors": ("get system arp",),
        "routing": (
            "get router info routing-table all",
            "get router info ospf neighbor",
            "get router info bgp summary",
        ),
        "redundancy": ("get system ha status",),
    },
)

PALOALTO_PANOS = ShowCommands(
    (
        "show system info",
        "show system resources",
        "show system environmentals",
        "show system disk-space",
        "show clock",
        "show interface",
        "show arp",
        "show lldp neighbors",
        "show routing route",
        "show routing fib",
        "show routing summary",
        "show routing protocol ospf neighbor",
        "show routing protocol bgp summary",
        "show routing protocol bgp peer",
        "show session info",
        "show vpn ike-sa",
        "show vpn ipsec-sa",
        "show vpn flow",
        "show high-availability state",
        "show counter global",
        "show counter interface",
        "show jobs all",
        "show ntp",
    ),
    {
        "system": ("show system info", "show system resources", "show session info"),
        "interfaces": ("show interface all",),
        "neighbors": ("show lldp neighbors all", "show arp all"),
        "routing": (
            "show routing route",
            "show routing protocol ospf neighbor",
            "show routing protocol bgp summary",
        ),
        "environment": ("show system environmentals",),
        "redundancy": ("show high-availability state",),
    },
)

ARUBA_AOSCX = ShowCommands(
    (
        "show version",
        "show system",
        "show clock",
        "show module",
        "show interface",
        "show ip interface",
        "show lldp neighbor-info",
        "show cdp neighbor-info",
        "show ip route",
        "show ipv6 route",
        "show arp",
        "show ip ospf neighbors",
        "show ip ospf interface",
        "show bgp",
        "show vrf",
        "show vrrp",
        "show mac-address-table",
        "show vlan",
        "show spanning-tree",
        "show lag",
        "show lacp",
        "show vsf",
        "show vsx status",
        "show power-over-ethernet",
        "show environment",
        "show ntp status",
        "show ntp associations",
        "show logging",
    ),
    {
        "system": ("show version", "show system", "show ntp status"),
        "interfaces": ("show interface brief", "show ip interface brief", "show interface"),
        "neighbors": ("show lldp neighbor-info detail", "show arp"),
        "routing": ("show ip route", "show ip ospf neighbors", "show bgp all summary"),
        "switching": ("show vlan", "show mac-address-table", "show spanning-tree", "show lacp interfaces"),
        "environment": ("show environment",),
        "redundancy": ("show vsf", "show vsx status", "show vrrp brief"),
    },
)

ARUBA_OSSWITCH = ShowCommands(
    (
        "show version",
        "show system",
        "show time",
        "show uptime",
        "show cpu",
        "show modules",
        "show interfaces",
        "show ip",
        "show lldp info",
        "show cdp neighbors",
        "show arp",
        "show vrrp",
        "show mac-address",
        "show vlans",
        "show spanning-tree",
        "show trunks",
        "show lacp",
        "show stacking",
        "show power-over-ethernet",
        "show logging",
    ),
    {
        "system": ("show version", "show system information", "show cpu"),
        "interfaces": ("show interfaces brief", "show interfaces status", "show ip"),
        "neighbors": ("show lldp info remote-device", "show arp"),
        "routing": ("show ip route",),
        "switching": ("show vlans", "show mac-address", "show spanning-tree", "show trunks"),
        "environment": ("show system temperature", "show system fans", "show system power-supply"),
        "redundancy": ("show stacking", "show vrrp"),
    },
)

NETGEAR = ShowCommands(
    (
        "show version",
        "show sysinfo",
        "show hardware",
        "show process cpu",
        "show port",
        "show interfaces status",
        "show interface",
        "show ip interface",
        "show lldp remote-device",
        "show isdp neighbors",
        "show ip route",
        "show arp",
        "show ip ospf neighbor",
        "show mac-addr-table",
        "show vlan",
        "show spanning-tree",
        "show port-channel",
        "show lacp",
        "show switch",
        "show poe",
        "show environment",
        "show logging buffered",
    ),
    {
        "system": ("show version", "show sysinfo", "show process cpu"),
        "interfaces": ("show port all", "show ip interface brief"),
        "neighbors": ("show lldp remote-device all", "show arp"),
        "routing": ("show ip route",),
        "switching": ("show vlan brief", "show mac-addr-table", "show spanning-tree", "show port-channel all"),
        "environment": ("show environment",),
        "redundancy": ("show switch",),
    },
)
