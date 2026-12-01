"""What a discovered host is called and which addresses are its own.

The discovery sweep names a host it learned no name for after its address
(``discovered-192-0-2-1``, ``snmp-...``, ``host-...``): a placeholder,
not a name anyone chose, which a later read of the device's own name may
replace. The SNMP discovery and the SSH inventory collection both record
the IPv4 addresses a device has on its interfaces as the host's aliases
(``host_ip_aliases``), so a neighbor or a Meraki record that names the
device by another of its addresses finds the same host.

Pure (no I/O).
"""

from __future__ import annotations

import ipaddress

__all__ = [
    "RESERVED_HOST_NETWORKS",
    "configured_device_name",
    "host_ip_problem",
    "interface_ip",
    "is_placeholder_hostname",
    "placeholder_hostname",
]

# Address ranges no inventory host or ad-hoc job target may have.
RESERVED_HOST_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),  # loopback
    ipaddress.ip_network("::1/128"),  # IPv6 loopback
    ipaddress.ip_network("169.254.0.0/16"),  # link-local
    ipaddress.ip_network("fe80::/10"),  # IPv6 link-local
    ipaddress.ip_network("0.0.0.0/8"),  # "this" network
    ipaddress.ip_network("224.0.0.0/4"),  # multicast
    ipaddress.ip_network("255.255.255.255/32"),  # broadcast
)


def placeholder_hostname(prefix: str, ip_address: str) -> str:
    """The name discovery gives a host it learned no name for: ``prefix``,
    a dash and the address with its dots as dashes."""
    return f"{prefix}-{ip_address.replace('.', '-')}"


def is_placeholder_hostname(hostname: str, ip_address: str) -> bool:
    """Whether ``hostname`` is a discovery placeholder for ``ip_address``:
    any non-empty prefix, a dash and the dashed address (case-insensitive),
    as ``placeholder_hostname`` writes it."""
    name = str(hostname or "").strip().lower()
    dashed = str(ip_address or "").strip().lower().replace(".", "-")
    if not name or not dashed:
        return False
    suffix = f"-{dashed}"
    return len(name) > len(suffix) and name.endswith(suffix)


# What a device reports as its name while nobody has set one (compared in
# lower case): an APC Network Management Card ships with the system name
# "Unknown", the same on every card.
_UNSET_DEVICE_NAMES = frozenset({"unknown"})


def configured_device_name(name: str | None) -> str:
    """``name`` as a device reported it (sysName, a card's system name), or
    ``""`` when it is empty or the name of a device nobody named: no host
    name, and no identity to group discovered addresses by."""
    text = str(name or "").strip()
    return "" if text.lower() in _UNSET_DEVICE_NAMES else text


def interface_ip(value: str) -> str:
    """``value`` as an IPv4 address a device holds on an interface, or ``""``
    for anything else (not an address, IPv6, loopback, link-local,
    multicast, unspecified)."""
    try:
        parsed = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return ""
    if parsed.version != 4:
        return ""
    if parsed.is_loopback or parsed.is_link_local or parsed.is_multicast or parsed.is_unspecified:
        return ""
    return str(parsed)


def host_ip_problem(value: str) -> str:
    """Why ``value`` cannot be the address of a host: ``"invalid"`` (not an
    IP address), ``"reserved"`` (in ``RESERVED_HOST_NETWORKS``), or ``""``
    when it can."""
    try:
        parsed = ipaddress.ip_address(str(value or ""))
    except ValueError:
        return "invalid"
    if any(parsed in network for network in RESERVED_HOST_NETWORKS):
        return "reserved"
    return ""
