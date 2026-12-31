"""What a Hyper-V report says about the virtualization records.

Pure mapping, no storage: it reads the ``hyperv`` part of an accepted report
(``report.HyperV``, as stored) and gives the values the sync in
``netcontrol.routes.hyperv_virtualization`` writes. The rules are those of
the vSphere mapping (``netcontrol.integrations.vsphere.records``), whose
helpers it uses. See ``docs/virtualization.md``.

A value the agent did not read is ``None`` here and is left as it is in the
record: it is never stored as a zero, an empty text or an empty list.

- A virtual machine is known by its Hyper-V identity (its GUID, lower case),
  never by its name, the server that lists it or an address.
- Its saved status follows its state: running is ``active``; off, saved or
  paused is ``offline``; a machine between two states is unknown.
- Its disk is the capacity of its virtual disks, in GiB, rounded up once.
- An adapter is known by its own identity on the server, so two adapters
  with one label stay two interfaces. Guest addresses count only while the
  machine runs and the guest reports some; Hyper-V names no primary address,
  so none is set.
- A server claims the failover cluster it names, or stands on its own.
"""

from __future__ import annotations

import hashlib
import ipaddress
from collections import Counter
from collections.abc import Iterable
from typing import Any

from netcontrol.custom_fields import CustomFieldError
from netcontrol.integrations.vsphere.records import (
    SUFFIX_CHARS,
    count_within,
    disk_gb,
    match_inventory_host,
    suffixed,
)
from netcontrol.virtualization import (
    DESCRIPTION_MAX,
    DISK_GB_MAX,
    MEMORY_MB_MAX,
    NAME_MAX,
    VCPUS_MAX,
    clean_interface_address,
    clean_mac,
)

__all__ = [
    "CLUSTER_TYPE",
    "CLUSTER_TYPE_DESCRIPTION",
    "SUFFIX_CHARS",
    "claimed_cluster",
    "detail",
    "duplicate_uids",
    "interface_name",
    "machine_rows",
    "names_host",
    "node_state",
    "sighted",
    "standalone_uid",
    "suffixed",
    "vm_interfaces",
    "vm_record",
    "vm_status",
    "vm_uid",
]

# The cluster type the sync files Hyper-V clusters and servers under.
CLUSTER_TYPE = "Microsoft Hyper-V"
CLUSTER_TYPE_DESCRIPTION = (
    "Failover clusters and single servers of Microsoft Hyper-V (reported by their Windows agents)."
)

_STATUS = {"running": "active", "off": "offline", "saved": "offline", "paused": "offline"}
_UNSET_MAC = "00:00:00:00:00:00"  # an adapter that has not been given its address yet


def vm_uid(machine: dict[str, Any]) -> str:
    """The identity of a reported machine (its GUID, lower case)."""
    return str(machine.get("id") or "").strip().lower()


def duplicate_uids(machines: Iterable[dict[str, Any]]) -> set[str]:
    """The identities more than one reported machine carries: none of them
    can be told apart, so none is written."""
    counts = Counter(uid for machine in machines if (uid := vm_uid(machine)))
    return {uid for uid, count in counts.items() if count > 1}


def machine_rows(hyperv: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, bool]:
    """``(machines, complete)`` of a report. ``machines`` is ``None`` when
    the list was not read (the role could not be read, or the read failed):
    the report then says nothing about any machine. A server without the role
    lists none, completely. ``complete`` is whether a machine that is not
    listed is known not to be on the server."""
    status = hyperv.get("status")
    if status == "absent":
        return [], True
    machines = hyperv.get("machines") or {}
    if status != "ok" or machines.get("status") not in ("ok", "partial"):
        return None, False
    rows = [row for row in machines.get("rows") or [] if isinstance(row, dict)]
    return rows, machines.get("status") == "ok"


def sighted(hyperv: dict[str, Any]) -> tuple[list[str] | None, bool]:
    """``(identities, complete)``: the machines the report lists (each
    once), as ``machine_rows`` gives them."""
    rows, complete = machine_rows(hyperv)
    if rows is None:
        return None, False
    return sorted({uid for row in rows if (uid := vm_uid(row))}), complete


def vm_status(machine: dict[str, Any]) -> str | None:
    """``active`` or ``offline``, or ``None`` when the state is not one a
    machine rests in (starting, stopping, saving)."""
    return _STATUS.get(str(machine.get("state") or ""))


def interface_name(adapter_id: object) -> str:
    """A stable name from the adapter's identity (``nic-1a2b3c4d``): the
    adapter keeps its identity while it exists, and its label need not be
    its own."""
    digest = hashlib.sha256(str(adapter_id).strip().lower().encode("utf-8")).hexdigest()
    return f"nic-{digest[:SUFFIX_CHARS]}"


def _prefix(address: ipaddress.IPv4Address | ipaddress.IPv6Address, subnet: str) -> str | None:
    """``address/length`` from the guest's mask (IPv4) or prefix length
    (IPv6, with or without its slash), or ``None`` when the two do not fit."""
    text = subnet.strip().removeprefix("/")
    try:
        interface = ipaddress.ip_interface(f"{address}/{text}")
    except ValueError:
        return None
    try:
        return clean_interface_address(str(interface))
    except CustomFieldError:
        return None


def _addresses(machine: dict[str, Any], adapter: dict[str, Any]) -> list[str] | None:
    """The adapter's guest addresses in CIDR form, or ``None`` (unknown, the
    stored ones stay): the machine does not run, the guest reports none, or
    the addresses and their masks do not pair one to one."""
    if machine.get("state") != "running":
        return None
    addresses, subnets = adapter.get("ip_addresses"), adapter.get("subnets")
    if not isinstance(addresses, list) or not isinstance(subnets, list):
        return None
    if not addresses or len(addresses) != len(subnets):
        return None
    out: list[str] = []
    for raw, subnet in zip(addresses, subnets, strict=True):
        try:
            address = ipaddress.ip_address(str(raw).strip())
        except ValueError:
            return None
        cidr = _prefix(address, str(subnet))
        if cidr is None:
            return None
        if cidr not in out:
            out.append(cidr)
    return out


def vm_interfaces(machine: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The machine's adapters as VM interfaces (``name``, ``mac_address``,
    ``description``: the adapter's label, ``addresses``), or ``None`` when
    the adapters were not read or two cannot be told apart: then the stored
    interfaces stay."""
    adapters = machine.get("adapters")
    if not isinstance(adapters, list):
        return None
    out: list[dict[str, Any]] = []
    names: set[str] = set()
    for adapter in adapters:
        identity = str(adapter.get("id") or "").strip() if isinstance(adapter, dict) else ""
        name = interface_name(identity)
        if not identity or name in names:
            return None
        names.add(name)
        try:
            mac = clean_mac(adapter.get("mac") or "")
        except CustomFieldError:
            mac = ""
        out.append(
            {
                "name": name,
                "mac_address": "" if mac == _UNSET_MAC else mac,
                "description": str(adapter.get("name") or "").strip()[:DESCRIPTION_MAX],
                "addresses": _addresses(machine, adapter),
            }
        )
    return out


def vm_record(machine: dict[str, Any]) -> dict[str, Any]:
    """The values of one reported machine:

    - ``name`` (its own, or its identity when it has none);
    - ``status`` (``None``: unknown, see ``vm_status``);
    - ``values``: ``vcpus``, ``memory_mb`` and ``disk_gb``, each present
      only when the agent read it;
    - ``interfaces`` (``None``: unknown, see ``vm_interfaces``).
    """
    values: dict[str, Any] = {}
    for key, raw, limit in (
        ("vcpus", machine.get("vcpus"), VCPUS_MAX),
        ("memory_mb", machine.get("memory_mb"), MEMORY_MB_MAX),
        ("disk_gb", disk_gb(machine.get("disk_bytes")), DISK_GB_MAX),
    ):
        number = count_within(raw, limit)
        if number is not None:
            values[key] = number
    return {
        "name": str(machine.get("name") or "").strip()[:NAME_MAX] or vm_uid(machine),
        "status": vm_status(machine),
        "values": values,
        "interfaces": vm_interfaces(machine),
    }


def standalone_uid(host_id: int) -> str:
    """The identity of the cluster record of a server on its own."""
    return f"host:{int(host_id)}"


def claimed_cluster(host_id: int, hyperv: dict[str, Any]) -> tuple[str, str] | None:
    """``(identity, name)`` of the cluster record the reporting server
    belongs in: the failover cluster it names (``cluster:<name>``), or its
    own (``host:<host id>``, no name) when it has no failover cluster.
    ``None`` when the cluster could not be read: the server then stays where
    it was placed."""
    cluster = hyperv.get("cluster") or {}
    status = cluster.get("status")
    if status == "ok":
        name = str(cluster.get("name") or "").strip()
        if name:
            return f"cluster:{name.lower()}", name[:NAME_MAX]
        return None
    if status == "absent":
        return standalone_uid(host_id), ""
    return None


def node_state(hyperv: dict[str, Any], host: dict[str, Any]) -> str | None:
    """The state the report gives the inventory host ``host`` (``id``,
    ``hostname``, ``ip_address``) as a node of its cluster (``up``,
    ``down``, ``paused``, ``joining``, ``unknown``), or ``None`` when it
    does not list the host: by the host matching of the vSphere sync (full
    name or address, or the short name against a full one)."""
    for node in (hyperv.get("cluster") or {}).get("nodes") or []:
        if isinstance(node, dict) and match_inventory_host(node.get("name"), [host]) is not None:
            return str(node.get("state") or "unknown")
    return None


def names_host(hyperv: dict[str, Any], host: dict[str, Any]) -> bool:
    """Whether the report lists the inventory host among the nodes of its
    cluster (``node_state``)."""
    return node_state(hyperv, host) is not None


def detail(hyperv: dict[str, Any]) -> dict[str, Any]:
    """What an administrator is shown of a stored report: whether the role
    is there and was read, how many machines it lists and whether that list
    is complete, the virtual switches, the capacity of the virtual disks
    (``None`` when a machine's is unknown) and the failover cluster."""
    rows, complete = machine_rows(hyperv)
    machines = hyperv.get("machines") or {}
    sizes = [row.get("disk_bytes") for row in rows or []]
    known = all(isinstance(size, int) and not isinstance(size, bool) for size in sizes)
    return {
        "status": hyperv.get("status"),
        "machines": {
            "status": machines.get("status"),
            "total": len(rows) if rows is not None else None,
            "running": sum(1 for row in rows if row.get("state") == "running") if rows is not None else None,
            "complete": complete,
        },
        "storage": {
            "virtual_disks": sum(int(row.get("disks") or 0) for row in rows or []) if rows is not None else None,
            "provisioned_bytes": sum(sizes) if rows is not None and known else None,
        },
        "switches": hyperv.get("switches"),
        "cluster": hyperv.get("cluster"),
    }
