"""Which management subnet a lab topology may use.

containerlab creates a Docker bridge for a topology's management network on
the Plexus host, and the host routes the subnet to that bridge. A subnet that
covers a network the host reaches, or the address of a managed device, takes
that traffic into the lab: Plexus's own connections to those addresses (SSH
with a device credential, SNMP, the database) would go to the lab
containers. A caller who is not an admin may therefore use only a subnet
that

* lies inside a private range (``PRIVATE_NETWORKS``: RFC 1918 and unique
  local addresses),
* is no wider than /16 (IPv4) or /48 (IPv6) and leaves room for nodes
  (at most /29, /124),
* overlaps no route of the Plexus host other than its default route and the
  Docker bridges (Linux: ``/proc/net/route`` and ``/proc/net/ipv6_route``;
  where they cannot be read, nothing is compared), and
* holds no inventory host's primary address.

Admins may use any subnet that parses as a CIDR. The refusal does not say
which host or route the subnet meets.
"""

from __future__ import annotations

import ipaddress
import socket
import struct
from pathlib import Path

import routes.database as db

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

PRIVATE_NETWORKS: tuple[IPNetwork, ...] = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
PREFIX_LIMITS = {4: (16, 29), 6: (48, 124)}

PROC_ROUTE = Path("/proc/net/route")
PROC_ROUTE6 = Path("/proc/net/ipv6_route")
# Docker's own bridges and their veth ends: a topology's management bridge is
# one of them, and Docker refuses a network that overlaps another.
_BRIDGE_INTERFACES = ("br-", "docker", "veth")

_REFUSED = (
    "Mgmt subnet {subnet} overlaps a network of the Plexus host or the address of an inventory host. "
    "Choose another private range, or ask an admin."
)


def _read(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return []


def host_routes() -> list[IPNetwork]:
    """The networks the host routes, other than its default routes and the
    Docker bridges. Empty where the route tables cannot be read."""
    routes: list[IPNetwork] = []
    for line in _read(PROC_ROUTE)[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[0].startswith(_BRIDGE_INTERFACES):
            continue
        try:
            dest = socket.inet_ntoa(struct.pack("<I", int(fields[1], 16)))
            mask = socket.inet_ntoa(struct.pack("<I", int(fields[7], 16)))
            net = ipaddress.ip_network(f"{dest}/{mask}", strict=False)
        except ValueError, struct.error, OSError:
            continue
        if net.prefixlen:
            routes.append(net)
    for line in _read(PROC_ROUTE6):
        fields = line.split()
        if len(fields) < 10 or fields[9].startswith(_BRIDGE_INTERFACES):
            continue
        try:
            dest6 = ipaddress.IPv6Address(bytes.fromhex(fields[0]))
            net6 = ipaddress.ip_network(f"{dest6}/{int(fields[1], 16)}", strict=False)
        except ValueError:
            continue
        if net6.prefixlen:
            routes.append(net6)
    return routes


async def _inventory_addresses() -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    out = []
    for host in await db.get_all_hosts(thin=True):
        try:
            out.append(ipaddress.ip_address(str(host.get("ip_address") or "").strip()))
        except ValueError:
            continue  # a name, not an address
    return out


async def mgmt_subnet_refusal(subnet: str, *, is_admin: bool) -> str | None:
    """None when the caller may use ``subnet`` (a normalised CIDR or empty),
    else the refusal message."""
    if is_admin or not subnet:
        return None
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return f"Mgmt subnet {subnet!r} is not a CIDR."
    if not any(net.version == p.version and net.subnet_of(p) for p in PRIVATE_NETWORKS):  # type: ignore[arg-type]
        return (
            f"Mgmt subnet {subnet} must lie inside a private range "
            "(10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or fc00::/7)."
        )
    low, high = PREFIX_LIMITS[net.version]
    if not low <= net.prefixlen <= high:
        return f"Mgmt subnet {subnet} must be between /{low} and /{high}."
    if any(net.version == r.version and net.overlaps(r) for r in host_routes()):
        return _REFUSED.format(subnet=subnet)
    if any(addr in net for addr in await _inventory_addresses()):
        return _REFUSED.format(subnet=subnet)
    return None
