"""DHCP pool records and the Cisco IOS / IOS XE pool parser: pure helpers
shared by the vendor sources of ``netcontrol.dhcp_pools`` (no database).

A pool record (``pool_record``) is what every source reports: a name, a
subnet and address range when known, a VLAN, its size (the addresses it can
lease), how many are used and free, and the utilization in percent.

``parse_ios_dhcp_pools`` reads ``show ip dhcp pool`` of Cisco IOS / IOS XE.
Its shape was checked against Cisco's "Operate a Robust IOS XE DHCP Server"
(document 226237): per pool ``Pool <name> :``, then ``Total addresses``,
``Leased addresses``, ``Excluded addresses`` (absent on older releases),
and a table of the pool's subnets (``Current index  IP address range
Leased/Excluded/Total``, one row per subnet, ``<index>  <first> - <last>
<leased> / <excluded> / <total>``). Cisco gives the free addresses as
total - (leased + excluded): the pool's size here is total - excluded and
its use the leased count.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

IOS_COMMAND = "show ip dhcp pool"
IOS_DEVICE_TYPES = frozenset({"cisco_ios", "cisco_xe"})

# A pool larger than this (an IPv6 pool) cannot run out and is not tracked.
MAX_POOL_SIZE = 1 << 24

# Lease states (lower case) that leave the address free: free, expired,
# released, or held by an ISC failover peer (backup). Every other state
# (active, static, declined, abandoned, a Windows "Active"...) holds it. The
# one rule of a lease in use: OPNsense range use and IPAM's seen addresses.
FREE_LEASE_STATES = frozenset({"free", "expired", "released", "backup"})


def lease_holds_address(state: object) -> bool:
    """Whether a lease in ``state`` holds its address (see ``FREE_LEASE_STATES``)."""
    return str(state or "").strip().lower() not in FREE_LEASE_STATES


def utilization_pct(size: int, used: int) -> float:
    if size <= 0:
        return 0.0
    return round(min(100.0, max(0.0, used * 100.0 / size)), 1)


def covering_network(start: str, end: str) -> str:
    """The smallest network holding both addresses (``""`` when either is
    no address or they are of different families)."""
    try:
        first, last = ipaddress.ip_address(start.strip()), ipaddress.ip_address(end.strip())
    except ValueError:
        return ""
    if first.version != last.version:
        return ""
    bits = first.max_prefixlen - (int(first) ^ int(last)).bit_length()
    return str(ipaddress.ip_network(f"{first}/{bits}", strict=False))


def range_size(start: str, end: str) -> int:
    """How many addresses ``start`` to ``end`` holds (0 when not a range)."""
    try:
        first, last = ipaddress.ip_address(start.strip()), ipaddress.ip_address(end.strip())
    except ValueError:
        return 0
    if first.version != last.version or int(last) < int(first):
        return 0
    return int(last) - int(first) + 1


def pool_record(
    *,
    name: str,
    size: int,
    used: int,
    subnet: str = "",
    address_range: str = "",
    vlan: Any = "",
    key: str = "",
) -> dict[str, Any] | None:
    """A pool as the sources report it (``None`` for an empty or IPv6-sized
    pool). ``key`` names the pool within its source (the name by default)."""
    size, used = int(size or 0), max(0, int(used or 0))
    if size <= 0 or size > MAX_POOL_SIZE:
        return None
    used = min(used, size)
    return {
        "key": str(key or name),
        "pool_name": str(name or subnet or address_range),
        "subnet": str(subnet or ""),
        "address_range": str(address_range or ""),
        "vlan": "" if vlan in (None, "") else str(vlan),
        "size": size,
        "used": used,
        "free": size - used,
        "utilization_pct": utilization_pct(size, used),
    }


_POOL_LINE = re.compile(r"^Pool\s+(\S.*?)\s*:\s*$")
_COUNT_LINE = re.compile(r"^\s*(Total|Leased|Excluded) addresses\s*:\s*(\d+)", re.IGNORECASE)
_RANGE_LINE = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})\s*-\s*(\d{1,3}(?:\.\d{1,3}){3})")


def ios_reads_pools(device_type: str | None) -> bool:
    """Whether the poll sends ``show ip dhcp pool`` to this platform."""
    return str(device_type or "cisco_ios") in IOS_DEVICE_TYPES


def parse_ios_dhcp_pools(text: str | None) -> list[dict[str, Any]] | None:
    """The pools of ``show ip dhcp pool`` output, ``None`` when the device
    refused the command (``% Invalid input``...). A pool with no address
    (a manual binding's host pool: ``Total addresses : 0``) is left out.
    The subnet is the network covering the pool's address ranges."""
    lines = (text or "").splitlines()
    first = next((line.strip() for line in lines if line.strip()), "")
    if first.startswith("%") or "invalid input" in first.lower():
        return None
    pools: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def close() -> None:
        if current is None:
            return
        counts, ranges = current["counts"], current["ranges"]
        record = pool_record(
            name=current["name"],
            size=counts.get("total", 0) - counts.get("excluded", 0),
            used=counts.get("leased", 0),
            subnet=covering_network(ranges[0][0], ranges[-1][1]) if ranges else "",
            address_range=", ".join(f"{a} - {b}" for a, b in ranges),
        )
        if record is not None:
            pools.append(record)

    for line in lines:
        pool = _POOL_LINE.match(line)
        if pool:
            close()
            current = {"name": pool.group(1), "counts": {}, "ranges": []}
            continue
        if current is None:
            continue
        count = _COUNT_LINE.match(line)
        if count:
            current["counts"][count.group(1).lower()] = int(count.group(2))
            continue
        row = _RANGE_LINE.match(line)
        if row:
            current["ranges"].append((row.group(2), row.group(3)))
    close()
    return pools
