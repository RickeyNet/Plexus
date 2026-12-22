"""The IPAM subnet export: every subnet of the IPAM overview as a workbook.

``subnet_rows`` turns the subnets of the overview (``db.get_ipam_overview``
with every name listed, each with who holds it, its tags and custom fields)
and the IPAM prefix records into one row per subnet and VRF, by address:
**Used by** names every holder of the range (On-prem, AWS, Meraki...), so a
filter on that column finds the subnets of one source or of one alone.
**Allocated** counts the inventory host addresses, **Seen** the addresses
seen live (ARP, NDP, DHCP leases, Meraki clients, cloud resources), **Unrecorded** those of them nothing
records, and **In use** the union, on which **Utilization %** is based.
**Overlaps** counts the overlap findings a subnet is part of, **Reach**
says how the sites and VPCs that hold it reach it ("local at 38, routed
at 2").
``summary_rows`` turns the overview's counts into Metric / Value rows. ``subnets_workbook``
lays both out as tabs, **Subnets** then **Summary**, in the layout of every
Plexus workbook (``netcontrol.xlsx``), with every other row shaded.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from typing import Any

from netcontrol import xlsx
from netcontrol.ipam_reach import reach_split_text

# Names (cloud resources, sites, descriptions...) listed in one cell; the
# cell then says how many more there are.
MAX_NAMES = 50
# A count past this is written as text: a spreadsheet keeps 15 digits of a
# number, and an IPv6 subnet holds more addresses than that.
_MAX_EXACT = 10**15

SUBNET_COLUMNS = (
    "Subnet",
    "VRF",
    "VLANs",
    "Used by",
    "Description",
    "IP version",
    "Prefix length",
    "Total addresses",
    "Usable addresses",
    "Allocated",
    "Seen",
    "Unrecorded",
    "In use",
    "Reserved",
    "Available",
    "Utilization %",
    "Sources",
    "Inventory groups",
    "Inventory hosts",
    "Gateways",
    "Cloud resources",
    "Topology sites",
    "Topology providers",
    "IPAM sources",
    "IPAM status",
    "Site",
    "External allocations",
    "Overlaps",
    "Reach",
    "Tags",
)
SUMMARY_COLUMNS = ("Metric", "Value")


def _distinct(values: Iterable[Any]) -> list[str]:
    """The non-empty texts of ``values``, each once, in their order."""
    return list(dict.fromkeys(text for text in (str(v or "").strip() for v in values) if text))


def _names(values: Iterable[Any]) -> str:
    return ", ".join(xlsx.capped(_distinct(values), MAX_NAMES))


def _count(value: Any) -> int | str:
    number = int(value or 0)
    return number if number < _MAX_EXACT else str(number)


def _field_text(value: Any) -> Any:
    """A custom field value as a cell: a list as its items, the rest as it is."""
    if isinstance(value, list | tuple):
        return ", ".join(str(v) for v in value)
    return value


def _address_order(row: dict[str, Any]) -> tuple[int, int, int, str, str]:
    """Sort key: IPv4 before IPv6, by address, the widest range first, then VRF."""
    subnet = str(row.get("subnet") or "")
    vrf = str(row.get("vrf_name") or "")
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return (9, 0, 0, subnet, vrf)
    return (net.version, int(net.network_address), net.prefixlen, subnet, vrf)


def subnet_columns(custom_fields: Sequence[dict[str, Any]] = ()) -> list[str]:
    """``SUBNET_COLUMNS`` and one column per custom field, by its label."""
    return [*SUBNET_COLUMNS, *(str(f.get("label") or f.get("key") or "") for f in custom_fields)]


def subnet_rows(
    subnets: Iterable[dict[str, Any]],
    prefix_records: Iterable[dict[str, Any]] = (),
    custom_fields: Sequence[dict[str, Any]] = (),
) -> list[list[Any]]:
    """One row (``subnet_columns``) per subnet and VRF of ``subnets``, by
    address. ``prefix_records`` (``db.list_ipam_prefix_records``) give a
    subnet its description, IPAM source names, status and site: those of
    every prefix record with its CIDR and VRF."""
    records: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in prefix_records:
        key = (str(record.get("subnet") or "").strip(), str(record.get("vrf") or "").strip())
        records.setdefault(key, []).append(record)

    rows: list[list[Any]] = []
    for subnet in sorted(subnets, key=_address_order):
        cidr = str(subnet.get("subnet") or "")
        vrf = str(subnet.get("vrf_name") or "").strip()
        held = records.get((cidr, vrf), [])
        fields = subnet.get("custom_fields") or {}
        rows.append(
            [
                cidr,
                vrf,
                ", ".join(str(v) for v in subnet.get("vlan_ids") or []),
                _names(subnet.get("used_by") or []),
                _names(r.get("description") for r in held),
                subnet.get("version") or None,
                subnet.get("prefix_length") if subnet.get("version") else None,
                _count(subnet.get("total_addresses")),
                _count(subnet.get("total_count")),
                _count(subnet.get("allocated_address_count")),
                _count(subnet.get("seen_address_count")),
                _count(subnet.get("unrecorded_address_count")),
                _count(subnet.get("in_use_address_count")),
                _count(subnet.get("reserved_address_count")),
                _count(subnet.get("available_address_count")),
                subnet.get("utilization_pct") or 0,
                ", ".join(str(s) for s in subnet.get("source_types") or []),
                _names(subnet.get("group_names") or []),
                int(subnet.get("inventory_host_count") or 0),
                _names(subnet.get("gateways_preview") or []),
                _names(subnet.get("cloud_resource_names_preview") or []),
                _names(subnet.get("topology_sites_preview") or []),
                ", ".join(str(p) for p in subnet.get("topology_providers") or []),
                _names(r.get("source_name") for r in held),
                _names(r.get("status") for r in held),
                _names(r.get("site") for r in held),
                int(subnet.get("external_allocation_count") or 0),
                int(subnet.get("overlap_count") or 0),
                reach_split_text(subnet.get("reach_counts") or {}),
                _names(t.get("name") for t in subnet.get("tags") or [] if isinstance(t, dict)),
                *(_field_text(fields.get(f.get("key"))) for f in custom_fields),
            ]
        )
    return rows


def summary_rows(
    summary: dict[str, Any],
    *,
    generated_at: str,
    exported: int,
    group: str = "",
    source: str = "",
    include_cloud: bool = True,
    include_topology: bool = True,
    include_inferred: bool = False,
) -> list[list[Any]]:
    """The Summary tab: when and of what the export was made, then the
    overview's counts. ``group`` names the inventory group the inventory
    hosts were limited to (empty: every group), ``source`` the holder the
    subnets were limited to (empty: every source); ``include_inferred`` says
    whether the subnets guessed for hosts that no subnet holds are listed."""

    def count(key: str) -> int:
        return int(summary.get(key) or 0)

    return [
        ["Generated (UTC)", generated_at],
        ["Inventory group", group or "All groups"],
        ["Source", source or "All sources"],
        ["Cloud CIDRs", "Included" if include_cloud else "Left out"],
        ["Topology subnets", "Included" if include_topology else "Left out"],
        ["Inferred subnets", "Included" if include_inferred else "Left out"],
        ["Subnets in this export", exported],
        ["Tracked hosts", count("inventory_host_count")],
        ["Hosts in no known subnet", count("unplaced_host_count")],
        ["On-prem subnets", count("inventory_subnets")],
        ["Cloud CIDRs found", count("cloud_subnets")],
        ["Topology subnets found", count("topology_subnets")],
        ["Local subnets", count("local_subnets")],
        ["External subnets", count("external_subnets")],
        ["External allocations", count("external_allocation_count")],
        [f"Addresses seen (last {count('seen_window_days')} days)", count("seen_address_count")],
        ["Seen, not recorded", count("unrecorded_address_count")],
        ["VRFs", count("vrf_count")],
        ["Duplicate IPs", count("duplicate_ip_count")],
        ["Inventory / cloud overlaps", count("exact_source_overlap_count")],
        ["Overlapping ranges", count("overlap_count")],
        ["Overlapping ranges both in a VPN", count("vpn_overlap_count")],
        ["Ranges advertised at one site, local at another", count("shadowed_overlap_count")],
        ["Shared local ranges (not findings)", count("shared_local_count")],
        ["Ranges inside cloud networks (not findings)", count("cloud_range_count")],
    ]


def subnets_workbook(
    overview: dict[str, Any],
    prefix_records: Iterable[dict[str, Any]] = (),
    custom_fields: Sequence[dict[str, Any]] = (),
    *,
    generated_at: str,
    group: str = "",
    source: str = "",
    include_cloud: bool = True,
    include_topology: bool = True,
    include_inferred: bool = False,
) -> bytes:
    """The export of ``overview`` as an ``.xlsx`` file: **Subnets** (one row
    per subnet and VRF), then **Summary**, both with every other row shaded."""
    rows = subnet_rows(overview.get("subnets") or [], prefix_records, custom_fields)
    summary = summary_rows(
        overview.get("summary") or {},
        generated_at=generated_at,
        exported=len(rows),
        group=group,
        source=source,
        include_cloud=include_cloud,
        include_topology=include_topology,
        include_inferred=include_inferred,
    )
    return xlsx.workbook_of(
        [
            xlsx.Sheet("Subnets", subnet_columns(custom_fields), rows, banded=True),
            xlsx.Sheet("Summary", SUMMARY_COLUMNS, summary, banded=True),
        ]
    )
