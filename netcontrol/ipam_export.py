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
Plexus workbook (``netcontrol.xlsx``), with every other row shaded. After
them comes one tab per holder (``source_rows``) with the rows of the subnets
it holds, named as **Used by** names it.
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
    return [row for _subnet, row in _subnet_table(subnets, prefix_records, custom_fields)]


def _subnet_table(
    subnets: Iterable[dict[str, Any]],
    prefix_records: Iterable[dict[str, Any]] = (),
    custom_fields: Sequence[dict[str, Any]] = (),
) -> list[tuple[dict[str, Any], list[Any]]]:
    """Each subnet of ``subnets`` with its row (``subnet_rows``), by address."""
    records: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in prefix_records:
        key = (str(record.get("subnet") or "").strip(), str(record.get("vrf") or "").strip())
        records.setdefault(key, []).append(record)

    rows: list[tuple[dict[str, Any], list[Any]]] = []
    for subnet in sorted(subnets, key=_address_order):
        cidr = str(subnet.get("subnet") or "")
        vrf = str(subnet.get("vrf_name") or "").strip()
        held = records.get((cidr, vrf), [])
        fields = subnet.get("custom_fields") or {}
        rows.append(
            (
                subnet,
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
                ],
            )
        )
    return rows


def _by_source(table: Iterable[tuple[dict[str, Any], list[Any]]]) -> dict[str, list[list[Any]]]:
    """The rows of ``table`` (``_subnet_table``) by holder, in its order: a
    subnet several hold is under each of them, one nobody holds under none.
    The holders are in the order of their names, whatever the case."""
    held: dict[str, list[list[Any]]] = {}
    for subnet, row in table:
        for name in _distinct(subnet.get("used_by") or []):
            held.setdefault(name, []).append(row)
    return dict(sorted(held.items(), key=lambda item: (item[0].casefold(), item[0])))


def source_rows(
    subnets: Iterable[dict[str, Any]],
    prefix_records: Iterable[dict[str, Any]] = (),
    custom_fields: Sequence[dict[str, Any]] = (),
) -> dict[str, list[list[Any]]]:
    """The rows of ``subnet_rows`` by holder (each ``used_by`` name of a
    subnet: "On-prem", "Meraki", "AWS", "NetBox"...), by address, the
    holders by name. A subnet several holders hold is in the rows of each;
    one nobody holds is in none; a holder of no subnet has no entry."""
    return _by_source(_subnet_table(subnets, prefix_records, custom_fields))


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
    by_source: Iterable[tuple[str, int]] = (),
) -> list[list[Any]]:
    """The Summary tab: when and of what the export was made, then the
    overview's counts. ``group`` names the inventory group the inventory
    hosts were limited to (empty: every group), ``source`` the holder the
    subnets were limited to (empty: every source); ``include_inferred`` says
    whether the subnets guessed for hosts that no subnet holds are listed.
    ``by_source`` gives each holder with the number of exported subnets it
    holds: one line each, after the number of subnets in the export."""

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
        *([f"Subnets held by {name}", held] for name, held in by_source),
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
    per subnet and VRF), then **Summary**, then one tab per holder with at
    least one of the subnets (``source_rows``), named as **Used by** names it
    and with the columns of **Subnets**; every tab with every other row
    shaded. The writer makes the tab names valid and distinct: a name over
    31 characters is cut, a repeat gets a ``(2)``."""
    table = _subnet_table(overview.get("subnets") or [], prefix_records, custom_fields)
    rows = [row for _subnet, row in table]
    held = _by_source(table)
    summary = summary_rows(
        overview.get("summary") or {},
        generated_at=generated_at,
        exported=len(rows),
        group=group,
        source=source,
        include_cloud=include_cloud,
        include_topology=include_topology,
        include_inferred=include_inferred,
        by_source=[(name, len(of_holder)) for name, of_holder in held.items()],
    )
    columns = subnet_columns(custom_fields)
    return xlsx.workbook_of(
        [
            xlsx.Sheet("Subnets", columns, rows, banded=True),
            xlsx.Sheet("Summary", SUMMARY_COLUMNS, summary, banded=True),
            *(xlsx.Sheet(name, columns, of_holder, banded=True) for name, of_holder in held.items()),
        ]
    )
