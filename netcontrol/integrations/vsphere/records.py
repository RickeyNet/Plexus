"""What a vSphere collection says about the virtualization records.

Pure mapping, no storage: it reads the collector's result
(``collector.build_inventory``) and gives the values the sync in
``netcontrol.routes.virtualization`` writes. See ``docs/virtualization.md``.

A value the collection did not read is ``None`` here and is left as it is in
the record: it is never stored as a zero, an empty text or an empty list.

- A virtual machine is known by its instance UUID (``vm_uid``), never by its
  name, host, cluster or address.
- Its saved status follows the power state of a connected machine: running
  is ``active``, off or suspended is ``offline``; anything else is unknown.
- Its disk is the provisioned capacity of its virtual disks, in GiB, rounded
  up once.
- Guest addresses count only while the machine runs with its tools.
- A host is an inventory host only when exactly one inventory host has its
  name (in full, or one of the two is the other's first label) or its
  address.
"""

from __future__ import annotations

import ipaddress
import math
from collections import Counter
from collections.abc import Iterable
from typing import Any

from netcontrol.custom_fields import CustomFieldError
from netcontrol.virtualization import (
    ADDRESSES_MAX,
    DISK_GB_MAX,
    MEMORY_MB_MAX,
    NAME_MAX,
    PLATFORM_MAX,
    VCPUS_MAX,
    clean_interface_address,
    clean_mac,
)

# The cluster type the sync files a source's clusters under.
CLUSTER_TYPE = "VMware vSphere"
CLUSTER_TYPE_DESCRIPTION = "Clusters and standalone hosts of a VMware vCenter or ESXi host (vSphere sync)."

_GIB = 2**30
_ACTIVE_POWER = "poweredOn"
_OFFLINE_POWER = ("poweredOff", "suspended")
_CONNECTED = "connected"
# Try this many characters before using the full instance UUID for a name collision.
SUFFIX_CHARS = 8


def vm_uid(vm: dict[str, Any]) -> str:
    """The identity of a collected machine (its instance UUID, lower case),
    or ``""`` when the collection did not read one."""
    return str(vm.get("instance_uuid") or "").strip().lower()


def duplicate_uids(vms: Iterable[dict[str, Any]]) -> set[str]:
    """The identities more than one collected machine carries: none of them
    can be told apart, so none is written."""
    counts = Counter(uid for vm in vms if (uid := vm_uid(vm)))
    return {uid for uid, count in counts.items() if count > 1}


def ref_tail(ref: object) -> str:
    """``domain-c10`` of ``ClusterComputeResource:domain-c10``."""
    return str(ref or "").rsplit(":", 1)[-1]


def suffixed(name: str, suffix: str) -> str:
    """``name (suffix)`` within the name limit: the name is cut, never the
    suffix."""
    tail = f" ({suffix})"[:NAME_MAX]
    return f"{name[: NAME_MAX - len(tail)].rstrip()}{tail}"


def cluster_name(cluster: dict[str, Any]) -> str:
    """The name a new cluster is given: the compute resource's own, or its
    reference when it has none."""
    return str(cluster.get("name") or "").strip()[:NAME_MAX] or ref_tail(cluster.get("ref"))[:NAME_MAX]


def vm_status(vm: dict[str, Any]) -> str | None:
    """``active`` or ``offline``, or ``None`` when the collection does not
    say: the power state of a machine vCenter has lost (disconnected,
    orphaned, inaccessible) is not an observation."""
    connection = vm.get("connection_state")
    if connection and connection != _CONNECTED:
        return None
    power = vm.get("power_state")
    if power == _ACTIVE_POWER:
        return "active"
    return "offline" if power in _OFFLINE_POWER else None


def count_within(raw: object, limit: int) -> int | None:
    """``raw`` when it is a whole number from 0 to ``limit``, else ``None``."""
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= limit:
        return None
    return raw


def disk_gb(disk_bytes: object) -> int | None:
    """Provisioned bytes as whole GiB, rounded up; ``None`` when unknown or
    out of range."""
    if isinstance(disk_bytes, bool) or not isinstance(disk_bytes, int) or disk_bytes < 0:
        return None
    return count_within(math.ceil(disk_bytes / _GIB), DISK_GB_MAX)


def _address(raw: object) -> str | None:
    try:
        return clean_interface_address(raw)
    except CustomFieldError:
        return None


def interface_name(key: int) -> str:
    """A stable name from the adapter's device key (``vnic-4000``): the
    adapter keeps its key while it exists."""
    return f"vnic-{key}"


def vm_interfaces(vm: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The machine's adapters as VM interfaces (``name``, ``mac_address``,
    ``addresses``), or ``None`` when the adapter list did not come back or
    an adapter cannot be told apart (no key, a key twice): then the stored
    interfaces stay. ``addresses`` is ``None`` unless the guest reported
    them (the machine runs with its tools)."""
    nics = vm.get("nics")
    if not isinstance(nics, list):
        return None
    reported = bool(vm.get("tools_running"))
    out: list[dict[str, Any]] = []
    keys: set[int] = set()
    for nic in nics:
        key = nic.get("key") if isinstance(nic, dict) else None
        if isinstance(key, bool) or not isinstance(key, int) or key in keys:
            return None
        keys.add(key)
        try:
            mac = clean_mac(nic.get("mac") or "")
        except CustomFieldError:
            mac = ""
        addresses: list[str] | None = None
        if reported:
            addresses = []
            for raw in nic.get("addresses") or []:
                address = _address(raw)
                if address and address not in addresses and len(addresses) < ADDRESSES_MAX:
                    addresses.append(address)
        out.append({"name": interface_name(key), "mac_address": mac, "addresses": addresses})
    return out


def _primary_addresses(vm: dict[str, Any], interfaces: list[dict[str, Any]] | None) -> tuple[str, str] | None:
    """``(IPv4, IPv6)`` the guest reports (``""``: it reports none of that
    family), the guest's own primary address first; ``None`` when the guest
    reports nothing."""
    if not vm.get("tools_running"):
        return None
    candidates = [str(vm.get("ip_address") or "")]
    candidates += [a.split("/")[0] for i in interfaces or [] for a in i["addresses"] or []]
    ip4 = ip6 = ""
    found = False
    for candidate in candidates:
        try:
            address = ipaddress.ip_address(candidate.strip())
        except ValueError:
            continue
        found = True
        if address.version == 4 and not ip4:
            ip4 = str(address)
        elif address.version == 6 and not ip6 and not address.is_link_local:
            ip6 = str(address)
    return (ip4, ip6) if found else None


def vm_record(vm: dict[str, Any]) -> dict[str, Any]:
    """The values of one collected machine:

    - ``name`` (its own, or its identity when it has none);
    - ``status`` (``None``: unknown, see ``vm_status``);
    - ``values``: ``vcpus``, ``memory_mb``, ``disk_gb``, ``platform``,
      ``primary_ip4`` and ``primary_ip6``, each present only when the
      collection read it;
    - ``interfaces`` (``None``: unknown, see ``vm_interfaces``).
    """
    interfaces = vm_interfaces(vm)
    values: dict[str, Any] = {}
    for key, raw, limit in (
        ("vcpus", vm.get("vcpus"), VCPUS_MAX),
        ("memory_mb", vm.get("memory_mb"), MEMORY_MB_MAX),
        ("disk_gb", disk_gb(vm.get("disk_bytes")), DISK_GB_MAX),
    ):
        number = count_within(raw, limit)
        if number is not None:
            values[key] = number
    platform = str(vm.get("guest_os") or "").strip()[:PLATFORM_MAX]
    if platform:
        values["platform"] = platform
    primary = _primary_addresses(vm, interfaces)
    if primary is not None:
        values["primary_ip4"], values["primary_ip6"] = primary
    return {
        "name": str(vm.get("name") or "").strip()[:NAME_MAX] or vm_uid(vm),
        "status": vm_status(vm),
        "values": values,
        "interfaces": interfaces,
    }


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def match_inventory_host(name: object, hosts: Iterable[dict[str, Any]]) -> int | None:
    """The id of the one inventory host (``id``, ``hostname``,
    ``ip_address``) a collected host is, or ``None`` when none or more than
    one fits: its full name or its address first, else the short name
    against a full one (``esx-01`` and ``esx-01.example.com``)."""
    wanted = str(name or "").strip().lower()
    if not wanted:
        return None
    rows = [
        (int(h["id"]), str(h.get("hostname") or "").strip().lower(), str(h.get("ip_address") or "").strip())
        for h in hosts
    ]
    exact = {host_id for host_id, hostname, address in rows if wanted in (hostname, address.lower())}
    if exact:
        return exact.pop() if len(exact) == 1 else None
    if _is_address(wanted):
        return None
    label = wanted.split(".", 1)[0]
    short = {
        host_id
        for host_id, hostname, _ in rows
        if hostname
        and not _is_address(hostname)
        and hostname.split(".", 1)[0] == label
        # One of the two is the bare label: two full names that differ are two hosts.
        and (hostname == label or wanted == label)
    }
    return short.pop() if len(short) == 1 else None
